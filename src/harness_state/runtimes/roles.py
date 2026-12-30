"""Papéis multi-agente isolados e Language Packs plugáveis em 3 camadas (REQ-AR-02)."""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from harness_state.installer import get_catalog_root
from harness_state.models import ChangeProposal, EscapeStage
from harness_state.runtimes.llm_tiers import is_ollama_provider_name
from harness_state.sensors.modularity_sensor import (
    ModularitySensorReport,
    ModularityThresholds,
    analyze_diff_modularity,
)
from harness_state.spec_router import (
    normalize_language_name,
    route_code_for_language,
    route_diff_for_language,
)

CATALOG_ROOT = Path(__file__).resolve().parent.parent / "catalog"
DEFAULT_RCA_FALLBACK = (
    "Apply Sporadicity Triage, Ishikawa Diagram (6 axes), and 5 Whys. "
    "Masking failures with except: pass or || true is strictly prohibited."
)


class AgentRole(StrEnum):
    """Papéis especializados do runtime multi-agente com contexto isolado."""

    NAVIGATOR = "navigator"
    SPEC_ARCHITECT = "spec_architect"
    TEST_ENGINEER = "test_engineer"
    RCA_INVESTIGATOR = "rca_investigator"
    CODER = "coder"
    MODULARITY_REVIEWER = "modularity_reviewer"
    IDIOM_REVIEWER = "idiom_reviewer"
    VERIFIER = "verifier"
    LEARNER = "learner"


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
    AgentRole.MODULARITY_REVIEWER: RolePermission.READ_ONLY,
    AgentRole.IDIOM_REVIEWER: RolePermission.READ_ONLY,
    AgentRole.VERIFIER: RolePermission.READ_ONLY,
    AgentRole.LEARNER: RolePermission.WRITE_SPECS,
}

ROLE_TOKEN_BUDGETS: dict[AgentRole, int] = {
    AgentRole.NAVIGATOR: 1500,
    AgentRole.SPEC_ARCHITECT: 3000,
    AgentRole.TEST_ENGINEER: 2500,
    AgentRole.RCA_INVESTIGATOR: 2500,
    AgentRole.CODER: 3500,
    AgentRole.MODULARITY_REVIEWER: 2000,
    AgentRole.IDIOM_REVIEWER: 2000,
    AgentRole.VERIFIER: 1500,
    AgentRole.LEARNER: 2500,
}

ROLE_OBJECTIVES: dict[AgentRole, str] = {
    AgentRole.NAVIGATOR: "Navigate capabilities, code_owners, and dependencies without editing files.",
    AgentRole.SPEC_ARCHITECT: "Refine Change Proposals, REQ-IDs, Gherkin scenarios, and public contracts.",
    AgentRole.TEST_ENGINEER: "Write TDD Fail-First tests with @pytest.mark.spec and Business Rule docstrings.",
    AgentRole.RCA_INVESTIGATOR: "Investigate root cause (read-only), classify escape_stage, and propose prevention.",
    AgentRole.CODER: "Implement the minimal change required to pass tests and language sensors.",
    AgentRole.MODULARITY_REVIEWER: "Evaluate modular boundaries (read-only) with Parnas/Ousterhout/Connascence and emit a split plan plus educational coaching.",
    AgentRole.IDIOM_REVIEWER: "Review the diff (read-only) against routed specs emitting must|nit findings.",
    AgentRole.VERIFIER: "Execute deterministic sensors, traceability, drift, and per-REQ-ID Judge checks.",
    AgentRole.LEARNER: "Synthesize recurring bugs and sensor failures into durable, deduplicated LRN-* proposals in learnings/.",
}


@dataclass(frozen=True, slots=True)
class ModularityPackConfig:
    """Configuração declarativa de modularidade da Camada 4 em ``pack.yaml``."""

    tree_sitter_grammar: str
    query_file: Path
    prevention_rule_path: Path
    max_modularity_rounds: int = 1
    thresholds: ModularityThresholds = field(default_factory=ModularityThresholds)


class BehavioralGuidance(BaseModel):
    """Coaching educativo emitido pelo ``MODULARITY_REVIEWER`` ao ``CODER``."""

    do: str
    dont: str
    rationale: str

    def __repr__(self) -> str:
        """Representação informativa do guia comportamental."""
        return f"BehavioralGuidance(do={self.do!r})"


class SplitTarget(BaseModel):
    """Módulo destino sugerido em um plano estrutural de divisão."""

    target_module: str
    symbols: list[str] = Field(default_factory=list)
    public_api: list[str] = Field(default_factory=list)
    preserve_facade_reexport: bool = True

    def __repr__(self) -> str:
        """Representação informativa do módulo alvo."""
        return (
            f"SplitTarget(target_module={self.target_module!r}, "
            f"symbols={len(self.symbols)})"
        )


class ModularityFinding(BaseModel):
    """Finding estruturado e educativo do ``MODULARITY_REVIEWER``."""

    severity: str
    principle: str
    why_split: str
    why_keep_together: str
    split_plan: list[SplitTarget] = Field(default_factory=list)
    behavioral_guidance: BehavioralGuidance
    metrics: dict[str, Any] = Field(default_factory=dict)

    def __repr__(self) -> str:
        """Representação informativa do finding de modularidade."""
        return (
            f"ModularityFinding(severity={self.severity!r}, "
            f"principle={self.principle!r})"
        )


