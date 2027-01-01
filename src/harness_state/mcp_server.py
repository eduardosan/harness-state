"""Servidor MCP local (`harness-mcp`) com paridade estrita à CLI (REQ-AR-01)."""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from harness_state import baseline, judge
from harness_state.capabilities import (
    build_catalog,
    find_restricted_repos_in_manifest,
    load_all_capability_nodes,
    load_all_requirements,
    load_manifest,
)
from harness_state.contracts import verify_contracts_against_ast
from harness_state.learner import LearnerTelemetryUnavailableError
from harness_state.learning.service import (
    approve_learning_record,
    check_bug_learnings,
    discard_learning_record,
    record_bug_learning,
    synthesize_learnings,
)
from harness_state.mcp_config import (
    build_mcp_client_config,
    ensure_git_info_exclude,
    resolve_git_exclude_path,
    write_mcp_client_config,
)
from harness_state.models import RequirementSpec
from harness_state.obsidian_markdown import strip_obsidian_wikilink
from harness_state.runtimes.llm_tiers import LLMTiersExhaustedError
from harness_state.runtimes.pydantic_validator import PydanticValidatorRunner
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    load_language_pack,
)
from harness_state.sensors.ast_sensor import check_file as check_ast_file
from harness_state.sensors.cicd_sensor import CICDValidator
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift,
    check_spec_code_drift_for_files,
    check_traceability,
    contract_relevant_for_repo,
    get_git_changed_python_files,
    has_matching_repo_owner,
)
from harness_state.sensors.modularity_sensor import analyze_diff_modularity
from harness_state.sensors.obsidian_sensor import resolve_obsidian_link_target
from harness_state.spec.code_to_spec import sync_code_to_spec
from harness_state.spec.discovery import SpecDiscoveryEngine
from harness_state.spec.lifecycle import (
    create_change_proposal,
    load_change_proposal,
    record_wave_completion,
)
from harness_state.workspace_sync import sync_workspace_context

__all__ = [
    "HarnessMCPServer",
    "MCPToolDefinition",
    "build_mcp_client_config",
    "create_mcp_server",
    "ensure_git_info_exclude",
    "make_jsonrpc_error",
    "make_jsonrpc_response",
    "normalize_capability_id",
    "resolve_git_exclude_path",
    "write_mcp_client_config",
]


