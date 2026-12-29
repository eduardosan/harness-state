"""Extração agnóstica de grafos de símbolos (Tree-sitter, 0-JVM) e métricas de coesão/acoplamento.

Implementa a Camada 2 descrita em ``docs/architecture/modularity-coupling-theory.md``:
- IR JSON canônica ``SymbolDependencyGraph``;
- Protocolo ``GraphExtractor`` (desacoplado de runtime/parser);
- ``TreeSitterGraphExtractor`` padrão (Python, Go, TypeScript/TSX, 0-JVM);
- ``LCOM4``, Modularidade de Newman–Girvan (``Q``), algoritmo de Leiden (3 fases),
  Componentes Fortemente Conexos de Tarjan (ciclos) e métricas de Martin (``Ca``, ``Ce``, ``I``).
"""

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from harness_state.sensors.modularity_ast import (
    QUERIES_CATALOG_ROOT,
    collect_referenced_identifiers,
    decode_node_text,
    extract_first_line_signature,
    extract_go_method_symbol_name,
    extract_import_targets_from_node,
    extract_symbol_name_from_node,
    extract_ts_arrow_name,
    load_optional_module,
    load_query_file_source,
    load_tree_sitter_language,
    match_module_by_suffix,
    parse_go_import_block,
    parse_python_import_line,
    parse_ts_import_line,
    resolve_internal_import_target,
    resolve_python_internal_import,
)
from harness_state.sensors.modularity_metrics import (
    TarjanSCCFinder,
    build_undirected_weights,
    choose_best_community_for_node,
    compute_graph_density,
    compute_lcom4,
    compute_martin_metrics,
    compute_modularity_q,
    compute_node_move_gain,
    compute_tarjan_scc,
    detect_leiden_communities,
    run_local_move_phase,
    split_disconnected_community,
)
from harness_state.sensors.modularity_types import (
    DependencyEdge,
    SymbolDependencyGraph,
    SymbolNode,
)

__all__ = [
    "QUERIES_CATALOG_ROOT",
    "DependencyEdge",
    "GraphExtractor",
    "SymbolDependencyGraph",
    "SymbolNode",
    "TarjanSCCFinder",
    "TreeSitterGraphExtractor",
    "build_undirected_weights",
    "choose_best_community_for_node",
    "classify_symbol_kind",
    "collect_referenced_identifiers",
    "collect_repo_source_files",
    "compute_graph_density",
    "compute_lcom4",
    "compute_martin_metrics",
    "compute_modularity_q",
    "compute_node_move_gain",
    "compute_tarjan_scc",
    "count_cognitive_complexity",
    "decode_node_text",
    "detect_leiden_communities",
    "extract_edges_from_symbol_refs",
    "extract_first_line_signature",
    "extract_go_method_symbol_name",
    "extract_import_targets_from_node",
    "extract_symbol_name_from_node",
    "extract_ts_arrow_name",
    "is_top_level_symbol_node",
    "load_optional_module",
    "load_query_file_source",
    "load_tree_sitter_language",
    "match_module_by_suffix",
    "module_id_from_path",
    "normalize_modularity_language",
    "parse_go_import_block",
    "parse_python_import_line",
    "parse_ts_import_line",
    "resolve_internal_import_target",
    "resolve_python_internal_import",
    "run_local_move_phase",
    "split_disconnected_community",
    "unwrap_export_node",
]

LANGUAGE_ALIASES: dict[str, str] = {
    "py": "python",
    "python": "python",
    "go": "go",
    "golang": "go",
    "ts": "typescript",
    "tsx": "typescript",
    "typescript": "typescript",
    "js": "typescript",
    "javascript": "typescript",
}

LANGUAGE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "python": (".py",),
    "go": (".go",),
    "typescript": (".ts", ".tsx"),
}

EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".go": "go",
    ".ts": "typescript",
    ".tsx": "typescript",
}

IGNORED_SCAN_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)

BRANCH_NODE_TYPES: frozenset[str] = frozenset(
    {
        "if_statement",
        "elif_clause",
        "for_statement",
        "while_statement",
        "except_clause",
        "conditional_expression",
        "catch_clause",
        "case_clause",
        "expression_case",
        "default_case",
        "switch_case",
        "ternary_expression",
    }
)

NESTING_NODE_TYPES: frozenset[str] = frozenset(
    {
        "if_statement",
        "for_statement",
        "while_statement",
        "try_statement",
        "with_statement",
        "switch_statement",
        "expression_switch_statement",
        "match_statement",
    }
)