class ModularityReviewVerdict(BaseModel):
    """Saída tipada do papel ``AgentRole.MODULARITY_REVIEWER``."""

    decision: str
    findings: list[ModularityFinding] = Field(default_factory=list)

    def __repr__(self) -> str:
        """Representação informativa do veredito de modularidade."""
        return (
            f"ModularityReviewVerdict(decision={self.decision!r}, "
            f"findings={len(self.findings)})"
        )


@dataclass(frozen=True, slots=True)
class ModularityReviewDecision:
    """Decisão condicional de ativação do ``MODULARITY_REVIEWER`` (0 tokens se SKIP)."""

    should_invoke: bool
    report: ModularitySensorReport | None = None
    max_rounds: int = 1
    permission: RolePermission = RolePermission.READ_ONLY


@dataclass(frozen=True, slots=True)
class LanguagePack:
    """Pacote plugável de regras idiomáticas e sensores em 3/4 camadas."""

    language: str
    core_rule_paths: tuple[Path, ...]
    deep_specs_dir: Path
    ast_sensors: tuple[str, ...]
    idiom_reviewer_groups: tuple[str, ...]
    max_idiom_review_rounds: int = 2
    modularity: ModularityPackConfig | None = None

    def load_modularity_prevention_rule(self) -> str:
        """Carrega as regras curtas de fronteira modular da Camada 4."""
        if (
            self.modularity is None
            or not self.modularity.prevention_rule_path.is_file()
        ):
            return ""
        return self.modularity.prevention_rule_path.read_text(encoding="utf-8").strip()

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
                activated.update(route_code_for_language(snippet, self.language).specs)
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
    mod_raw = raw_data.get("modularity")
    mod_config = (
        parse_modularity_pack_config(mod_raw) if isinstance(mod_raw, dict) else None
    )

    return LanguagePack(
        language=str(raw_data.get("language") or normalized),
        core_rule_paths=core_paths,
        deep_specs_dir=deep_dir,
        ast_sensors=sensors,
        idiom_reviewer_groups=groups,
        max_idiom_review_rounds=max_rounds,
        modularity=mod_config,
    )


def parse_modularity_pack_config(mod_raw: dict[str, Any]) -> ModularityPackConfig:
    """Converte a seção ``modularity:`` de ``pack.yaml`` em ``ModularityPackConfig``."""
    raw_thresholds = mod_raw.get("thresholds")
    thresholds = (
        ModularityThresholds.model_validate(raw_thresholds)
        if isinstance(raw_thresholds, dict)
        else ModularityThresholds()
    )
    return ModularityPackConfig(
        tree_sitter_grammar=str(mod_raw.get("tree_sitter_grammar") or ""),
        query_file=CATALOG_ROOT / str(mod_raw.get("query_file") or ""),
        prevention_rule_path=CATALOG_ROOT
        / str(mod_raw.get("prevention_rule_path") or ""),
        max_modularity_rounds=int(mod_raw.get("max_modularity_rounds", 1)),
        thresholds=thresholds,
    )


def evaluate_modularity_review_trigger(
    diff: str = "",
    language: str = "python",
    repo_dir: Path | None = None,
    target_files: list[Path] | None = None,
) -> ModularityReviewDecision:
    """Avalia Camadas 2+3 via ``modularity_sensor`` e decide ``SKIP`` ou ``REVIEW``."""
    pack = load_language_pack(language)
    max_rounds = pack.modularity.max_modularity_rounds if pack.modularity else 1
    thresholds = (
        pack.modularity.thresholds if pack.modularity else ModularityThresholds()
    )
    if repo_dir is None or (not diff.strip() and not target_files):
        return ModularityReviewDecision(
            should_invoke=False,
            max_rounds=max_rounds,
            permission=RolePermission.READ_ONLY,
        )

    report = analyze_diff_modularity(
        repo_dir=repo_dir,
        diff_text=diff,
        target_files=target_files,
        language=pack.language,
        thresholds=thresholds,
    )
    return ModularityReviewDecision(
        should_invoke=report.should_review,
        report=report,
        max_rounds=max_rounds,
        permission=RolePermission.READ_ONLY,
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
        return "- (no explicit target files)"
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
        f"\n- Governed prompts (Langfuse SSOT — fetch latest version from Langfuse as mandatory 1st step): {', '.join(change.prompts)}"
        if change.prompts
        else ""
    )
    return (
        f"- Change: `{change.change_id}` ({change.change_type}, status: {change.status})\n"
        f"- Primary capability: `{change.primary_capability}`\n"
        f"- Requirements: {', '.join(unique_reqs) or '(none)'}"
        f"{prompts_line}"
    )


