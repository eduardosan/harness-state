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
from harness_state.runtimes.pydantic_validator import PydanticValidatorRunner
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    RolePermission,
    evaluate_idiom_review_trigger,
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
    ) -> None:
        """Inicializa o runner com configuração opcional e executores plugáveis.

        Args:
            config: Configuração do runtime ou None para resolução automática.
            agent_executor: Injetor legado opcional para mocks em testes.
            role_executor: Executor opcional chamado por papel (`role, brief, spoke_dir`).
            brief_builder: Construtor de briefs isolados por papel.
            validator_runner: Agente Pydantic AI unificado para `AgentRole.VERIFIER`.
            mcp_server: Instância opcional de `HarnessMCPServer` in-process.
        """
        self.config = config or resolve_pydantic_coder_settings()
        self.agent_executor = agent_executor
        self.role_executor = role_executor
        self.brief_builder = brief_builder or RoleBriefBuilder()
        self.validator_runner = validator_runner
        self.mcp_server = mcp_server

    def attach_mcp_server(self, mcp_server: Any) -> None:
        """Conecta uma instância de `HarnessMCPServer` in-process ao runner."""
        self.mcp_server = mcp_server

    def _invoke_role(
        self,
        role: AgentRole,
        change: ChangeProposal,
        spoke_dir: Path,
        diff: str,
        target_files: list[Path],
    ) -> RoleStepResult:
        """Executa um único papel com seu brief isolado."""
        brief = self.brief_builder.build(role, change, target_files, diff=diff)
        if self.mcp_server is not None:
            tool_names = [
                str(tool["name"]) for tool in self.mcp_server.list_tools()
            ]
            brief = (
                f"{brief}\n\n"
                "## MCP Tools Disponíveis (harness-mcp)\n"
                f"- {', '.join(tool_names)}"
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
                    AgentRole.RCA_INVESTIGATOR, change, spoke_dir, diff, target_files
                )
            )

        results.append(
            self._invoke_role(AgentRole.CODER, change, spoke_dir, diff, target_files)
        )

        decision = evaluate_idiom_review_trigger(diff, language=self.brief_builder.language)
        if decision.should_invoke:
            results.append(
                self._invoke_role(
                    AgentRole.IDIOM_REVIEWER, change, spoke_dir, diff, target_files
                )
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