@runtime_checkable
class GraphExtractor(Protocol):
    """Contrato estrutural para extratores agnósticos de grafo (Tree-sitter, SCIP, etc.)."""

    def extract_file_graph(
        self,
        file_path: Path,
        language: str | None = None,
    ) -> SymbolDependencyGraph:
        """Extrai o grafo intra-arquivo de símbolos e imports de ``file_path``."""
        ...

    def extract_package_graph(
        self,
        repo_dir: Path,
        language: str | None = None,
    ) -> dict[str, list[str]]:
        """Extrai o grafo direcionado de dependências entre módulos de ``repo_dir``."""
        ...

def normalize_modularity_language(language: str | None, file_path: Path | None = None) -> str:
    """Normaliza nome ou extensão de linguagem para ``python``, ``go`` ou ``typescript``."""
    if language:
        key = language.strip().lower()
        if key in LANGUAGE_ALIASES:
            return LANGUAGE_ALIASES[key]
    if file_path is not None:
        return EXTENSION_TO_LANGUAGE.get(file_path.suffix.lower(), "python")
    return "python"

def count_cognitive_complexity(root_node: Any) -> int:
    """Calcula complexidade cognitiva iterativa (Campbell) de um nó CST."""
    total = 0
    stack: list[tuple[Any, int]] = [(root_node, 0)]
    while stack:
        current, depth = stack.pop()
        node_type: str = getattr(current, "type", "")
        next_depth = depth
        if node_type in BRANCH_NODE_TYPES:
            total += 1 + depth
        if node_type in NESTING_NODE_TYPES:
            next_depth = depth + 1
        children = getattr(current, "children", ())
        for child in reversed(children):
            stack.append((child, next_depth))
    return total

def unwrap_export_node(node: Any) -> Any:
    """Remove nó wrapper ``export_statement`` ou ``decorated_definition`` quando presente."""
    if node.type == "export_statement":
        decl = node.child_by_field_name("declaration")
        return decl if decl is not None else node
    if node.type == "decorated_definition":
        defn = node.child_by_field_name("definition")
        return defn if defn is not None else node
    return node

def classify_symbol_kind(node_type: str) -> str:
    """Mapeia tipo CST para categoria canônica (``function``, ``class``, ``method``)."""
    if node_type in (
        "class_definition",
        "class_declaration",
        "type_declaration",
        "interface_declaration",
    ):
        return "class"
    if node_type == "method_declaration":
        return "method"
    return "function"

def is_top_level_symbol_node(node: Any, language: str) -> bool:
    """Indica se um nó filho da raiz representa símbolo top-level elegível."""
    node_type: str = node.type
    if language == "python":
        return node_type in ("function_definition", "class_definition")
    if language == "go":
        return node_type in (
            "function_declaration",
            "method_declaration",
            "type_declaration",
        )
    return node_type in (
        "function_declaration",
        "class_declaration",
        "interface_declaration",
        "lexical_declaration",
        "variable_declaration",
    )

def extract_edges_from_symbol_refs(
    nodes: list[SymbolNode],
    symbol_refs: dict[str, dict[str, int]],
) -> list[DependencyEdge]:
    """Constrói arestas intra-arquivo ponderadas a partir das referências entre símbolos."""
    known_names = {node.name for node in nodes}
    pair_weights: dict[tuple[str, str], float] = {}
    for node in nodes:
        refs = symbol_refs.get(node.symbol_id, {})
        for ref_name, count in refs.items():
            if ref_name not in known_names or ref_name == node.symbol_id:
                continue
            src, dst = sorted((node.symbol_id, ref_name))
            key = (src, dst)
            pair_weights[key] = pair_weights.get(key, 0.0) + float(count)
    return [
        DependencyEdge(source=src, target=dst, weight=weight, kind="call")
        for (src, dst), weight in sorted(pair_weights.items())
    ]

