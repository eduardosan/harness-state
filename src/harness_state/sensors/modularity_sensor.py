"""Fachada pública do sensor determinístico agnóstico de modularidade e acoplamento.

Reúne Camada 2 (``modularity_graph`` — Tree-sitter, LCOM4, Leiden, Martin, Tarjan SCC)
e Camada 3 (``modularity_git`` — Divergent Change e Co-Change Coupling com veto
``anti_split_pair``), expondo a função de gatilho ``τ(f) ∈ {SKIP, REVIEW}`` (0 tokens
quando ``SKIP``).
"""

from pathlib import Path

from pydantic import BaseModel, Field

from harness_state.sensors.modularity_git import (
    CoChangePair,
    GitEvolutionReport,
    analyze_git_evolution,
)
from harness_state.sensors.modularity_graph import (
    DependencyEdge,
    GraphExtractor,
    SymbolDependencyGraph,
    SymbolNode,
    TreeSitterGraphExtractor,
    compute_graph_density,
    compute_lcom4,
    compute_martin_metrics,
    compute_modularity_q,
    compute_tarjan_scc,
    detect_leiden_communities,
    module_id_from_path,
    normalize_modularity_language,
)

__all__ = [
    "ClusterSummary",
    "CoChangePair",
    "DependencyEdge",
    "FileModularityReport",
    "GitEvolutionReport",
    "GraphExtractor",
    "ModularitySensorReport",
    "ModularityThresholds",
    "SymbolDependencyGraph",
    "SymbolNode",
    "TreeSitterGraphExtractor",
    "analyze_diff_modularity",
    "analyze_git_evolution",
    "compute_graph_density",
    "compute_lcom4",
    "compute_martin_metrics",
    "compute_modularity_q",
    "compute_tarjan_scc",
    "detect_leiden_communities",
    "evaluate_file_modularity",
]


class ModularityThresholds(BaseModel):
    """Limiares calibráveis por linguagem para a função de gatilho ``τ(f)``."""

    v_min: int = 4
    theta_q: float = 0.25
    theta_ce: int = 12
    theta_rho: float = 0.35
    theta_cc: int = 30
    theta_h: float = 0.7
    history_window: int = 50
    min_commit_support: int = 2
    leiden_min_cc: int = 15
    declarative_type_ratio: float = 0.75
    max_bulk_cluster_ratio: float = 0.6

    def __repr__(self) -> str:
        """Representação informativa dos limiares."""
        return (
            f"ModularityThresholds(v_min={self.v_min}, theta_q={self.theta_q}, "
            f"theta_ce={self.theta_ce}, theta_cc={self.theta_cc}, theta_h={self.theta_h})"
        )


class ClusterSummary(BaseModel):
    """Resumo compacto de um cluster candidato enviado ao ``MODULARITY_REVIEWER``."""

    cluster_id: int
    symbols: list[str] = Field(default_factory=list)
    signatures: list[str] = Field(default_factory=list)
    cognitive_complexity: int = 0

    def __repr__(self) -> str:
        """Representação informativa do cluster."""
        return (
            f"ClusterSummary(id={self.cluster_id}, "
            f"symbols={len(self.symbols)}, cc={self.cognitive_complexity})"
        )


class FileModularityReport(BaseModel):
    """Relatório estrutural e evolutivo consolidado para um único arquivo."""

    file_path: str
    language: str
    gate: str = "SKIP"
    symbol_count: int = 0
    lcom4: int = 0
    leiden_delta_q: float = 0.0
    density: float = 1.0
    ca: int = 0
    ce: int = 0
    instability: float = 0.0
    cognitive_complexity: int = 0
    cycles: list[list[str]] = Field(default_factory=list)
    trigger_reasons: list[str] = Field(default_factory=list)
    clusters: list[ClusterSummary] = Field(default_factory=list)
    git_evolution: GitEvolutionReport = Field(default_factory=GitEvolutionReport)

    def __repr__(self) -> str:
        """Representação informativa do relatório do arquivo."""
        return (
            f"FileModularityReport(file={self.file_path!r}, gate={self.gate!r}, "
            f"lcom4={self.lcom4}, delta_q={self.leiden_delta_q:.2f}, "
            f"reasons={self.trigger_reasons})"
        )


