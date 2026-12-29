"""Papéis multi-agente isolados e Language Packs plugáveis em 3 camadas (REQ-AR-02)."""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from harness_state.models import ChangeProposal, EscapeStage
from harness_state.spec_router import (
    normalize_language_name,
    route_code_for_language,
    route_diff_for_language,
)

CATALOG_ROOT = Path(__file__).resolve().parent.parent / "catalog"
DEFAULT_RCA_FALLBACK = (
    "Aplique Triagem de Esporadicidade, Diagrama de Ishikawa e 5 Porquês. "
    "Proibido mascarar falhas com except: pass ou || true."
)


class AgentRole(StrEnum):
    """Papéis especializados do runtime multi-agente com contexto isolado."""

    NAVIGATOR = "navigator"
    SPEC_ARCHITECT = "spec_architect"
    TEST_ENGINEER = "test_engineer"
    RCA_INVESTIGATOR = "rca_investigator"
    CODER = "coder"
    IDIOM_REVIEWER = "idiom_reviewer"
    VERIFIER = "verifier"


class RolePermission(StrEnum):
    """Escopo mínimo de permissão imposto a cada papel."""

    READ_ONLY = "read_only"
    WRITE_SPECS = "write_specs"
    WRITE_TESTS = "write_tests"
    WRITE_CODE = "write_code"


ROLE_PERMISSIONS: dict[AgentRole, RolePermission] = {
    AgentRole.NAVIGATOR: RolePermission.READ_ONLY,
    AgentRole.SPEC_ARCHITECT: RolePermission.WRITE_SPECS,
    AgentRole.TEST_ENGINEER: RolePermission.WRITE_TESTS,
    AgentRole.RCA_INVESTIGATOR: RolePermission.READ_ONLY,
    AgentRole.CODER: RolePermission.WRITE_CODE,
    AgentRole.IDIOM_REVIEWER: RolePermission.READ_ONLY,
    AgentRole.VERIFIER: RolePermission.READ_ONLY,
}

ROLE_TOKEN_BUDGETS: dict[AgentRole, int] = {
    AgentRole.NAVIGATOR: 1500,
    AgentRole.SPEC_ARCHITECT: 3000,
    AgentRole.TEST_ENGINEER: 2500,
    AgentRole.RCA_INVESTIGATOR: 2500,
    AgentRole.CODER: 3500,
    AgentRole.IDIOM_REVIEWER: 2000,
    AgentRole.VERIFIER: 1500,
}

ROLE_OBJECTIVES: dict[AgentRole, str] = {
    AgentRole.NAVIGATOR: "Navegar capabilities, code_owners e dependências sem editar arquivos.",
    AgentRole.SPEC_ARCHITECT: "Refinar Change Proposals, REQ-IDs, Gherkin e contratos públicos.",
    AgentRole.TEST_ENGINEER: "Escrever testes TDD Fail-First com @pytest.mark.spec e docstring Business Rule:.",
    AgentRole.RCA_INVESTIGATOR: "Investigar causa raiz (read-only), classificar escape_stage e propor prevenção.",
    AgentRole.CODER: "Implementar o mínimo necessário para passar os testes e sensores da linguagem.",
    AgentRole.IDIOM_REVIEWER: "Revisar o diff (read-only) contra specs roteadas emitindo findings must|nit.",
    AgentRole.VERIFIER: "Executar sensores determinísticos, rastreabilidade, drift e Judge por REQ-ID.",
}


@dataclass(frozen=True, slots=True)
class LanguagePack:
    """Pacote plugável de regras idiomáticas e sensores em 3 camadas."""

    language: str
    core_rule_paths: tuple[Path, ...]
    deep_specs_dir: Path
    ast_sensors: tuple[str, ...]
    idiom_reviewer_groups: tuple[str, ...]
    max_idiom_review_rounds: int = 2

    def load_core_rules(self) -> dict[str, str]:
        """Carrega o conteúdo das regras de prevenção (Camada 1)."""
        loaded: dict[str, str] = {}
        for rule_path in self.core_rule_paths:
            if not rule_path.is_file():
                continue
            label = f"{rule_path.parent.name}/{rule_path.name}"
            loaded[label] = rule_path.read_text(encoding="utf-8")
        return loaded

    def load_routed_specs(
        self,
        diff: str = "",
        code_snippets: list[str] | None = None,
    ) -> dict[str, str]:
        """Carrega apenas as deep specs ativadas pelo roteador estático (Camada 2)."""
        activated: set[str] = set()
        if diff.strip():
            activated.update(route_diff_for_language(diff, self.language).specs)
        for snippet in code_snippets or []:
            if snippet.strip():
                activated.update(
                    route_code_for_language(snippet, self.language).specs
                )
        if not activated or not self.deep_specs_dir.is_dir():
            return {}

        routed: dict[str, str] = {}
        for spec_id in sorted(activated):
            prefix = f"SPEC-{spec_id}"
            matches = sorted(self.deep_specs_dir.glob(f"{prefix}*.md"))
            if matches:
                routed[prefix] = matches[0].read_text(encoding="utf-8")
        return routed