def collect_repo_source_files(repo_dir: Path, language: str) -> list[Path]:
    """Lista arquivos-fonte elegíveis do repositório para a linguagem alvo."""
    suffixes = LANGUAGE_EXTENSIONS.get(language, (".py",))
    if not repo_dir.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(repo_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in suffixes:
            continue
        if any(part in IGNORED_SCAN_DIRS for part in path.parts):
            continue
        found.append(path)
    return found

def module_id_from_path(repo_dir: Path, file_path: Path) -> str:
    """Converte caminho relativo de arquivo em identificador de módulo estável."""
    rel = file_path.resolve().relative_to(repo_dir.resolve())
    without_suffix = rel.with_suffix("")
    parts = list(without_suffix.parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    return ".".join(parts) if parts else file_path.stem

class TreeSitterGraphExtractor:
    """Extrator padrão 0-JVM baseado em ``tree-sitter`` para Python, Go e TypeScript."""

    def __repr__(self) -> str:
        """Representação informativa do extrator."""
        return "TreeSitterGraphExtractor(languages=('python', 'go', 'typescript'))"

    def _parse_root_node(
        self,
        source_bytes: bytes,
        language: str,
        file_suffix: str,
    ) -> Any | None:
        """Realiza o parsing CST com ``tree-sitter``."""
        ts_mod = load_optional_module("tree_sitter")
        ts_lang = load_tree_sitter_language(language, file_suffix)
        if ts_mod is None or ts_lang is None:
            return None
        parser = ts_mod.Parser(ts_lang)
        tree = parser.parse(source_bytes)
        return tree.root_node

    def _collect_symbol_and_import_nodes(
        self,
        root_node: Any,
        language: str,
    ) -> tuple[list[SymbolNode], dict[str, dict[str, int]], list[str]]:
        """Percorre filhos top-level da CST coletando símbolos, refs e imports."""
        nodes: list[SymbolNode] = []
        symbol_refs: dict[str, dict[str, int]] = {}
        imports: list[str] = []
        import_types = ("import_statement", "import_from_statement", "import_declaration")

        for raw_child in root_node.named_children:
            if raw_child.type in import_types:
                imports.extend(extract_import_targets_from_node(raw_child, language))
                continue
            unwrapped = unwrap_export_node(raw_child)
            if not is_top_level_symbol_node(unwrapped, language):
                continue
            name = (
                extract_go_method_symbol_name(unwrapped)
                if language == "go" and unwrapped.type == "method_declaration"
                else extract_symbol_name_from_node(unwrapped)
            )
            if not name:
                continue
            sym_node = SymbolNode(
                symbol_id=name,
                name=name,
                kind=classify_symbol_kind(unwrapped.type),
                start_line=int(raw_child.start_point[0]) + 1,
                end_line=int(unwrapped.end_point[0]) + 1,
                signature=extract_first_line_signature(unwrapped),
                cognitive_complexity=count_cognitive_complexity(unwrapped),
            )
            nodes.append(sym_node)
            symbol_refs[name] = collect_referenced_identifiers(raw_child, name)
        return nodes, symbol_refs, imports

    def extract_file_graph(
        self,
        file_path: Path,
        language: str | None = None,
    ) -> SymbolDependencyGraph:
        """Extrai o grafo intra-arquivo de símbolos e imports de ``file_path``."""
        norm_lang = normalize_modularity_language(language, file_path)
        if not file_path.is_file():
            return SymbolDependencyGraph(file_path=str(file_path), language=norm_lang)
        source_bytes = file_path.read_bytes()
        root_node = self._parse_root_node(source_bytes, norm_lang, file_path.suffix)
        if root_node is None:
            return SymbolDependencyGraph(file_path=str(file_path), language=norm_lang)
        nodes, symbol_refs, imports = self._collect_symbol_and_import_nodes(
            root_node, norm_lang
        )
        edges = extract_edges_from_symbol_refs(nodes, symbol_refs)
        unique_imports = list(dict.fromkeys(imports))
        return SymbolDependencyGraph(
            file_path=str(file_path),
            language=norm_lang,
            nodes=nodes,
            edges=edges,
            external_imports=unique_imports,
        )

    def extract_package_graph(
        self,
        repo_dir: Path,
        language: str | None = None,
    ) -> dict[str, list[str]]:
        """Constrói o grafo direcionado de imports internos entre módulos de ``repo_dir``."""
        norm_lang = normalize_modularity_language(language)
        source_files = collect_repo_source_files(repo_dir, norm_lang)
        module_paths = {
            module_id_from_path(repo_dir, path): path for path in source_files
        }
        known_modules = set(module_paths)
        adjacency: dict[str, list[str]] = {}
        for mod_id, path in sorted(module_paths.items()):
            file_graph = self.extract_file_graph(path, language=norm_lang)
            targets: list[str] = []
            for imp in file_graph.external_imports:
                resolved = resolve_internal_import_target(
                    imp, mod_id, known_modules, norm_lang
                )
                if resolved is not None and resolved not in targets:
                    targets.append(resolved)
            adjacency[mod_id] = sorted(targets)
        return adjacency

