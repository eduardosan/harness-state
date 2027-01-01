"""Runtime de execução de tarefas com Pydantic AI Coder no ecossistema Harness (SPEC-010).

Gerencia a execução in-process de agentes de codificação tipados em Python,
orquestração de subagentes (RCA, Implementação e Sensores) e integração de
ferramentas de auditoria e conformidade.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, UsageLimits

from harness_state.models import AffectedCapability, ChangeProposal, SubTask
from harness_state.pyproject_packages import resolve_python_package_roots
from harness_state.runtimes.coder_prompts import (
    CODER_SYSTEM_INSTRUCTION,
    RCA_SUBAGENT_INSTRUCTION,
)
from harness_state.runtimes.llm_tiers import (
    LLM_FAILOVER_EXCEPTIONS,
    LLMTierSpec,
    build_tier_pydantic_model,
    resolve_llm_tier_chain,
    resolve_role_timeout_seconds,
    run_agent_sync_safe,
)
from harness_state.runtimes.pydantic_validator import PydanticValidatorRunner
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    RolePermission,
    evaluate_idiom_review_trigger,
    evaluate_modularity_review_trigger,
)
from harness_state.sensors.fail_first import (
    is_python_repository,
    validate_python_test_environment,
    verify_fail_first_green,
    verify_fail_first_red,
)
from harness_state.sensors.modularity_sensor import ModularitySensorReport
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    load_change_proposal,
)


def emit_live_progress(message: str, *, enabled: bool) -> None:
    """Emite linha de progresso imediatamente em `stderr` mantendo `stdout` JSON limpo.

    Args:
        message: Texto de progresso (ex.: `🤖 Papel coder iniciado...`).
        enabled: Quando False, não escreve nada.
    """
    if not enabled:
        return
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


@dataclass(slots=True)
class RoleStepResult:
    """Resultado de execução de um papel no pipeline multi-agente."""

    role: AgentRole
    permission: RolePermission
    brief: str
    output: str
    skipped: bool = False


def git_capture(repo: Path, args: list[str]) -> str | None:
    """Executa um comando git read-only no `repo` e retorna `stdout`, ou `None`.

    Args:
        repo: Diretório do repositório git.
        args: Argumentos passados ao binário `git`.

    Returns:
        Texto de `stdout` quando o comando retorna 0, senão `None`.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def snapshot_spoke_state(spoke_dir: Path) -> str | None:
    """Fotografa o estado git do spoke para detectar artefato produzido.

    Combina `HEAD`, `status --porcelain=v1 -uall`, `diff HEAD --binary` e o
    conteúdo dos arquivos não rastreados em um único digest SHA-256.

    Args:
        spoke_dir: Diretório raiz do spoke.

    Returns:
        Digest SHA-256 do estado, ou `None` quando o spoke não é auditável.
    """
    head = git_capture(spoke_dir, ["rev-parse", "HEAD"])
    status = git_capture(
        spoke_dir, ["status", "--porcelain=v1", "--untracked-files=all"]
    )
    diff = git_capture(spoke_dir, ["diff", "HEAD", "--binary", "--no-color"])
    if head is None or status is None or diff is None:
        return None
    digest = hashlib.sha256()
    digest.update(head.encode("utf-8"))
    digest.update(status.encode("utf-8"))
    digest.update(diff.encode("utf-8"))
    for line in status.splitlines():
        if not line.startswith("?? "):
            continue
        pointer = spoke_dir / line[3:].strip()
        if pointer.is_file():
            digest.update(str(line[3:].strip()).encode("utf-8"))
            digest.update(pointer.read_bytes())
    return digest.hexdigest()


def build_change_from_task(task: SubTask, spec_path: Path) -> ChangeProposal:
    """Carrega um `ChangeProposal` real ou sintetiza um a partir da `SubTask`."""
    if spec_path.is_file():
        frontmatter, _ = extract_yaml_frontmatter(spec_path.read_text(encoding="utf-8"))
        if frontmatter.get("type") == "change":
            return load_change_proposal(spec_path)
    return ChangeProposal(
        change_id=spec_path.stem,
        change_type="bug" if "bug" in spec_path.stem.lower() else "feature",
        status="IN_PROGRESS",
        primary_capability=task.repo,
        affected_capabilities=[
            AffectedCapability(
                capability=task.repo,
                role="upstream-contract",
                requirements=[],
            )
        ],
    )


DEFAULT_CODER_MAX_REQUESTS = 30


@dataclass(slots=True)
class PydanticCoderConfig:
    """Configuração do runtime Pydantic AI Coder.

    Attributes:
        model_name: Identificador do modelo de linguagem.
        base_url: URL base da API OpenAI-compatible ou Ollama.
        api_key: Chave de API para autenticação.
        max_request_limit: Limite máximo de requisições / turnos do agente.
        enable_subagents: Habilita delegação de subtarefas a subagentes.
        local_workspace_root: Diretório raiz do workspace de trabalho.
    """

    model_name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    max_request_limit: int = DEFAULT_CODER_MAX_REQUESTS
    enable_subagents: bool = True
    local_workspace_root: Path = field(default_factory=Path.cwd)