@dataclass(frozen=True, slots=True)
class IdiomFinding:
    """Finding estruturado emitido pelo `IDIOM_REVIEWER`."""

    severity: str
    spec_id: str
    file_path: str
    message: str


@dataclass(frozen=True, slots=True)
class IdiomReviewDecision:
    """Decisão condicional de ativação do `IDIOM_REVIEWER`."""

    should_invoke: bool
    triggered_groups: list[str] = field(default_factory=list)
    triggered_specs: list[str] = field(default_factory=list)
    max_rounds: int = 2
    permission: RolePermission = RolePermission.READ_ONLY
    findings: list[IdiomFinding] = field(default_factory=list)


def list_available_language_packs() -> list[str]:
    """Lista em ordem alfabética os Language Packs disponíveis no catálogo."""
    languages_dir = CATALOG_ROOT / "languages"
    if not languages_dir.is_dir():
        return []
    return sorted(
        manifest.parent.name
        for manifest in languages_dir.glob("*/pack.yaml")
        if manifest.is_file()
    )


def load_language_pack(language: str) -> LanguagePack:
    """Carrega o manifesto de Language Pack declarado no catálogo do `harness-state`.

    Args:
        language: Nome ou alias da linguagem (ex: `python`, `go`, `typescript`, `ts`).

    Returns:
        Instância imutável de `LanguagePack`.

    Raises:
        FileNotFoundError: Quando o Language Pack solicitado não existe.
    """
    normalized = normalize_language_name(language)
    manifest_path = CATALOG_ROOT / "languages" / normalized / "pack.yaml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Language Pack não encontrado: {normalized}")

    raw_data: Any = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    core_paths = tuple(
        CATALOG_ROOT / str(rel) for rel in raw_data.get("core_rules", [])
    )
    deep_dir = CATALOG_ROOT / str(raw_data.get("deep_specs_dir", ""))
    sensors = tuple(str(item) for item in raw_data.get("ast_sensors", []))
    groups = tuple(str(item) for item in raw_data.get("idiom_reviewer_groups", []))
    max_rounds = int(raw_data.get("max_idiom_review_rounds", 2))

    return LanguagePack(
        language=str(raw_data.get("language") or normalized),
        core_rule_paths=core_paths,
        deep_specs_dir=deep_dir,
        ast_sensors=sensors,
        idiom_reviewer_groups=groups,
        max_idiom_review_rounds=max_rounds,
    )


def evaluate_idiom_review_trigger(
    diff: str,
    language: str = "python",
) -> IdiomReviewDecision:
    """Avalia se o `IDIOM_REVIEWER` deve ser instanciado para o `diff` informado.

    Args:
        diff: Diff unificado ou trecho de código adicionado.
        language: Linguagem do Language Pack alvo.

    Returns:
        `IdiomReviewDecision` indicando ativação, grupos/specs e teto de voltas.
    """
    pack = load_language_pack(language)
    if not diff.strip():
        return IdiomReviewDecision(
            should_invoke=False,
            max_rounds=pack.max_idiom_review_rounds,
            permission=RolePermission.READ_ONLY,
        )

    routing = route_diff_for_language(diff, pack.language)
    relevant_groups = sorted(
        group for group in routing.groups if group in pack.idiom_reviewer_groups
    )
    return IdiomReviewDecision(
        should_invoke=bool(relevant_groups),
        triggered_groups=relevant_groups,
        triggered_specs=sorted(routing.specs),
        max_rounds=pack.max_idiom_review_rounds,
        permission=RolePermission.READ_ONLY,
    )


def resolve_default_rca_guidelines_path() -> Path | None:
    """Localiza `rca_guidelines.md` empacotado em `catalog/prompts/` (ou fallback legado)."""
    from harness_state.installer import get_catalog_root

    packaged = get_catalog_root() / "prompts" / "rca_guidelines.md"
    if packaged.is_file():
        return packaged
    candidate = (
        Path(__file__).resolve().parents[3] / "specs" / "prompts" / "rca_guidelines.md"
    )
    if candidate.is_file():
        return candidate
    return None


def format_target_files_summary(target_files: list[Path]) -> str:
    """Formata a lista de arquivos alvo em Markdown enxuto."""
    if not target_files:
        return "- (nenhum arquivo alvo explícito)"
    return "\n".join(f"- `{path}`" for path in target_files)


def format_change_summary(change: ChangeProposal) -> str:
    """Formata os metadados essenciais do Change Proposal para o brief."""
    req_ids = [
        req
        for affected in change.affected_capabilities
        for req in affected.requirements
    ]
    unique_reqs = list(dict.fromkeys(req_ids))
    prompts_line = (
        f"\n- Prompts governados (Langfuse SSOT — baixar última versão do Langfuse como 1º passo obrigatório): {', '.join(change.prompts)}"
        if change.prompts
        else ""
    )
    return (
        f"- Change: `{change.change_id}` ({change.change_type}, status: {change.status})\n"
        f"- Capability principal: `{change.primary_capability}`\n"
        f"- Requisitos: {', '.join(unique_reqs) or '(nenhum)'}"
        f"{prompts_line}"
    )