class ModularitySensorReport(BaseModel):
    """Saída agregada do sensor determinístico de modularidade sobre um diff/repo."""

    language: str
    should_review: bool = False
    files: list[FileModularityReport] = Field(default_factory=list)
    cycles: list[list[str]] = Field(default_factory=list)

    def __repr__(self) -> str:
        """Representação informativa do relatório agregado."""
        return (
            f"ModularitySensorReport(language={self.language!r}, "
            f"should_review={self.should_review}, files={len(self.files)}, "
            f"cycles={len(self.cycles)})"
        )


def build_cluster_summaries(
    communities: list[list[str]],
    graph: SymbolDependencyGraph,
) -> list[ClusterSummary]:
    """Constrói resumos compactos de cluster com assinaturas e complexidade agregada."""
    node_map = {node.symbol_id: node for node in graph.nodes}
    summaries: list[ClusterSummary] = []
    for idx, members in enumerate(communities):
        signatures = [
            node_map[sym].signature
            for sym in members
            if sym in node_map and node_map[sym].signature
        ]
        total_cc = sum(
            node_map[sym].cognitive_complexity for sym in members if sym in node_map
        )
        summaries.append(
            ClusterSummary(
                cluster_id=idx,
                symbols=members,
                signatures=signatures,
                cognitive_complexity=total_cc,
            )
        )
    return summaries


def is_declarative_type_registry(
    graph: SymbolDependencyGraph,
    total_cc: int,
    thresholds: ModularityThresholds,
) -> bool:
    """Identifica módulos puramente declarativos (DTOs/Enums/Interfaces) com baixo CC."""
    if not graph.nodes or total_cc >= thresholds.theta_cc:
        return False
    if thresholds.declarative_type_ratio <= 0.0:
        return False
    declarative_count = sum(
        1
        for node in graph.nodes
        if node.kind == "class" and node.cognitive_complexity <= 2
    )
    return (declarative_count / len(graph.nodes)) >= thresholds.declarative_type_ratio


def evaluate_trigger_reasons(
    symbol_count: int,
    lcom4: int,
    components: list[list[str]],
    communities: list[list[str]],
    delta_q: float,
    ce: int,
    density: float,
    total_cc: int,
    cluster_summaries: list[ClusterSummary],
    has_cycle: bool,
    thresholds: ModularityThresholds,
    is_declarative_registry: bool = False,
) -> list[str]:
    """Implementa a função determinística ``τ(f)`` retornando razões de disparo."""
    if symbol_count < thresholds.v_min and not has_cycle:
        return []
    reasons: list[str] = []
    if has_cycle:
        reasons.append("cycle")
    if not is_declarative_registry:
        non_trivial_components = sum(1 for comp in components if len(comp) >= 2)
        if lcom4 >= 2 and non_trivial_components >= 2:
            reasons.append("lcom4")
        if (
            len(communities) >= 2
            and delta_q >= thresholds.theta_q
            and (lcom4 >= 2 or total_cc >= thresholds.leiden_min_cc)
        ):
            reasons.append("leiden_delta_q")
    if ce > thresholds.theta_ce and density < thresholds.theta_rho:
        reasons.append("efferent_coupling")
    complex_clusters = sum(1 for item in cluster_summaries if item.cognitive_complexity > 10)
    if total_cc > thresholds.theta_cc and complex_clusters >= 2:
        reasons.append("cognitive_complexity")
    return reasons