def resolve_coder_max_requests(env_map: Mapping[str, str]) -> int:
    """Resolve o limite positivo de requisições do coder a partir do ambiente.

    Args:
        env_map: Mapeamento de variáveis de ambiente.

    Returns:
        Inteiro positivo de ``HARNESS_CODER_MAX_REQUESTS`` ou o default ``30``.
    """
    raw = env_map.get("HARNESS_CODER_MAX_REQUESTS", "").strip()
    if raw.isascii() and raw.isdigit():
        parsed = int(raw)
        if parsed > 0:
            return parsed
    return DEFAULT_CODER_MAX_REQUESTS


def format_tier_label(tier: LLMTierSpec) -> str:
    """Formata o rótulo `provedor/modelo` sem duplicar prefixos já presentes.

    Args:
        tier: Especificação do tier LLM ativo.

    Returns:
        Rótulo normalizado no formato ``<kind>/<modelo>``.
    """
    prefix = f"{tier.kind.value}/"
    if tier.model_name.startswith(prefix):
        return tier.model_name
    return f"{prefix}{tier.model_name}"


def resolve_pydantic_coder_settings(
    environ: Mapping[str, str] | None = None,
) -> PydanticCoderConfig:
    """Resolve a configuração do Pydantic AI Coder a partir das variáveis canônicas.

    Segue estritamente as variáveis de ambiente já existentes no ecossistema
    sem prescrever fallback fixo para localhost.

    Args:
        environ: Dicionário opcional de variáveis de ambiente.

    Returns:
        Instância de PydanticCoderConfig com parâmetros resolvidos.
    """
    env_map = environ if environ is not None else os.environ
    base_url = (
        env_map.get("OPENAI_API_BASE")
        or env_map.get("OLLAMA_API_BASE")
        or env_map.get("HARNESS_LLM_EXTERNAL_BASE_URL")
        or env_map.get("LLM_BASE_URL")
        or "http://127.0.0.1:11434/v1"
    )
    api_key = env_map.get("OPENAI_API_KEY") or env_map.get("OLLAMA_API_KEY") or ""
    model = (
        env_map.get("LLM_DEFAULT_MODEL", "").strip()
        or env_map.get("LLM_MODEL", "").strip()
        or env_map.get("OPENCODE_MODEL", "").strip()
        or None
    )

    return PydanticCoderConfig(
        model_name=model,
        base_url=base_url,
        api_key=api_key,
        max_request_limit=resolve_coder_max_requests(env_map),
    )


def output_has_must_findings(output_text: str) -> bool:
    """Detecta findings de severidade `must` na saída do `IDIOM_REVIEWER`."""
    normalized = output_text.lower()
    return (
        '"severity": "must"' in normalized
        or '"severity":"must"' in normalized
        or "[must]" in normalized
        or "severity: must" in normalized
    )


def format_mcp_tool_catalog(tools: list[dict[str, Any]]) -> str:
    """Formata o catálogo de tools MCP com parâmetros, tipos e descrições.

    Args:
        tools: Metadados retornados por ``mcp_server.list_tools()``.

    Returns:
        Bloco Markdown com uma linha ``- <tool>(<params>): <descrição>`` por tool.
    """
    lines: list[str] = []
    for tool in tools:
        name = str(tool.get("name", ""))
        description = str(tool.get("description", ""))
        schema: dict[str, Any] = tool.get("inputSchema") or {}
        properties: dict[str, Any] = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        params = [
            f"{prop}{'*' if prop in required else '?'}: {(meta or {}).get('type', 'any')!s}"
            for prop, meta in properties.items()
        ]
        lines.append(f"- {name}({', '.join(params)}): {description}")
    return "\n".join(lines)


ALLOWED_WRITE_PREFIXES: dict[RolePermission, tuple[str, ...]] = {
    RolePermission.WRITE_TESTS: ("tests/",),
    RolePermission.WRITE_CODE: ("src/",),
    RolePermission.WRITE_SPECS: ("changes/", "capabilities/"),
}


DEFAULT_ROLE_HEARTBEAT_SECONDS = 45.0
MAX_TOOL_TARGET_PREVIEW_CHARS = 60


