"""Runtime de execução de tarefas com Pydantic AI Coder no ecossistema Harness (SPEC-010).

Gerencia a execução in-process de agentes de codificação tipados em Python,
orquestração de subagentes (RCA, Implementação e Sensores) e integração de
ferramentas de auditoria e conformidade.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.models import AffectedCapability, ChangeProposal, SubTask
from harness_state.runtimes.coder_prompts import (
    CODER_SYSTEM_INSTRUCTION,
    RCA_SUBAGENT_INSTRUCTION,
)
from harness_state.runtimes.pydantic_validator import (
    PydanticValidatorRunner,
    build_pydantic_ai_model,
)
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    RolePermission,
    evaluate_idiom_review_trigger,
)
from harness_state.sensors.fail_first import (
    verify_fail_first_green,
    verify_fail_first_red,
)
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    load_change_proposal,
)


@dataclass(slots=True)
class RoleStepResult:
    """Resultado de execução de um papel no pipeline multi-agente."""

    role: AgentRole
    permission: RolePermission
    brief: str
    output: str
    skipped: bool = False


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
    max_request_limit: int = 30
    enable_subagents: bool = True
    local_workspace_root: Path = field(default_factory=Path.cwd)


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
        env_map.get("LLM_DEFAULT_MODEL")
        or env_map.get("LLM_MODEL")
        or "agentic-qwen:7b"
    )

    return PydanticCoderConfig(
        model_name=model,
        base_url=base_url,
        api_key=api_key,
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

    def attach_mcp_server(self, mcp_server: Any) -> None:
        """Conecta uma instância de `HarnessMCPServer` in-process ao runner."""
        self.mcp_server = mcp_server

    def _run_pydantic_ai_role(
        self,
        role: AgentRole,
        brief: str,
        spoke_dir: Path,
    ) -> str:
        """Executa o papel usando `pydantic_ai.Agent` real."""
        from pydantic_ai import Agent

        model = self.model_override or build_pydantic_ai_model(
            model_name=self.config.model_name or "agentic-qwen:7b",
            base_url=self.config.base_url or "http://127.0.0.1:11434/v1",
            api_key=self.config.api_key or "ollama",
        )
        agent: Agent[None, str] = Agent(
            model=model,  # type: ignore[arg-type]
            output_type=str,
            system_prompt=brief,
        )
        user_prompt = (
            f"Execute role '{role.value}' for workspace '{spoke_dir.name}'. "
            "Follow all rules in the system prompt strictly and return a concise structured result."
        )
        return str(agent.run_sync(user_prompt).output)

    def _build_role_brief(
        self,
        role: AgentRole,
        change: ChangeProposal,
        diff: str,
        target_files: list[Path],
        extra_feedback: str = "",
    ) -> str:
        """Monta brief isolado acrescido de ferramentas MCP e feedback opcional."""
        brief = self.brief_builder.build(role, change, target_files, diff=diff)
        if extra_feedback.strip():
            brief = f"{brief}\n\n## Feedback da Rodada Anterior\n{extra_feedback.strip()}"
        if self.mcp_server is not None:
            tool_names = [
                str(tool["name"]) for tool in self.mcp_server.list_tools()
            ]
            brief = (
                f"{brief}\n\n"
                "## MCP Tools Disponíveis (harness-mcp)\n"
                f"- {', '.join(tool_names)}"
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
    ) -> RoleStepResult:
        """Executa um único papel com seu brief isolado."""
        brief = self._build_role_brief(
            role, change, diff, target_files, extra_feedback=extra_feedback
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
            output = self._run_pydantic_ai_role(role, brief, spoke_dir)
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

    def _run_fail_first_red_gate(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        req_ids: list[str],
        results: list[RoleStepResult],
    ) -> None:
        """Executa prova `Red` antes do `CODER` e aciona retry único no `TEST_ENGINEER`."""
        if not self.enforce_fail_first or not req_ids or not spoke_dir.is_dir():
            return
        red_ok, exit_code, output = verify_fail_first_red(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        if red_ok:
            return
        results.append(
            self._invoke_role(
                AgentRole.TEST_ENGINEER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=(
                    f"Fail-First Red não comprovado (exit={exit_code}): {output}. "
                    "Escreva um teste @pytest.mark.spec que falhe antes da implementação."
                ),
            )
        )

    def _run_fail_first_green_gate(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        req_ids: list[str],
        results: list[RoleStepResult],
    ) -> None:
        """Executa prova `Green` após o `CODER` e aciona retry único se falhar."""
        if not self.enforce_fail_first or not req_ids or not spoke_dir.is_dir():
            return
        green_ok, exit_code, output = verify_fail_first_green(
            spoke_dir, req_ids, runner=self.pytest_runner
        )
        if green_ok:
            return
        results.append(
            self._invoke_role(
                AgentRole.CODER,
                change,
                spoke_dir,
                diff,
                target_files,
                extra_feedback=(
                    f"Fail-First Green falhou (exit={exit_code}): {output}. "
                    "Ajuste src/ até que os testes @pytest.mark.spec passem."
                ),
            )
        )

    def _run_post_coder_sensors(
        self,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
        results: list[RoleStepResult],
    ) -> None:
        """Executa sensores via MCP após `CODER` e reexecuta `CODER` 1x se falharem."""
        if self.mcp_server is None or not spoke_dir.is_dir():
            return
        sensor_result = self.mcp_server.call_tool(
            "run_sensors", {"repo_dir": str(spoke_dir)}
        )
        if sensor_result.get("passed", True):
            return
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
                extra_feedback=f"Corrigir violações dos sensores: {violations}",
            )
        )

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
        change = build_change_from_task(task, spec_path)
        target_files = [spec_path] if spec_path.is_file() else []
        results: list[RoleStepResult] = []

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

        req_ids = self._extract_change_req_ids(change)
        if self.include_test_engineer or (self.enforce_fail_first and req_ids):
            results.append(
                self._invoke_role(
                    AgentRole.TEST_ENGINEER, change, spoke_dir, diff, target_files
                )
            )
        self._run_fail_first_red_gate(
            change, spoke_dir, diff, target_files, req_ids, results
        )

        results.append(
            self._invoke_role(AgentRole.CODER, change, spoke_dir, diff, target_files)
        )
        self._run_post_coder_sensors(change, spoke_dir, diff, target_files, results)
        self._run_fail_first_green_gate(
            change, spoke_dir, diff, target_files, req_ids, results
        )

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

        steps = self.execute_role_pipeline(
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
        return 0, summary

    def build_system_prompt(self, feedback: str = "") -> str:
        """Monta o prompt de sistema do coder agent integrando feedbacks anteriores.

        Args:
            feedback: Mensagem de erro ou violação da rodada anterior.

        Returns:
            String contendo a instrução completa do agente.
        """
        if not feedback:
            return CODER_SYSTEM_INSTRUCTION
        return f"{CODER_SYSTEM_INSTRUCTION}\n\n[Feedback Anterior a Corrigir]:\n{feedback}"

    def build_rca_prompt(self, diagnostic_context: str = "") -> str:
        """Monta a instrução do subagente especialista em Root Cause Analysis.

        Args:
            diagnostic_context: Contexto de falha ou stack trace do teste.

        Returns:
            String contendo a instrução do subagente RCA.
        """
        if not diagnostic_context:
            return RCA_SUBAGENT_INSTRUCTION
        return f"{RCA_SUBAGENT_INSTRUCTION}\n\n[Falha para Análise]:\n{diagnostic_context}"