def evaluate_file_modularity(
    file_path: Path,
    language: str | None = None,
    repo_dir: Path | None = None,
    thresholds: ModularityThresholds | None = None,
    extractor: GraphExtractor | None = None,
    package_adjacency: dict[str, list[str]] | None = None,
    package_cycles: list[list[str]] | None = None,
) -> FileModularityReport:
    """Avalia Camadas 2 e 3 sobre um arquivo e decide ``SKIP`` ou ``REVIEW``."""
    cfg = thresholds or ModularityThresholds()
    norm_lang = normalize_modularity_language(language, file_path)
    active_extractor = extractor or TreeSitterGraphExtractor()
    graph = active_extractor.extract_file_graph(file_path, language=norm_lang)

    lcom4, components = compute_lcom4(graph)
    communities, delta_q = detect_leiden_communities(graph)
    density = compute_graph_density(graph)
    summaries = build_cluster_summaries(communities, graph)
    total_cc = sum(node.cognitive_complexity for node in graph.nodes)

    ca, ce, instability = 0, len(graph.external_imports), 1.0 if graph.external_imports else 0.0
    file_cycles: list[list[str]] = []
    if repo_dir is not None and package_adjacency is not None:
        mod_id = module_id_from_path(repo_dir, file_path)
        ca, ce_internal, _ = compute_martin_metrics(mod_id, package_adjacency)
        ce = len(graph.external_imports) if ce_internal == 0 else ce_internal
        instability = (ce / (ca + ce)) if (ca + ce) > 0 else 0.0
        all_cycles = package_cycles if package_cycles is not None else compute_tarjan_scc(package_adjacency)
        file_cycles = [cyc for cyc in all_cycles if mod_id in cyc]

    reasons = evaluate_trigger_reasons(
        symbol_count=len(graph.nodes),
        lcom4=lcom4,
        components=components,
        communities=communities,
        delta_q=delta_q,
        ce=ce,
        density=density,
        total_cc=total_cc,
        cluster_summaries=summaries,
        has_cycle=bool(file_cycles),
        thresholds=cfg,
        is_declarative_registry=is_declarative_type_registry(graph, total_cc, cfg),
    )

    symbol_ranges = {
        node.symbol_id: (node.start_line, node.end_line) for node in graph.nodes
    }
    git_evo = (
        analyze_git_evolution(
            repo_dir=repo_dir,
            file_path=file_path,
            clusters=communities,
            symbol_line_ranges=symbol_ranges,
            window=cfg.history_window,
            co_change_threshold=cfg.theta_h,
            min_support=cfg.min_commit_support,
            max_bulk_cluster_ratio=cfg.max_bulk_cluster_ratio,
        )
        if repo_dir is not None
        else GitEvolutionReport(history_status="new_file")
    )

    return FileModularityReport(
        file_path=str(file_path),
        language=norm_lang,
        gate="REVIEW" if reasons else "SKIP",
        symbol_count=len(graph.nodes),
        lcom4=lcom4,
        leiden_delta_q=round(delta_q, 4),
        density=round(density, 4),
        ca=ca,
        ce=ce,
        instability=round(instability, 4),
        cognitive_complexity=total_cc,
        cycles=file_cycles,
        trigger_reasons=reasons,
        clusters=summaries,
        git_evolution=git_evo,
    )


def extract_diff_modified_paths(diff_text: str, repo_dir: Path) -> list[Path]:
    """Extrai arquivos existentes modificados ou criados a partir de um unified diff."""
    paths: list[Path] = []
    seen: set[Path] = set()
    for line in diff_text.splitlines():
        raw = ""
        if line.startswith("+++ b/"):
            raw = line[6:].strip()
        elif line.startswith("+++ "):
            raw = line[4:].strip()
        if not raw or raw == "/dev/null":
            continue
        candidate = (repo_dir / raw).resolve()
        if candidate.is_file() and candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)
    return paths


def resolve_modularity_targets(
    repo_dir: Path,
    diff_text: str,
    target_files: list[Path] | None,
) -> list[Path]:
    """Resolve arquivos alvo a partir de lista explícita ou de um diff Git."""
    if target_files:
        resolved: list[Path] = []
        for item in target_files:
            candidate = item if item.is_absolute() else (repo_dir / item)
            if candidate.is_file():
                resolved.append(candidate)
        return resolved
    if diff_text.strip():
        return extract_diff_modified_paths(diff_text, repo_dir)
    return []


def analyze_diff_modularity(
    repo_dir: Path,
    diff_text: str = "",
    target_files: list[Path] | None = None,
    language: str = "python",
    thresholds: ModularityThresholds | None = None,
    extractor: GraphExtractor | None = None,
) -> ModularitySensorReport:
    """Executa o sensor determinístico agnóstico sobre arquivos alterados no diff."""
    norm_lang = normalize_modularity_language(language)
    targets = resolve_modularity_targets(repo_dir, diff_text, target_files)
    if not targets:
        return ModularitySensorReport(language=norm_lang, should_review=False)

    active_extractor = extractor or TreeSitterGraphExtractor()
    pkg_adj = active_extractor.extract_package_graph(repo_dir, language=norm_lang)
    pkg_cycles = compute_tarjan_scc(pkg_adj)

    reports = [
        evaluate_file_modularity(
            file_path=path,
            language=norm_lang,
            repo_dir=repo_dir,
            thresholds=thresholds,
            extractor=active_extractor,
            package_adjacency=pkg_adj,
            package_cycles=pkg_cycles,
        )
        for path in targets
    ]
    should_review = any(item.gate == "REVIEW" for item in reports)
    return ModularitySensorReport(
        language=norm_lang,
        should_review=should_review,
        files=reports,
        cycles=pkg_cycles,
    )