def resolve_role_heartbeat_seconds(
    environ: Mapping[str, str] | None = None,
) -> float:
    """Resolve o intervalo de heartbeat (em segundos) de um papel em execução.

    Args:
        environ: Mapa opcional de variáveis de ambiente (default: `os.environ`).

    Returns:
        `0.0` para desabilitar (`HARNESS_ROLE_HEARTBEAT_SECONDS=0`), valor
        positivo configurado ou `DEFAULT_ROLE_HEARTBEAT_SECONDS` (`45.0`).
    """
    env_map = environ if environ is not None else os.environ
    raw = env_map.get("HARNESS_ROLE_HEARTBEAT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_ROLE_HEARTBEAT_SECONDS
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_ROLE_HEARTBEAT_SECONDS
    if not math.isfinite(parsed) or parsed < 0:
        return DEFAULT_ROLE_HEARTBEAT_SECONDS
    return parsed


def format_tool_target_preview(target: str) -> str:
    """Compacta e trunca o alvo de uma tool call para exibição em progresso."""
    compact = " ".join(str(target).split())
    if len(compact) <= MAX_TOOL_TARGET_PREVIEW_CHARS:
        return compact
    return f"{compact[:MAX_TOOL_TARGET_PREVIEW_CHARS]}..."


class RoleActivityTracker:
    """Rastreia de forma thread-safe a atividade de tool calls de um papel."""

    def __init__(self) -> None:
        """Inicializa contadores de atividade do papel."""
        self._lock = threading.Lock()
        self._tool_calls = 0
        self._last_action = ""
        self._last_activity_at = time.monotonic()

    def __repr__(self) -> str:
        """Retorna representação informativa da atividade acumulada."""
        return (
            f"RoleActivityTracker(tool_calls={self._tool_calls}, "
            f"last_action={self._last_action!r})"
        )

    def record(self, action: str, target: str = "") -> int:
        """Registra uma nova chamada de ferramenta e retorna o total acumulado."""
        preview = format_tool_target_preview(target)
        formatted = f"{action}({preview})" if preview else f"{action}()"
        with self._lock:
            self._tool_calls += 1
            self._last_action = formatted
            self._last_activity_at = time.monotonic()
            return self._tool_calls

    def snapshot(self) -> tuple[int, str, float]:
        """Retorna `(tool_calls, last_action, idle_seconds)` sob lock."""
        with self._lock:
            idle_seconds = max(0.0, time.monotonic() - self._last_activity_at)
            return self._tool_calls, self._last_action, idle_seconds


class RoleHeartbeatEmitter:
    """Emite batimentos periódicos em `stderr` enquanto um papel está em execução."""

    def __init__(
        self,
        role_label: str,
        enabled: bool,
        interval_seconds: float | None = None,
        tracker: RoleActivityTracker | None = None,
    ) -> None:
        """Configura o emissor de heartbeat para o papel informado.

        Args:
            role_label: Nome do papel (ex.: `test_engineer`).
            enabled: Quando False, não inicia thread de heartbeat.
            interval_seconds: Intervalo opcional; se None, lê do ambiente.
            tracker: Rastreador opcional de atividade de tool calls.
        """
        self._role_label = role_label
        self._enabled = enabled
        self._interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else resolve_role_heartbeat_seconds()
        )
        self._tracker = tracker
        self._stop_event = threading.Event()
        self._started_at = 0.0
        self._thread: threading.Thread | None = None

    def __repr__(self) -> str:
        """Retorna representação informativa do emissor."""
        return (
            f"RoleHeartbeatEmitter(role={self._role_label!r}, "
            f"interval={self._interval_seconds}, enabled={self._enabled})"
        )

    def _format_message(self) -> str:
        """Formata mensagem de heartbeat com tempo decorrido e última atividade."""
        elapsed = max(0.0, time.monotonic() - self._started_at)
        if self._tracker is None:
            return f"⏳ {self._role_label} em execução ({elapsed:.0f}s)..."
        tool_calls, last_action, _idle = self._tracker.snapshot()
        if tool_calls <= 0:
            return (
                f"⏳ {self._role_label} em execução "
                f"({elapsed:.0f}s, aguardando resposta LLM)..."
            )
        return (
            f"⏳ {self._role_label} em execução "
            f"({elapsed:.0f}s, {tool_calls} tool(s), última: {last_action})..."
        )

    def _run(self) -> None:
        """Executa o loop de emissão até que `stop()` sinalize o evento."""
        while not self._stop_event.wait(timeout=self._interval_seconds):
            emit_live_progress(self._format_message(), enabled=True)

    def start(self) -> None:
        """Inicia a daemon thread de heartbeat quando habilitado."""
        if not self._enabled or self._interval_seconds <= 0 or self._thread is not None:
            return
        self._started_at = time.monotonic()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"role-heartbeat-{self._role_label}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Encerra a thread de heartbeat de forma limpa."""
        if self._thread is None:
            return
        self._stop_event.set()
        self._thread.join(timeout=1.0)
        self._thread = None