def build_coder_sections(
    pack: LanguagePack,
    diff: str,
) -> list[str]:
    """Monta seções de prevenção + deep specs roteadas para o `CODER`."""
    sections: list[str] = ["## Core Rules (Language Pack)"]
    for rule_label, content in pack.load_core_rules().items():
        sections.append(f"### {rule_label}\n{content.strip()}")

    routed_specs = pack.load_routed_specs(diff=diff)
    if routed_specs:
        sections.append("## Routed Deep Specs")
        for spec_id, content in routed_specs.items():
            sections.append(f"### {spec_id}\n{content.strip()}")

    prevention_rule = pack.load_modularity_prevention_rule()
    if prevention_rule:
        sections.append("## Modularity Prevention Rules (Layer 4)")
        sections.append(prevention_rule)

    sections.append(f"## AST Sensors\n- {', '.join(pack.ast_sensors)}")
    return sections


def format_modularity_report_summary(report: ModularitySensorReport | None) -> str:
    """Formata resumo compacto do ``ModularitySensorReport`` para o brief."""
    if report is None or not report.files:
        return "- (no files triggered modularity review)"
    lines: list[str] = []
    if report.cycles:
        lines.append(f"- **Detected cycles (Tarjan SCC):** `{report.cycles}`")
    for item in report.files:
        lines.append(
            f"- `{item.file_path}`: gate={item.gate}, LCOM4={item.lcom4}, "
            f"delta_Q={item.leiden_delta_q}, Ca={item.ca}, Ce={item.ce}, "
            f"I={item.instability}, CC={item.cognitive_complexity}, "
            f"reasons={item.trigger_reasons}, "
            f"git={item.git_evolution.history_status} "
            f"(D={item.git_evolution.divergent_change_score}, "
            f"anti_split_pair={item.git_evolution.anti_split_pairs})"
        )
        for cluster in item.clusters:
            sigs = "; ".join(cluster.signatures[:6])
            lines.append(
                f"  - Cluster {cluster.cluster_id}: {cluster.symbols} "
                f"(CC={cluster.cognitive_complexity}) [{sigs}]"
            )
    return "\n".join(lines)


def build_modularity_reviewer_sections(
    pack: LanguagePack,
    report: ModularitySensorReport | None,
) -> list[str]:
    """Monta seções educativas do ``MODULARITY_REVIEWER`` (Camadas 1 + 4)."""
    max_rounds = pack.modularity.max_modularity_rounds if pack.modularity else 1
    prevention = pack.load_modularity_prevention_rule()
    sections = [
        f"Max Rounds: {max_rounds}",
        "## Mandatory Criteria (Layer 1)",
        (
            "1. **Parnas (*Information Hiding*):** split only along distinct volatile design decisions.\n"
            "2. **Ousterhout (*Deep vs. Shallow Modules*):** reject splits that create shallow wrappers (`decision: keep`).\n"
            "3. **Connascence & History:** respect `anti_split_pair` pairs from Layer 3 and keep strong coupling local.\n"
            "4. **Contract Invariant:** if a split moves a symbol registered in `contracts:` / `code_owners`, "
            "require a stable re-export on the original facade or signal `propose_spec_amendment`."
        ),
        "## ModularitySensorReport (Layers 2 + 3)",
        format_modularity_report_summary(report),
        "## Educational Output Contract (`ModularityReviewVerdict`)",
        (
            "Return JSON with `decision` (`keep | split | extract_boundary`) and `findings` containing "
            "`severity` (`must | nit`), `principle`, `why_split`, `why_keep_together`, `split_plan`, "
            "and `behavioral_guidance` (`do`, `dont`, `rationale`) coaching the `CODER`."
        ),
    ]
    if prevention:
        sections.extend(["## Language Boundaries (Layer 4)", prevention])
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
        "## `escape_stage` Taxonomy",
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
        sections.append("## Routed Deep Specs")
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
        repo_dir: Path | None = None,
        modularity_report: ModularitySensorReport | None = None,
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
            repo_dir: Raiz opcional do repositório para cálculo do sensor de modularidade.
            modularity_report: Relatório opcional já calculado das Camadas 2 e 3.

        Returns:
            Brief estruturado em Markdown pronto para execução do papel.
        """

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
            "## Change Context",
            format_change_summary(change),
            "## Target Files",
            format_target_files_summary(target_files),
        ]

        if role == AgentRole.CODER:
            sections.extend(
                build_coder_sections(load_language_pack(self.language), diff)
            )
        elif role == AgentRole.RCA_INVESTIGATOR:
            sections.extend(build_rca_sections(self.rca_guidelines_path))
        elif role == AgentRole.MODULARITY_REVIEWER:
            effective_report = modularity_report
            if effective_report is None and repo_dir is not None:
                effective_report = evaluate_modularity_review_trigger(
                    diff=diff,
                    language=self.language,
                    repo_dir=repo_dir,
                    target_files=target_files,
                ).report
            sections.extend(
                build_modularity_reviewer_sections(
                    load_language_pack(self.language), effective_report
                )
            )
        elif role == AgentRole.IDIOM_REVIEWER:
            sections.extend(
                build_idiom_reviewer_sections(load_language_pack(self.language), diff)
            )
        elif diff.strip():
            sections.extend(["## Diff", diff.strip()])

        return "\n\n".join(sections)