@dataclass(frozen=True, slots=True)
class MCPToolDefinition:
    """Definição declarativa de uma tool exposta pelo servidor `harness-mcp`."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]


def make_jsonrpc_response(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Empacota uma resposta JSON-RPC 2.0 de sucesso."""
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def make_jsonrpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    """Empacota uma resposta JSON-RPC 2.0 de erro."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def normalize_capability_id(raw: str) -> str:
    """Normaliza identificador de capability removendo wikilinks Obsidian e espaços.

    Args:
        raw: Identificador bruto, possivelmente envolvido por ``[[...]]`` e alias ``|...``.

    Returns:
        Identificador limpo da capability sem delimitadores de wikilink nem espaços extras.
    """
    return strip_obsidian_wikilink(raw)


def collect_sensor_python_targets(
    repo_dir: Path,
    files: list[str],
) -> list[Path]:
    """Resolve arquivos Python alvo para execução do sensor AST via MCP."""
    if files:
        targets: list[Path] = []
        for raw_file in files:
            path = Path(raw_file)
            resolved = path if path.is_absolute() else repo_dir / path
            if resolved.is_file() and resolved.suffix == ".py":
                targets.append(resolved)
        return sorted(targets)

    discovered: list[Path] = []
    for folder in ("src", "tests"):
        base = repo_dir / folder
        if base.is_dir():
            discovered.extend(sorted(base.rglob("*.py")))
    return discovered


class HarnessMCPServer:
    """Control Plane local expondo operações determinísticas via MCP stdio/JSON-RPC 2.0."""

    def __init__(
        self,
        spec_hub_dir: Path,
        workspace_root: Path,
        validator_runner: Any | None = None,
    ) -> None:
        """Inicializa o servidor MCP com o spec-hub, workspace e validador opcional."""
        self.spec_hub_dir = spec_hub_dir
        self.workspace_root = workspace_root
        self.validator_runner = validator_runner
        self.tools = self._register_tools()

    def _register_tools(self) -> dict[str, MCPToolDefinition]:
        """Registra as 19 tools canônicas com paridade ao motor Python da CLI."""
        definitions = [
            MCPToolDefinition(
                name="cap_tree",
                description="Lista árvore de capabilities, dependências e DAGs do spec-hub.",
                input_schema={"type": "object", "properties": {}},
                handler=self._tool_cap_tree,
            ),
            MCPToolDefinition(
                name="cap_get",
                description="Retorna detalhes, contratos, code_owners e REQ-IDs de uma capability.",
                input_schema={
                    "type": "object",
                    "required": ["capability_id"],
                    "properties": {"capability_id": {"type": "string"}},
                },
                handler=self._tool_cap_get,
            ),
            MCPToolDefinition(
                name="propose_change",
                description="Descobre requisitos relacionados e cria Change Proposal em changes/active/.",
                input_schema={
                    "type": "object",
                    "required": ["capability_id", "intent"],
                    "properties": {
                        "capability_id": {"type": "string"},
                        "intent": {"type": "string"},
                        "change_type": {"type": "string"},
                    },
                },
                handler=self._tool_propose_change,
            ),
            MCPToolDefinition(
                name="get_role_brief",
                description="Gera brief isolado para um papel multi-agente (budget aplicado apenas no fallback ollama).",
                input_schema={
                    "type": "object",
                    "required": ["role", "change_path"],
                    "properties": {
                        "role": {"type": "string"},
                        "change_path": {"type": "string"},
                        "target_files": {"type": "array", "items": {"type": "string"}},
                        "diff": {"type": "string"},
                        "language": {"type": "string"},
                        "provider": {"type": "string"},
                        "enforce_token_budget": {"type": "boolean"},
                        "repo_dir": {"type": "string"},
                    },
                },
                handler=self._tool_get_role_brief,
            ),
            MCPToolDefinition(
                name="get_language_rules",
                description="Retorna regras core e deep specs roteadas do Language Pack.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "language": {"type": "string"},
                        "diff": {"type": "string"},
                    },
                },
                handler=self._tool_get_language_rules,
            ),
            MCPToolDefinition(
                name="verify_code",
                description="Executa Traceability Gate e Contract-to-AST Gate no repositório.",
                input_schema={
                    "type": "object",
                    "required": ["repo_dir"],
                    "properties": {
                        "repo_dir": {"type": "string"},
                        "req_ids": {"type": "array", "items": {"type": "string"}},
                    },
                },
                handler=self._tool_verify_code,
            ),
            MCPToolDefinition(
                name="check_drift",
                description="Executa AST Drift Sensor (CONTRACT_DRIFT e UNOWNED_CODE).",
                input_schema={
                    "type": "object",
                    "required": ["repo_dir"],
                    "properties": {
                        "repo_dir": {"type": "string"},
                        "change_path": {"type": "string"},
                        "diff_only": {"type": "boolean"},
                        "staged": {"type": "boolean"},
                        "base_ref": {"type": "string"},
                    },
                },
                handler=self._tool_check_drift,
            ),
            MCPToolDefinition(
                name="propose_spec_amendment",
                description="Propõe emenda governada de spec via Change Proposal (com extração AST quando repo_dir é informado).",
                input_schema={
                    "type": "object",
                    "required": ["capability_id", "summary"],
                    "properties": {
                        "capability_id": {"type": "string"},
                        "summary": {"type": "string"},
                        "req_ids": {"type": "array", "items": {"type": "string"}},
                        "repo_dir": {"type": "string"},
                        "change_path": {"type": "string"},
                        "diff_only": {"type": "boolean"},
                        "create_branch": {"type": "boolean"},
                    },
                },
                handler=self._tool_propose_spec_amendment,
            ),
            MCPToolDefinition(
                name="advance_gate",
                description="Registra conclusão de onda (`WAVE_MERGED` -> `FROZEN`) e consolida na final.",
                input_schema={
                    "type": "object",
                    "required": ["change_path", "wave_number"],
                    "properties": {
                        "change_path": {"type": "string"},
                        "wave_number": {"type": "integer"},
                    },
                },
                handler=self._tool_advance_gate,
            ),
            MCPToolDefinition(
                name="run_sensors",
                description="Executa sensores determinísticos AST e CI/CD com feedback estruturado.",
                input_schema={
                    "type": "object",
                    "required": ["repo_dir"],
                    "properties": {
                        "repo_dir": {"type": "string"},
                        "files": {"type": "array", "items": {"type": "string"}},
                    },
                },
                handler=self._tool_run_sensors,
            ),
            MCPToolDefinition(
                name="validate_diff",
                description="Avalia diff contra requisitos via PydanticValidatorRunner (VERIFIER).",
                input_schema={
                    "type": "object",
                    "required": ["repo_dir"],
                    "properties": {
                        "repo_dir": {"type": "string"},
                        "req_ids": {"type": "array", "items": {"type": "string"}},
                        "diff": {"type": "string"},
                    },
                },
                handler=self._tool_validate_diff,
            ),
            MCPToolDefinition(
                name="workspace_sync",
                description="Sincroniza instruções, skills multi-linguagem, agentes, configs MCP e repos Git seguros no workspace.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "workspace_root": {"type": "string"},
                        "sync_git": {"type": "boolean"},
                        "with_superpowers": {"type": "boolean"},
                        "all_languages": {"type": "boolean"},
                        "include_mcp_config": {"type": "boolean"},
                        "force": {"type": "boolean"},
                    },
                },
                handler=self._tool_workspace_sync,
            ),
            MCPToolDefinition(
                name="baseline_status",
                description="Executa diagnóstico 0-token de baseline (modularização e harness da linguagem) no workspace.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "workspace_root": {"type": "string"},
                        "repo_path": {"type": "string"},
                        "include_restricted": {"type": "boolean"},
                    },
                },
                handler=self._tool_baseline_status,
            ),
            MCPToolDefinition(
                name="baseline_plan",
                description="Planeja ondas de baseline (`CHG-XXX`) para repositórios proprietários sem marcador completo.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "workspace_root": {"type": "string"},
                        "repo_filter": {"type": "string"},
                        "batch_size": {"type": "integer"},
                        "include_restricted": {"type": "boolean"},
                        "write_file": {"type": "boolean"},
                    },
                },
                handler=self._tool_baseline_plan,
            ),
            MCPToolDefinition(
                name="learn_synthesize",
                description="Sintetiza aprendizados duráveis (`LRN-*`) via agente `LEARNER` em simetria com a CLI.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer"},
                        "sensor_events_file": {"type": "string"},
                        "from_es": {"type": "boolean"},
                        "apply_hotspots": {"type": "boolean"},
                        "write_learnings": {"type": "boolean"},
                    },
                },
                handler=self._tool_learn_synthesize,
            ),
            MCPToolDefinition(
                name="learn_check",
                description="Verifica recorrência de um bug frente aos aprendizados duráveis em learnings/.",
                input_schema={
                    "type": "object",
                    "required": ["bug"],
                    "properties": {"bug": {"type": "string"}},
                },
                handler=self._tool_learn_check,
            ),
            MCPToolDefinition(
                name="learn_record",
                description="Registra ou reforça um aprendizado durável a partir de um BUG-*.md arquivado.",
                input_schema={
                    "type": "object",
                    "required": ["bug"],
                    "properties": {"bug": {"type": "string"}},
                },
                handler=self._tool_learn_record,
            ),
            MCPToolDefinition(
                name="learn_approve",
                description="Aprova um LRN-XXX, cria CHG-XXX com source_learning e vincula ambos.",
                input_schema={
                    "type": "object",
                    "required": ["learning_id"],
                    "properties": {"learning_id": {"type": "string"}},
                },
                handler=self._tool_learn_approve,
            ),
            MCPToolDefinition(
                name="learn_discard",
                description="Descarta um LRN-XXX gravando status discarded e discard_reason.",
                input_schema={
                    "type": "object",
                    "required": ["learning_id", "reason"],
                    "properties": {
                        "learning_id": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                },
                handler=self._tool_learn_discard,
            ),
        ]
        return {tool.name: tool for tool in definitions}

    def _tool_cap_tree(self, _args: dict[str, Any]) -> dict[str, Any]:
        """Retorna o catálogo e DAGs sem gravar arquivo em disco."""
        return build_catalog(self.spec_hub_dir, write_file=False)

    def _tool_cap_get(self, args: dict[str, Any]) -> dict[str, Any]:
        """Retorna capability e seus requisitos associados."""
        capability_id = normalize_capability_id(str(args["capability_id"]))
        caps = [cap for cap, _ in load_all_capability_nodes(self.spec_hub_dir)]
        target = next((cap for cap in caps if cap.capability_id == capability_id), None)
        if target is None:
            raise KeyError(f"Capability '{capability_id}' não encontrada.")
        reqs = [
            req.model_dump()
            for req, _ in load_all_requirements(self.spec_hub_dir)
            if req.capability == capability_id
        ]
        return {"capability": target.model_dump(), "requirements": reqs}

    def _tool_propose_change(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa descoberta prévia e cria um Change Proposal."""
        capability_id = normalize_capability_id(str(args["capability_id"]))
        intent = str(args["intent"])
        change_type = str(args.get("change_type") or "feature").lower()
        engine = SpecDiscoveryEngine(
            specs_dir=self.spec_hub_dir / "specs",
            capabilities_dir=self.spec_hub_dir / "capabilities",
        )
        matches = engine.discover_related_specs(
            query_title_or_prompt=intent,
            target_capability=capability_id,
            threshold=0.45,
        )
        req_matches = [m.spec_id for m in matches if m.spec_id.startswith("REQ-")]
        delta_action = "MODIFY_REQ" if req_matches else "ADD_REQ"
        change_path = create_change_proposal(
            title=intent,
            primary_capability=capability_id,
            spec_hub_dir=self.spec_hub_dir,
            change_type=change_type,
            intent=intent,
            delta_action=delta_action,
            target_req_ids=req_matches,
        )
        return {
            "change_path": str(change_path),
            "delta_action": delta_action,
            "target_req_ids": req_matches,
        }

    def _resolve_spec_hub_path(self, raw_path: str) -> Path:
        """Resolve caminho relativo ou ID curto contra ``self.spec_hub_dir``.

        Args:
            raw_path: Caminho absoluto, caminho relativo ao spec-hub ou ID curto
                (ex.: ``CHG-018``).

        Returns:
            Caminho resolvido para o arquivo de proposta no spec-hub.
        """
        candidate = Path(raw_path.strip())
        if candidate.is_absolute():
            return candidate
        hub_resolved = self.spec_hub_dir.resolve()
        hub_candidate = (self.spec_hub_dir / candidate).resolve()
        if hub_candidate.is_relative_to(hub_resolved) and hub_candidate.is_file():
            return hub_candidate
        resolved_link = resolve_obsidian_link_target(raw_path, self.spec_hub_dir)
        if resolved_link is not None:
            return resolved_link
        if not hub_candidate.is_relative_to(hub_resolved):
            raise ValueError(f"Caminho fora do spec-hub: {raw_path}")
        return hub_candidate

    def _tool_get_role_brief(self, args: dict[str, Any]) -> dict[str, Any]:
        """Constrói o brief isolado para um papel multi-agente."""
        role = AgentRole(str(args["role"]).lower())
        change = load_change_proposal(
            self._resolve_spec_hub_path(str(args["change_path"]))
        )
        target_files = [Path(str(p)) for p in args.get("target_files", [])]
        diff = str(args.get("diff") or "")
        language = str(args.get("language") or "python")
        provider_raw = args.get("provider")
        provider = str(provider_raw) if provider_raw is not None else None
        enforce_raw = args.get("enforce_token_budget")
        enforce_budget = bool(enforce_raw) if enforce_raw is not None else None
        repo_dir_raw = args.get("repo_dir")
        repo_dir = Path(str(repo_dir_raw)) if repo_dir_raw else None
        brief = RoleBriefBuilder(language=language).build(
            role=role,
            change=change,
            target_files=target_files,
            diff=diff,
            enforce_token_budget=enforce_budget,
            active_provider=provider,
            repo_dir=repo_dir,
        )
        result: dict[str, Any] = {
            "role": role.value,
            "permission": ROLE_PERMISSIONS[role].value,
            "brief": brief,
        }
        manifest_path = self.spec_hub_dir / "manifest.yaml"
        if manifest_path.is_file():
            manifest = load_manifest(manifest_path)
            restricted_repos = find_restricted_repos_in_manifest(manifest)
            if restricted_repos:
                result["restricted_repositories"] = [
                    {
                        "name": repo_meta.name,
                        "repo": repo_meta.repo,
                        "ownership": repo_meta.ownership,
                        "modification_policy": repo_meta.modification_policy,
                    }
                    for repo_meta in restricted_repos
                ]
                repo_labels = ", ".join(
                    repo_meta.repo or repo_meta.name for repo_meta in restricted_repos
                )
                result["upstream_fork_warning"] = (
                    "Upstream/vendor preservation policy active: avoid modifying "
                    f"restricted repositories ({repo_labels}) unless explicitly requested "
                    "or impossible to resolve in the proprietary layer."
                )
        return result

    def _tool_get_language_rules(self, args: dict[str, Any]) -> dict[str, Any]:
        """Carrega regras core e specs roteadas do Language Pack."""
        language = str(args.get("language") or "python")
        diff = str(args.get("diff") or "")
        pack = load_language_pack(language)
        return {
            "language": pack.language,
            "core_rules": list(pack.load_core_rules().keys()),
            "routed_specs": list(pack.load_routed_specs(diff=diff).keys()),
            "ast_sensors": list(pack.ast_sensors),
        }

    def _tool_verify_code(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa Traceability Gate e Contract-to-AST Gate."""
        repo_dir = Path(str(args["repo_dir"]))
        req_ids = [str(r) for r in args.get("req_ids", [])]
        trace = check_traceability(req_ids, repo_dir)
        capabilities = [cap for cap, _ in load_all_capability_nodes(self.spec_hub_dir)]
        strict_match = has_matching_repo_owner(capabilities, repo_dir)
        contracts = [
            contract
            for cap in capabilities
            for contract in cap.contracts
            if contract_relevant_for_repo(contract, repo_dir, strict_match)
        ]
        ast_res = verify_contracts_against_ast(contracts, repo_dir)
        return {
            "traceability": trace.model_dump(),
            "contracts": {
                "valid": ast_res.valid,
                "errors": ast_res.errors,
                "verified_symbols": ast_res.schemas,
            },
        }

    def _tool_check_drift(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa AST Drift Sensor sobre o repositório informado."""
        repo_dir = Path(str(args["repo_dir"]))
        change_path_raw = args.get("change_path")
        active_change = (
            load_change_proposal(self._resolve_spec_hub_path(str(change_path_raw)))
            if change_path_raw
            else None
        )
        diff_only = bool(args.get("diff_only", False))
        staged = bool(args.get("staged", False))
        base_ref_raw = args.get("base_ref")
        base_ref = str(base_ref_raw) if base_ref_raw else None
        changed_files: list[str] | None = None
        if diff_only or staged:
            changed_files = get_git_changed_python_files(
                repo_dir, base_ref=base_ref, staged_only=staged
            )
        capabilities = [cap for cap, _ in load_all_capability_nodes(self.spec_hub_dir)]
        if changed_files is None:
            return check_spec_code_drift(
                repo_dir, capabilities, active_change=active_change
            ).model_dump()
        return check_spec_code_drift_for_files(
            repo_dir,
            capabilities,
            changed_files=changed_files,
            active_change=active_change,
        ).model_dump()

    def _tool_propose_spec_amendment(self, args: dict[str, Any]) -> dict[str, Any]:
        """Registra uma emenda governada de spec como Change Proposal."""
        capability_id = normalize_capability_id(str(args["capability_id"]))
        summary = str(args["summary"])
        req_ids = [str(r) for r in args.get("req_ids", [])]
        repo_dir_raw = args.get("repo_dir")
        if repo_dir_raw:
            repo_dir = Path(str(repo_dir_raw))
            change_path_raw = args.get("change_path")
            existing_change = (
                self._resolve_spec_hub_path(str(change_path_raw))
                if change_path_raw
                else None
            )
            changed_files = (
                get_git_changed_python_files(repo_dir)
                if bool(args.get("diff_only", False))
                else None
            )
            result = sync_code_to_spec(
                repo_dir=repo_dir,
                spec_hub_dir=self.spec_hub_dir,
                capability_id=capability_id,
                summary=summary,
                change_path=existing_change,
                changed_files=changed_files,
                req_ids=req_ids,
                create_branch=bool(args.get("create_branch", False)),
            )
            return {
                **result,
                "target_req_ids": req_ids,
            }
        change_path = create_change_proposal(
            title=summary,
            primary_capability=capability_id,
            spec_hub_dir=self.spec_hub_dir,
            intent=summary,
            delta_action="AMEND_SPEC",
            target_req_ids=req_ids,
        )
        return {
            "change_path": str(change_path),
            "delta_action": "AMEND_SPEC",
            "target_req_ids": req_ids,
        }

    def _tool_advance_gate(self, args: dict[str, Any]) -> dict[str, Any]:
        """Avança o estado de uma onda no Change Proposal."""
        change_path = self._resolve_spec_hub_path(str(args["change_path"]))
        wave_number = int(args["wave_number"])
        outcome = record_wave_completion(change_path, wave_number, self.spec_hub_dir)
        return {
            "change_id": outcome.change_id,
            "wave": outcome.wave,
            "wave_status": outcome.wave_status,
            "lifecycle_event": outcome.lifecycle_event,
            "is_final_wave": outcome.is_final_wave,
            "consolidated": outcome.consolidated,
            "should_close_origin_issue": outcome.should_close_origin_issue,
            "unblocked_waves": outcome.unblocked_waves,
        }

    def _tool_run_sensors(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa sensores determinísticos AST e CI/CD no repositório informado."""
        repo_dir = Path(str(args["repo_dir"]))
        raw_files = [str(item) for item in args.get("files", [])]
        py_targets = collect_sensor_python_targets(repo_dir, raw_files)
        ast_violations = [
            {
                "file": str(target),
                "line": violation.line,
                "code": violation.rule,
                "message": violation.message,
            }
            for target in py_targets
            for violation in check_ast_file(target)
        ]

        cicd_violations: list[dict[str, Any]] = []
        workflows_dir = repo_dir / ".github" / "workflows"
        checked_workflows: list[str] = []
        if workflows_dir.is_dir():
            for wf_path in sorted(workflows_dir.glob("*.yml")):
                validator = CICDValidator(repo_dir)
                validator.validate_file(wf_path)
                checked_workflows.append(str(wf_path))
                for violation in validator.violations:
                    cicd_violations.append(
                        {
                            "file": str(violation.file_path),
                            "line": violation.line_number,
                            "code": violation.code,
                            "message": violation.message,
                        }
                    )

        modularity_report = analyze_diff_modularity(
            repo_dir=repo_dir,
            target_files=py_targets,
            language="python",
        )
        return {
            "passed": not ast_violations and not cicd_violations,
            "ast_violations": ast_violations,
            "cicd_violations": cicd_violations,
            "checked_files": [str(path) for path in py_targets] + checked_workflows,
            "modularity_report": modularity_report.model_dump(),
            "modularity_review_recommended": modularity_report.should_review,
        }

    def _tool_validate_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        """Avalia o diff atual via `PydanticValidatorRunner` (`AgentRole.VERIFIER`)."""
        repo_dir = Path(str(args["repo_dir"]))
        req_ids = [str(item) for item in args.get("req_ids", [])]
        diff_text = str(args.get("diff") or "") or judge.get_git_diff(repo_dir)
        runner = self.validator_runner or PydanticValidatorRunner()

        all_reqs = load_all_requirements(self.spec_hub_dir)
        selected = (
            [(req, path) for req, path in all_reqs if req.req_id in req_ids]
            if req_ids
            else all_reqs
        )
        if not selected:
            synthetic = RequirementSpec(
                req_id="DIFF-CHECK",
                capability="workspace",
                phase=1,
                status="active",
            )
            verdict = runner.evaluate_requirement(synthetic, diff_text, "")
            return {
                "approved": bool(verdict.approved),
                "score": int(verdict.score),
                "evaluations": [verdict.model_dump()],
            }

        evaluations: list[dict[str, Any]] = []
        for req, req_path in selected:
            req_md = req_path.read_text(encoding="utf-8") if req_path.is_file() else ""
            verdict = runner.evaluate_requirement(req, diff_text, req_md)
            evaluations.append(verdict.model_dump())

        approved = all(bool(item.get("approved")) for item in evaluations)
        avg_score = round(
            sum(int(item.get("score", 0)) for item in evaluations) / len(evaluations)
        )
        return {
            "approved": approved,
            "score": avg_score,
            "evaluations": evaluations,
        }

    def _tool_workspace_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa sincronização canônica de contexto e pré-voo no workspace."""
        target_root = Path(str(args.get("workspace_root") or self.workspace_root))
        result = sync_workspace_context(
            workspace_root=target_root,
            spec_hub_dir=self.spec_hub_dir,
            sync_git=bool(args.get("sync_git", False)),
            with_superpowers=bool(args.get("with_superpowers", False)),
            all_languages=bool(args.get("all_languages", False)),
            include_mcp_config=bool(args.get("include_mcp_config", True)),
            force=bool(args.get("force", False)),
        )
        return {
            "workspace_root": str(result.workspace_root),
            "spec_hub_dir": str(result.spec_hub_dir) if result.spec_hub_dir else "",
            "languages": result.languages,
            "fingerprint": result.fingerprint,
            "instructions_updated": result.instructions_updated,
            "installed_skills_count": len(result.installed_skills),
            "updated_guidelines": result.updated_guidelines,
            "mcp_configs": result.mcp_configs,
            "pending_baseline_repos": result.pending_baseline_repos,
            "git_results": [
                {
                    "repo_name": item.repo_name,
                    "repo_path": str(item.repo_path),
                    "action": item.action,
                    "updated": item.updated,
                    "message": item.message,
                }
                for item in result.git_results
            ],
        }

    def _tool_baseline_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa diagnóstico 0-token de baseline no repositório ou workspace."""
        include_restricted = bool(args.get("include_restricted", False))
        repo_raw = args.get("repo_path")
        if repo_raw:
            reports = [
                baseline.scan_repo_baseline(
                    Path(str(repo_raw)), include_restricted=include_restricted
                )
            ]
        else:
            target_ws = Path(str(args.get("workspace_root") or self.workspace_root))
            reports = baseline.scan_workspace_baselines(
                target_ws,
                spec_hub_dir=self.spec_hub_dir,
                include_restricted=include_restricted,
            )
        return {"repositories": [rep.to_dict() for rep in reports]}

    def _tool_baseline_plan(self, args: dict[str, Any]) -> dict[str, Any]:
        """Gera ou simula um Change Proposal de baseline em ondas pequenas."""
        target_ws = Path(str(args.get("workspace_root") or self.workspace_root))
        repo_filter = str(args["repo_filter"]) if args.get("repo_filter") else None
        plan = baseline.create_baseline_change_proposal(
            spec_hub_dir=self.spec_hub_dir,
            workspace_root=target_ws,
            repo_filter=repo_filter,
            batch_size=int(args.get("batch_size", 3)),
            include_restricted=bool(args.get("include_restricted", False)),
            write_file=bool(args.get("write_file", False)),
        )
        return plan.to_dict()

    def _tool_learn_synthesize(self, args: dict[str, Any]) -> dict[str, Any]:
        """Executa síntese periódica de aprendizados duráveis via `synthesize_learnings`."""
        sensor_file_raw = args.get("sensor_events_file")
        sensor_file = Path(str(sensor_file_raw)) if sensor_file_raw else None
        return synthesize_learnings(
            spec_hub_dir=self.spec_hub_dir,
            days=int(args.get("days", 7)),
            sensor_events_file=sensor_file,
            from_es=bool(args.get("from_es", False)),
            apply_hotspots=bool(args.get("apply_hotspots", False)),
            write_learnings=bool(args.get("write_learnings", False)),
        )

    def _tool_learn_check(self, args: dict[str, Any]) -> dict[str, Any]:
        """Verifica recorrência de bug contra aprendizados registrados."""
        return check_bug_learnings(str(args["bug"]), self.spec_hub_dir)

    def _tool_learn_record(self, args: dict[str, Any]) -> dict[str, Any]:
        """Registra ou reforça aprendizado a partir de um bug arquivado."""
        return record_bug_learning(str(args["bug"]), self.spec_hub_dir)

    def _tool_learn_approve(self, args: dict[str, Any]) -> dict[str, Any]:
        """Aprova um aprendizado e cria Change Proposal vinculado."""
        return approve_learning_record(str(args["learning_id"]), self.spec_hub_dir)

    def _tool_learn_discard(self, args: dict[str, Any]) -> dict[str, Any]:
        """Descarta um aprendizado com motivo explícito."""
        return discard_learning_record(
            str(args["learning_id"]), str(args["reason"]), self.spec_hub_dir
        )

    def list_tools(self) -> list[dict[str, Any]]:
        """Retorna metadados das tools registradas no formato MCP."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.input_schema,
            }
            for tool in self.tools.values()
        ]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoca diretamente uma tool registrada pelo nome."""
        if name not in self.tools:
            raise KeyError(f"Tool MCP desconhecida: {name}")
        tool = self.tools[name]
        payload = arguments or {}
        required = tool.input_schema.get("required") or []
        missing = [field for field in required if field not in payload]
        if missing:
            accepted = sorted((tool.input_schema.get("properties") or {}).keys())
            raise ValueError(
                f"Argumentos obrigatórios ausentes para '{name}': "
                f"{', '.join(missing)}. Propriedades aceitas: {', '.join(accepted)}"
            )
        return tool.handler(payload)

    def handle_jsonrpc_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Processa uma mensagem JSON-RPC 2.0 do protocolo MCP."""
        request_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") or {}

        if method == "initialize":
            return make_jsonrpc_response(
                request_id,
                {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "harness-mcp", "version": "1.0.0"},
                    "capabilities": {"tools": {}},
                },
            )
        if method == "ping":
            return make_jsonrpc_response(request_id, {})
        if method == "tools/list":
            return make_jsonrpc_response(request_id, {"tools": self.list_tools()})
        if method == "tools/call":
            return self._dispatch_tool_call(request_id, params)
        return make_jsonrpc_error(request_id, -32601, f"Method not found: {method}")

    def _dispatch_tool_call(
        self,
        request_id: Any,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Executa `tools/call` formatando resposta MCP."""
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        try:
            payload = self.call_tool(tool_name, arguments)
            return make_jsonrpc_response(
                request_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, ensure_ascii=False),
                        }
                    ],
                    "isError": False,
                },
            )
        except (
            KeyError,
            ValueError,
            FileNotFoundError,
            LLMTiersExhaustedError,
            LearnerTelemetryUnavailableError,
        ) as exc:
            return make_jsonrpc_response(
                request_id,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        """Executa loop síncrono JSON-RPC 2.0 sobre stdio (1 JSON por linha)."""
        input_stream = stdin or sys.stdin
        output_stream = stdout or sys.stdout
        for raw_line in input_stream:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                request = json.loads(stripped)
            except json.JSONDecodeError as exc:
                response = make_jsonrpc_error(None, -32700, f"Parse error: {exc}")
            else:
                response = self.handle_jsonrpc_request(request)
            output_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            output_stream.flush()


def create_mcp_server(spec_hub_dir: Path, workspace_root: Path) -> Any:
    """Fábrica canônica do servidor local `harness-mcp`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        workspace_root: Raiz do workspace contendo os repositórios irmãos.

    Returns:
        Instância configurada de `HarnessMCPServer`.
    """
    return HarnessMCPServer(spec_hub_dir=spec_hub_dir, workspace_root=workspace_root)