class WorkspaceToolAdapter:
    """Adaptador sem funções aninhadas para expor tools de arquivo e MCP ao `Agent`."""

    def __init__(
        self,
        spoke_dir: Path,
        permission: RolePermission,
        mcp_server: Any | None = None,
        *,
        role_label: str = "",
        live_execution: bool = False,
        activity_tracker: RoleActivityTracker | None = None,
    ) -> None:
        """Inicializa o adaptador restrito a `spoke_dir` e `permission`."""
        self.resolved_root = spoke_dir.resolve()
        self.permission = permission
        self.mcp_server = mcp_server
        self.role_label = role_label
        self.live_execution = live_execution
        self.activity_tracker = activity_tracker or RoleActivityTracker()
        if permission == RolePermission.WRITE_CODE:
            roots = resolve_python_package_roots(self.resolved_root)
            self.write_prefixes: tuple[str, ...] = (
                tuple(f"{root.strip('/')}/" for root in roots) if roots else ("src/",)
            )
        else:
            self.write_prefixes = ALLOWED_WRITE_PREFIXES.get(permission, ())

    def _emit_tool_progress(self, action: str, target: str = "") -> None:
        """Registra a chamada no tracker e emite linha numerada em `stderr`."""
        count = self.activity_tracker.record(action, target)
        prefix = f"{self.role_label} " if self.role_label else ""
        preview = format_tool_target_preview(target)
        emit_live_progress(
            f"   ↳ {prefix}[tool #{count}]: {action}({preview})",
            enabled=self.live_execution,
        )

    def read_workspace_file(self, rel_path: str) -> str:
        """Lê arquivo relativo ao workspace do spoke."""
        self._emit_tool_progress("read_workspace_file", rel_path)
        target = (self.resolved_root / rel_path).resolve()
        if not target.is_relative_to(self.resolved_root) or not target.is_file():
            return f"ERRO: arquivo inválido ou inexistente: {rel_path}"
        return target.read_text(encoding="utf-8")

    def list_workspace_files(self, rel_dir: str = ".") -> list[str]:
        """Lista arquivos relativos sob `rel_dir` no workspace."""
        self._emit_tool_progress("list_workspace_files", rel_dir)
        base = (self.resolved_root / rel_dir).resolve()
        if not base.is_relative_to(self.resolved_root) or not base.is_dir():
            return []
        return sorted(
            path.relative_to(self.resolved_root).as_posix()
            for path in base.rglob("*")
            if path.is_file() and ".git" not in path.parts and ".venv" not in path.parts
        )[:200]

    def write_workspace_file(self, rel_path: str, content: str) -> str:
        """Grava arquivo dentro do escopo permitido para o papel ativo."""
        self._emit_tool_progress("write_workspace_file", rel_path)
        prefixes = self.write_prefixes
        norm = rel_path.replace("\\", "/").lstrip("./")
        if not any(norm.startswith(pfx) for pfx in prefixes):
            return f"ERRO: permissão {self.permission.value} permite escrita apenas em {prefixes}."
        target = (self.resolved_root / norm).resolve()
        if not target.is_relative_to(self.resolved_root):
            return "ERRO: caminho fora do workspace."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"OK: gravado {norm}"

    def _inject_default_repo_dir(self, tool_name: str, args: dict[str, Any]) -> None:
        """Injeta ``repo_dir`` do spoke quando declarado no schema e omitido pelo caller."""
        tools_attr = getattr(self.mcp_server, "tools", {})
        if not isinstance(tools_attr, Mapping) or tool_name not in tools_attr:
            return
        schema = getattr(tools_attr[tool_name], "input_schema", {})
        if not isinstance(schema, Mapping):
            return
        properties = schema.get("properties")
        if (
            isinstance(properties, Mapping)
            and "repo_dir" in properties
            and not args.get("repo_dir")
        ):
            args["repo_dir"] = str(self.resolved_root)

    def call_harness_mcp(self, tool_name: str, arguments_json: str = "{}") -> str:
        """Invoca uma tool do Control Plane `harness-mcp` in-process."""
        self._emit_tool_progress("call_harness_mcp", tool_name)
        if self.mcp_server is None:
            return "ERRO: harness-mcp não anexado."
        try:
            args = json.loads(arguments_json) if arguments_json.strip() else {}
            if isinstance(args, dict):
                self._inject_default_repo_dir(tool_name, args)
            result = self.mcp_server.call_tool(tool_name, args)
        except KeyError as exc:
            tools_attr = getattr(self.mcp_server, "tools", ())
            available = ", ".join(sorted(str(name) for name in tools_attr))
            if available:
                return f"ERRO: {exc}. Tools disponíveis: {available}"
            return f"ERRO: {exc}"
        except json.JSONDecodeError as exc:
            return f"ERRO: argumentos JSON inválidos para '{tool_name}': {exc}"
        except FileNotFoundError as exc:
            return f"ERRO: {exc}"
        except ValueError as exc:
            return f"ERRO: {exc}"
        return json.dumps(result, ensure_ascii=False)