def build_coder_sections(
    pack: LanguagePack,
    diff: str,
) -> list[str]:
    """Monta seções de prevenção + deep specs roteadas para o `CODER`."""
    sections: list[str] = ["## Regras Core (Language Pack)"]
    for rule_label, content in pack.load_core_rules().items():
        sections.append(f"### {rule_label}\n{content.strip()}")

    routed_specs = pack.load_routed_specs(diff=diff)
    if routed_specs:
        sections.append("## Deep Specs Roteadas")
        for spec_id, content in routed_specs.items():
            sections.append(f"### {spec_id}\n{content.strip()}")

    sections.append(f"## Sensores AST\n- {', '.join(pack.ast_sensors)}")
    return sections


def build_rca_sections(rca_path: Path | None) -> list[str]:
    """Monta seção de RCA e taxonomia `escape_stage` exclusiva do `RCA_INVESTIGATOR`."""
    effective_path = rca_path or resolve_default_rca_guidelines_path()
    rca_text = (
        effective_path.read_text(encoding="utf-8").strip()
        if effective_path is not None and effective_path.is_file()
        else DEFAULT_RCA_FALLBACK
    )
    escape_values = ", ".join(stage.value for stage in EscapeStage)
    return [
        "## RCA Guidelines (`rca_guidelines.md`)",
        rca_text,
        "## Taxonomia `escape_stage`",
        escape_values,
    ]


def build_idiom_reviewer_sections(
    pack: LanguagePack,
    diff: str,
) -> list[str]:
    """Monta seção read-only do `IDIOM_REVIEWER` com specs roteadas e formato `must|nit`."""
    decision = evaluate_idiom_review_trigger(diff, language=pack.language)
    routed_specs = pack.load_routed_specs(diff=diff)
    sections = [
        f"Max Rounds: {pack.max_idiom_review_rounds}",
        "Output format: structured findings with severity (`must` | `nit`).",
        f"Triggered groups: {', '.join(decision.triggered_groups) or '(none)'}",
    ]
    if routed_specs:
        sections.append("## Deep Specs Roteadas")
        for spec_id, content in routed_specs.items():
            sections.append(f"### {spec_id}\n{content.strip()}")
    return sections


class RoleBriefBuilder:
    """Construtor de briefs enxutos e isolados para cada papel multi-agente."""

    def __init__(
        self,
        language: str = "python",
        rca_guidelines_path: Path | None = None,
        enforce_token_budget: bool = False,
    ) -> None:
        """Inicializa o builder com o Language Pack alvo e path opcional de RCA."""
        self.language = language
        self.rca_guidelines_path = rca_guidelines_path
        self.enforce_token_budget = enforce_token_budget

    def build(
        self,
        role: AgentRole,
        change: ChangeProposal,
        target_files: list[Path],
        diff: str = "",
        enforce_token_budget: bool | None = None,
        active_provider: str | None = None,
    ) -> str:
        """Constrói o brief isolado para `role`.

        O orçamento de tokens (`ROLE_TOKEN_BUDGETS`) é aplicado exclusivamente
        quando o provedor ativo é o fallback `ollama` (ou quando explicitamente
        solicitado via `enforce_token_budget=True`). Nos demais modelos
        (OpenCode, OpenRouter, Claude, Gemini), não há limite de tokens.

        Args:
            role: Papel multi-agente solicitado.
            change: Change Proposal ativo.
            target_files: Arquivos envolvidos na tarefa.
            diff: Diff unificado relevante para roteamento de Language Pack.
            enforce_token_budget: Sobreposição explícita da aplicação do budget.
            active_provider: Nome do provedor LLM ativo (`opencode`, `openrouter`, `ollama`, etc.).

        Returns:
            Brief estruturado em Markdown pronto para execução do papel.
        """
        from harness_state.runtimes.llm_tiers import is_ollama_provider_name

        permission = ROLE_PERMISSIONS[role]
        apply_budget = (
            enforce_token_budget
            if enforce_token_budget is not None
            else (self.enforce_token_budget or is_ollama_provider_name(active_provider))
        )
        budget_line = (
            f"Token Budget: {ROLE_TOKEN_BUDGETS[role]}"
            if apply_budget
            else "Token Budget: unlimited"
        )
        sections = [
            f"# Role Brief: {role.value}",
            f"Permission: {permission.value}",
            budget_line,
            f"Objective: {ROLE_OBJECTIVES[role]}",
            "## Contexto da Mudança",
            format_change_summary(change),
            "## Arquivos Alvo",
            format_target_files_summary(target_files),
        ]

        if role == AgentRole.CODER:
            sections.extend(build_coder_sections(load_language_pack(self.language), diff))
        elif role == AgentRole.RCA_INVESTIGATOR:
            sections.extend(build_rca_sections(self.rca_guidelines_path))
        elif role == AgentRole.IDIOM_REVIEWER:
            sections.extend(
                build_idiom_reviewer_sections(load_language_pack(self.language), diff)
            )
        elif diff.strip():
            sections.extend(["## Diff", diff.strip()])

        return "\n\n".join(sections)