class PydanticCoderRunner:
    """Executor nativo Pydantic AI Coder integrado ao harness-state."""

    def __init__(
        self,
        config: PydanticCoderConfig | None = None,
        agent_executor: Callable[..., Any] | None = None,
        role_executor: Callable[[AgentRole, str, Path], Any] | None = None,
        brief_builder: RoleBriefBuilder | None = None,
        validator_runner: PydanticValidatorRunner | None = None,
        mcp_server: Any | None = None,
        live_execution: bool = False,
        model_override: object | None = None,
        include_test_engineer: bool = False,
        enforce_fail_first: bool = False,
        pytest_runner: Callable[..., Any] | None = None,
    ) -> None:
        """Inicializa o runner com configuração opcional e executores plugáveis.

        Args:
            config: Configuração do runtime ou None para resolução automática.
            agent_executor: Injetor legado opcional para mocks em testes.
            role_executor: Executor opcional chamado por papel (`role, brief, spoke_dir`).
            brief_builder: Construtor de briefs isolados por papel.
            validator_runner: Agente Pydantic AI unificado para `AgentRole.VERIFIER`.
            mcp_server: Instância opcional de `HarnessMCPServer` in-process.
            live_execution: Quando True, invoca `pydantic_ai.Agent` real para papéis sem executor injetado.
            model_override: Modelo Pydantic AI opcional (ex.: `FunctionModel` em testes).
            include_test_engineer: Quando True, executa `AgentRole.TEST_ENGINEER` antes do `CODER`.
            enforce_fail_first: Quando True, exige prova `Red → Green` para requisitos da mudança.
            pytest_runner: Executor plugável opcional para testes do gate Fail-First.
        """
        self.config = config or resolve_pydantic_coder_settings()
        self.agent_executor = agent_executor
        self.role_executor = role_executor
        self.brief_builder = brief_builder or RoleBriefBuilder()
        self.validator_runner = validator_runner
        self.mcp_server = mcp_server
        self.live_execution = live_execution
        self.model_override = model_override
        self.include_test_engineer = include_test_engineer
        self.enforce_fail_first = enforce_fail_first
        self.pytest_runner = pytest_runner
        self._last_pipeline_passed: bool = True
        self._last_gate_failures: list[str] = []

    def attach_mcp_server(self, mcp_server: Any) -> None:
        """Conecta uma instância de `HarnessMCPServer` in-process ao runner."""
        self.mcp_server = mcp_server

    def _register_role_tools(
        self,
        agent: Any,
        permission: RolePermission,
        spoke_dir: Path,
        *,
        role_label: str = "",
        activity_tracker: RoleActivityTracker | None = None,
    ) -> None:
        """Registra tools reais de leitura/escrita (por permissão) e MCP no `Agent`."""
        adapter = WorkspaceToolAdapter(
            spoke_dir,
            permission,
            self.mcp_server,
            role_label=role_label,
            live_execution=self.live_execution,
            activity_tracker=activity_tracker,
        )
        agent.tool_plain(adapter.read_workspace_file)
        agent.tool_plain(adapter.list_workspace_files)
        if permission in ALLOWED_WRITE_PREFIXES:
            agent.tool_plain(adapter.write_workspace_file)
        if self.mcp_server is not None:
            agent.tool_plain(adapter.call_harness_mcp)

    def _build_usage_limits(self) -> UsageLimits | None:
        """Constrói `UsageLimits` quando `max_request_limit` é positivo."""
        if self.config.max_request_limit > 0:
            return UsageLimits(request_limit=self.config.max_request_limit)
        return None

    def _execute_role_agent(
        self,
        model: object,
        system_prompt: str,
        role: AgentRole,
        spoke_dir: Path,
        usage_limits: UsageLimits | None,
    ) -> str:
        """Instancia e executa um `Agent` Pydantic AI para um papel e modelo."""
        agent: Agent[None, str] = Agent(
            model=model,  # type: ignore[arg-type]
            output_type=str,
            system_prompt=system_prompt,
        )
        tracker = RoleActivityTracker()
        if spoke_dir.is_dir():
            self._register_role_tools(
                agent,
                ROLE_PERMISSIONS[role],
                spoke_dir,
                role_label=role.value,
                activity_tracker=tracker,
            )
        user_prompt = (
            f"Execute role '{role.value}' for workspace '{spoke_dir.name}'. "
            "Follow all rules in the system prompt strictly and return a concise structured result."
        )
        role_timeout = resolve_role_timeout_seconds()
        heartbeat = RoleHeartbeatEmitter(
            role_label=role.value,
            enabled=self.live_execution,
            tracker=tracker,
        )
        heartbeat.start()
        try:
            return str(
                run_agent_sync_safe(
                    agent,
                    user_prompt,
                    usage_limits=usage_limits,
                    timeout_seconds=role_timeout,
                ).output
            )
        finally:
            heartbeat.stop()

    def _resolve_tier_brief(
        self,
        tier: LLMTierSpec,
        base_brief: str,
        role: AgentRole,
        spoke_dir: Path,
        change: ChangeProposal | None,
        diff: str,
        target_files: list[Path] | None,
        extra_feedback: str,
    ) -> str:
        """Retorna o brief adequado ao tier, compactando apenas no fallback Ollama."""
        if not tier.is_ollama_fallback or change is None:
            return base_brief
        repo_dir = spoke_dir if spoke_dir.is_dir() else None
        return self._build_role_brief(
            role,
            change,
            diff,
            target_files or [],
            extra_feedback=extra_feedback,
            active_provider="ollama",
            repo_dir=repo_dir,
        )

    def _run_pydantic_ai_role(
        self,
        role: AgentRole,
        brief: str,
        spoke_dir: Path,
        change: ChangeProposal | None = None,
        diff: str = "",
        target_files: list[Path] | None = None,
        extra_feedback: str = "",
    ) -> str:
        """Executa o papel usando `pydantic_ai.Agent` com failover `opencode → openrouter → ollama`.

        O orçamento de tokens (`ROLE_TOKEN_BUDGETS`) é ativado exclusivamente
        quando a execução cai no fallback `ollama`.
        """

        t_role = time.monotonic()
        usage_limits = self._build_usage_limits()
        emit_live_progress(
            f"🤖 Papel {role.value} iniciado ({spoke_dir.name})...",
            enabled=self.live_execution,
        )
        if self.model_override is not None:
            output = self._execute_role_agent(
                self.model_override, brief, role, spoke_dir, usage_limits
            )
            emit_live_progress(
                f"✓ Orquestrador: papel {role.value} concluído em "
                f"{time.monotonic() - t_role:.1f}s.",
                enabled=self.live_execution,
            )
            return output

        tiers = resolve_llm_tier_chain(
            primary_model_override=self.config.model_name or "",
            base_url_override=self.config.base_url or "",
            api_key_override=self.config.api_key or "",
        )
        last_error: Exception | None = None
        for tier in tiers:
            tier_brief = self._resolve_tier_brief(
                tier,
                brief,
                role,
                spoke_dir,
                change,
                diff,
                target_files,
                extra_feedback,
            )
            tier_label = format_tier_label(tier)
            emit_live_progress(
                f"🤖 Tier {tier_label} executando {role.value}...",
                enabled=self.live_execution,
            )
            try:
                model = build_tier_pydantic_model(tier)
                output = self._execute_role_agent(
                    model, tier_brief, role, spoke_dir, usage_limits
                )
                emit_live_progress(
                    f"✓ Orquestrador: papel {role.value} concluído em "
                    f"{time.monotonic() - t_role:.1f}s.",
                    enabled=self.live_execution,
                )
                return output
            except LLM_FAILOVER_EXCEPTIONS as exc:
                last_error = exc
                detail = " ".join(str(exc).split())[:200]
                emit_live_progress(
                    f"⚠️ Tier {tier_label} falhou ({type(exc).__name__}: {detail}); "
                    "tentando próximo tier...",
                    enabled=self.live_execution,
                )
        raise RuntimeError(
            f"Todos os tiers LLM falharam para o papel {role.value}: {last_error}"
        ) from last_error

    def _build_role_brief(
        self,
        role: AgentRole,
        change: ChangeProposal,
        diff: str,
        target_files: list[Path],
        extra_feedback: str = "",
        active_provider: str | None = None,
        repo_dir: Path | None = None,
        modularity_report: ModularitySensorReport | None = None,
    ) -> str:
        """Monta brief isolado acrescido de ferramentas MCP e feedback opcional."""
        brief = self.brief_builder.build(
            role,
            change,
            target_files,
            diff=diff,
            active_provider=active_provider,
            repo_dir=repo_dir,
            modularity_report=modularity_report,
        )
        if extra_feedback.strip():
            brief = f"{brief}\n\n## Previous Round Feedback\n{extra_feedback.strip()}"
        if self.mcp_server is not None:
            catalog = format_mcp_tool_catalog(self.mcp_server.list_tools())
            repo_line = f"Active repo_dir: {repo_dir}\n" if repo_dir is not None else ""
            brief = (
                f"{brief}\n\n"
                "## Available MCP Tools (harness-mcp)\n"
                f"{repo_line}{catalog}"
            )
        return brief

    def _invoke_role(
        self,
        role: AgentRole,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        extra_feedback: str = "",
        modularity_report: ModularitySensorReport | None = None,
    ) -> RoleStepResult:
        """Executa um único papel com seu brief isolado."""
        brief = self._build_role_brief(
            role,
            change,
            diff,
            target_files,
            extra_feedback=extra_feedback,
            repo_dir=spoke_dir if spoke_dir.is_dir() else None,
            modularity_report=modularity_report,
        )
        permission = ROLE_PERMISSIONS[role]
        if self.role_executor is not None:
            output = str(self.role_executor(role, brief, spoke_dir))
        elif role == AgentRole.VERIFIER and self.validator_runner is not None:
            verdict = self.validator_runner.verify_change(
                change, brief, spoke_dir, diff=diff
            )
            status = "APPROVED" if verdict.approved else "REJECTED"
            output = f"[VERIFIER:{status} {verdict.score}/100] {verdict.summary}"
        elif (
            role == AgentRole.VERIFIER
            and self.mcp_server is not None
            and spoke_dir.is_dir()
        ):
            sensor_result = self.mcp_server.call_tool(
                "run_sensors", {"repo_dir": str(spoke_dir)}
            )
            output = f"[VERIFIER:MCP passed={sensor_result['passed']}]"
        elif (self.live_execution or self.model_override is not None) and (
            self.model_override is not None or self.is_pydantic_ai_available()
        ):
            output = self._run_pydantic_ai_role(
                role,
                brief,
                spoke_dir,
                change=change,
                diff=diff,
                target_files=target_files,
                extra_feedback=extra_feedback,
            )
        elif not self.is_pydantic_ai_available():
            output = (
                f"[PydanticCoderRunner] Papel {role.value} simulado "
                "(pydantic_ai ausente no ambiente)."
            )
        else:
            output = f"[PydanticCoderRunner] Papel {role.value} concluído."
        return RoleStepResult(
            role=role,
            permission=permission,
            brief=brief,
            output=output,
        )

    def _extract_change_req_ids(self, change: ChangeProposal) -> list[str]:
        """Extrai `REQ-IDs` únicos declarados no `ChangeProposal`."""
        req_ids: list[str] = []
        for affected in change.affected_capabilities:
            for req in affected.requirements:
                cleaned = str(req).strip().strip("[]")
                if cleaned and cleaned not in req_ids:
                    req_ids.append(cleaned)
        return req_ids

    def _check_deliverable_gate(
        self,
        req_ids: list[str],
        baseline_snapshot: str | None,
        spoke_dir: Path,
    ) -> bool:
        """Exige artefato rastreável (delta no spoke git) quando a onda tem requisitos.

        Args:
            req_ids: Requisitos extraídos do `ChangeProposal` (vazio = gate inerte).
            baseline_snapshot: Snapshot capturado antes da execução dos papéis.
            spoke_dir: Diretório raiz do spoke.

        Returns:
            True quando não há requisitos ou houve delta; False caso contrário.
        """
        if not req_ids:
            return True
        if baseline_snapshot is None:
            self._last_gate_failures.append(
                "deliverable: spoke git não auditável; artefato não comprovável"
            )
            return False
        final_snapshot = snapshot_spoke_state(spoke_dir)
        if final_snapshot is None:
            self._last_gate_failures.append(
                "deliverable: snapshot final do spoke git indisponível"
            )
            return False
        if final_snapshot == baseline_snapshot:
            self._last_gate_failures.append(
                "deliverable: nenhum arquivo/diff produzido pela onda"
            )
            return False
        return True

    def _needs_test_engineer(self, req_ids: list[str]) -> bool:
        """Indica se o `TEST_ENGINEER` deve anteceder o `CODER` na rodada."""
        return self.include_test_engineer or (self.enforce_fail_first and bool(req_ids))

    def _record_gate_failures(
        self, red_ok: bool, sensors_ok: bool, green_ok: bool
    ) -> None:
        """Registra no ledger os gates Fail-First/Sensores reprovados."""
        for name, ok in (
            ("fail_first_red", red_ok),
            ("sensors", sensors_ok),
            ("fail_first_green", green_ok),
        ):
            if not ok:
                self._last_gate_failures.append(name)

    def _run_fail_first_red_gate(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        req_ids: list[str],
        results: list[RoleStepResult],
    ) -> bool:
        """Executa prova `Red` antes do `CODER` e aciona retry único no `TEST_ENGINEER`."""
        if not self.enforce_fail_first or not req_ids or not spoke_dir.is_dir():
            return True
        red_ok, exit_code, output = verify_fail_first_red(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        if red_ok:
            return True
        results.append(
            self._invoke_role(
                AgentRole.TEST_ENGINEER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=(
                    f"Fail-First Red not proven (exit={exit_code}): {output}. "
                    "Write a @pytest.mark.spec test that fails before implementation."
                ),
            )
        )
        red_ok_after, _, _ = verify_fail_first_red(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        return red_ok_after

    def _run_fail_first_green_gate(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        req_ids: list[str],
        results: list[RoleStepResult],
    ) -> bool:
        """Executa prova `Green` após o `CODER` e aciona retry único se falhar."""
        if not self.enforce_fail_first or not req_ids or not spoke_dir.is_dir():
            return True
        green_ok, exit_code, output = verify_fail_first_green(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        if green_ok:
            return True
        results.append(
            self._invoke_role(
                AgentRole.CODER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=(
                    f"Fail-First Green failed (exit={exit_code}): {output}. "
                    "Adjust src/ until @pytest.mark.spec tests pass."
                ),
            )
        )
        green_ok_after, _, _ = verify_fail_first_green(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        return green_ok_after

    def _run_post_coder_sensors(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        results: list[RoleStepResult],
    ) -> bool:
        """Executa sensores via MCP após `CODER` e reexecuta `CODER` 1x se falharem."""
        if self.mcp_server is None or not spoke_dir.is_dir():
            return True
        sensor_result = self.mcp_server.call_tool(
            "run_sensors", {"repo_dir": str(spoke_dir)}
        )
        if sensor_result.get("passed", True):
            return True
        violations = [
            *sensor_result.get("ast_violations", []),
            *sensor_result.get("cicd_violations", []),
        ]
        results.append(
            self._invoke_role(
                AgentRole.CODER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=f"Fix sensor violations: {violations}",
            )
        )
        recheck = self.mcp_server.call_tool(
            "run_sensors", {"repo_dir": str(spoke_dir)}
        )
        return bool(recheck.get("passed", True))

    def _run_modularity_review_loop(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        req_ids: list[str],
        modularity_report: ModularitySensorReport | None,
        results: list[RoleStepResult],
    ) -> bool:
        """Executa `MODULARITY_REVIEWER` (máx. 1 volta estrutural) e revalida sensores/Green."""
        review_step = self._invoke_role(
            AgentRole.MODULARITY_REVIEWER,
            change,
            spoke_dir,
            diff,
            target_files,
            modularity_report=modularity_report,
        )
        results.append(review_step)
        if not output_has_must_findings(review_step.output):
            return True
        results.append(
            self._invoke_role(
                AgentRole.CODER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=review_step.output,
            )
        )
        post_sensors_ok = self._run_post_coder_sensors(
            change, spoke_dir, diff, target_files, results
        )
        post_green_ok = self._run_fail_first_green_gate(
            change, spoke_dir, diff, target_files, req_ids, results
        )
        return post_sensors_ok and post_green_ok

    def _run_idiom_review_loop(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        max_rounds: int,
        results: list[RoleStepResult],
    ) -> None:
        """Executa `IDIOM_REVIEWER` e reenvia findings `must` ao `CODER` (máx. `max_rounds`)."""
        for round_idx in range(max(1, max_rounds)):
            review_step = self._invoke_role(
                AgentRole.IDIOM_REVIEWER, change, spoke_dir, diff, target_files
            )
            results.append(review_step)
            if not output_has_must_findings(review_step.output):
                return
            if round_idx == max_rounds - 1:
                return
            results.append(
                self._invoke_role(
                    AgentRole.CODER,
                    change,
                    spoke_dir,
                    diff,
                    target_files,
                    extra_feedback=review_step.output,
                )
            )

    def _preflight_python_test_env(self, spoke_dir: Path) -> None:
        """Valida o ambiente Python/pytest do spoke antes de invocar papéis."""
        if self.pytest_runner is not None:
            return
        if not (self.enforce_fail_first or self.include_test_engineer):
            return
        if not spoke_dir.is_dir() or not is_python_repository(spoke_dir):
            return
        verified_cmd = validate_python_test_environment(spoke_dir)
        emit_live_progress(
            f"✓ Ambiente Python/pytest validado: {' '.join(verified_cmd)}",
            enabled=self.live_execution,
        )

    def execute_role_pipeline(
        self,
        task: SubTask,
        spec_path: Path,
        spoke_dir: Path,
        feedback: str = "",
        diff: str = "",
    ) -> list[RoleStepResult]:
        """Executa o pipeline multi-agente com papéis isolados e Idiom Reviewer condicional.

        Args:
            task: Subtarefa em execução.
            spec_path: Caminho do Change Proposal ou spec legada.
            spoke_dir: Raiz local do repositório spoke.
            feedback: Feedback de falha/erro da rodada anterior.
            diff: Diff unificado atual para roteamento do Language Pack.

        Returns:
            Lista ordenada de `RoleStepResult` produzidos na rodada.
        """
        self._preflight_python_test_env(spoke_dir)
        change = build_change_from_task(task, spec_path)
        target_files = [spec_path] if spec_path.is_file() else []
        results: list[RoleStepResult] = []
        self._last_gate_failures = []
        req_ids = self._extract_change_req_ids(change)
        baseline_snapshot = snapshot_spoke_state(spoke_dir) if req_ids else None

        if change.change_type == "bug" or feedback.strip():
            results.append(
                self._invoke_role(
                    AgentRole.RCA_INVESTIGATOR,
                    change,
                    spoke_dir,
                    diff,
                    target_files,
                    extra_feedback=feedback,
                )
            )

        if self._needs_test_engineer(req_ids):
            results.append(
                self._invoke_role(
                    AgentRole.TEST_ENGINEER, change, spoke_dir, diff, target_files
                )
            )
        red_ok = self._run_fail_first_red_gate(
            change, spoke_dir, diff, target_files, req_ids, results
        )

        results.append(
            self._invoke_role(AgentRole.CODER, change, spoke_dir, diff, target_files)
        )
        sensors_ok = self._run_post_coder_sensors(
            change, spoke_dir, diff, target_files, results
        )
        green_ok = self._run_fail_first_green_gate(
            change, spoke_dir, diff, target_files, req_ids, results
        )
        deliverable_ok = self._check_deliverable_gate(
            req_ids, baseline_snapshot, spoke_dir
        )
        self._record_gate_failures(red_ok, sensors_ok, green_ok)
        self._last_pipeline_passed = (
            red_ok and sensors_ok and green_ok and deliverable_ok
        )

        mod_decision = evaluate_modularity_review_trigger(
            diff=diff,
            language=self.brief_builder.language,
            repo_dir=spoke_dir if spoke_dir.is_dir() else None,
        )
        if mod_decision.should_invoke:
            mod_ok = self._run_modularity_review_loop(
                change,
                spoke_dir,
                diff,
                target_files,
                req_ids,
                mod_decision.report,
                results,
            )
            if not mod_ok:
                self._last_gate_failures.append("modularity_review")
            self._last_pipeline_passed = self._last_pipeline_passed and mod_ok

        decision = evaluate_idiom_review_trigger(
            diff, language=self.brief_builder.language
        )
        if decision.should_invoke:
            self._run_idiom_review_loop(
                change,
                spoke_dir,
                diff,
                target_files,
                decision.max_rounds,
                results,
            )

        results.append(
            self._invoke_role(AgentRole.VERIFIER, change, spoke_dir, diff, target_files)
        )
        return results

    def is_pydantic_ai_available(self) -> bool:
        """Verifica se o pacote pydantic_ai está instalado no ambiente.

        Returns:
            True se pydantic_ai estiver disponível para importação.
        """
        return importlib.util.find_spec("pydantic_ai") is not None

    async def run_task(
        self,
        task: SubTask,
        spec_path: Path,
        spoke_dir: Path,
        feedback: str = "",
        diff: str = "",
    ) -> tuple[int, str]:
        """Executa a tarefa no diretório do repositório alvo.

        Args:
            task: Subtarefa atribuída ao agente.
            spec_path: Caminho do arquivo da especificação SDD ou Change Proposal.
            spoke_dir: Diretório raiz do módulo spoke.
            feedback: Mensagem de erro ou violação da rodada anterior.
            diff: Diff unificado opcional para ativação condicional do `IDIOM_REVIEWER`.

        Returns:
            Tupla contendo `(exit_code, output_text)`.
        """
        if self.agent_executor is not None:
            res = self.agent_executor(
                task=task,
                spec_path=spec_path,
                spoke_dir=spoke_dir,
                feedback=feedback,
            )
            return (0, str(res)) if res is not None else (0, "Success")

        steps = await asyncio.to_thread(
            self.execute_role_pipeline,
            task=task,
            spec_path=spec_path,
            spoke_dir=spoke_dir,
            feedback=feedback,
            diff=diff,
        )
        executed_roles = ", ".join(step.role.value for step in steps)
        summary = (
            f"[PydanticCoderRunner] Tarefa {task.id} em {task.repo} "
            f"executada via papéis [{executed_roles}]."
        )
        if self._last_gate_failures:
            failed = "; ".join(self._last_gate_failures)
            summary = f"{summary} [gates reprovados: {failed}]"
        exit_code = 0 if self._last_pipeline_passed else 1
        return exit_code, summary

    def build_system_prompt(self, feedback: str = "") -> str:
        """Monta o prompt de sistema do coder agent integrando feedbacks anteriores.

        Args:
            feedback: Mensagem de erro ou violação da rodada anterior.

        Returns:
            String contendo a instrução completa do agente.
        """
        if not feedback:
            return CODER_SYSTEM_INSTRUCTION
        return f"{CODER_SYSTEM_INSTRUCTION}\n\n[Previous Feedback to Fix]:\n{feedback}"

    def build_rca_prompt(self, diagnostic_context: str = "") -> str:
        """Monta a instrução do subagente especialista em Root Cause Analysis.

        Args:
            diagnostic_context: Contexto de falha ou stack trace do teste.

        Returns:
            String contendo a instrução do subagente RCA.
        """
        if not diagnostic_context:
            return RCA_SUBAGENT_INSTRUCTION
        return f"{RCA_SUBAGENT_INSTRUCTION}\n\n[Failure to Analyze]:\n{diagnostic_context}"

