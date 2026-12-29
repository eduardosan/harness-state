"""Extração agnóstica de grafos de símbolos (Tree-sitter, 0-JVM) e métricas de coesão/acoplamento.

Implementa a Camada 2 descrita em ``docs/architecture/modularity-coupling-theory.md``:
- IR JSON canônica ``SymbolDependencyGraph``;
- Protocolo ``GraphExtractor`` (desacoplado de runtime/parser);
- ``TreeSitterGraphExtractor`` padrão (Python, Go, TypeScript/TSX, 0-JVM);
- ``LCOM4``, Modularidade de Newman–Girvan (``Q``), algoritmo de Leiden (3 fases),
  Componentes Fortemente Conexos de Tarjan (ciclos) e métricas de Martin (``Ca``, ``Ce``, ``I``).
"""

import importlib
import importlib.util
from collections import defaultdict, deque
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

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

QUERIES_CATALOG_ROOT = Path(__file__).resolve().parent.parent / "catalog" / "languages"


class SymbolNode(BaseModel):
    """Nó de símbolo de nível superior extraído de um arquivo-fonte."""

    symbol_id: str
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str = ""
    cognitive_complexity: int = 0

    def __repr__(self) -> str:
        """Representação informativa do símbolo."""
        return (
            f"SymbolNode(symbol_id={self.symbol_id!r}, kind={self.kind!r}, "
            f"lines={self.start_line}-{self.end_line}, cc={self.cognitive_complexity})"
        )


class DependencyEdge(BaseModel):
    """Aresta ponderada representando acoplamento estrutural entre dois símbolos."""

    source: str
    target: str
    weight: float = 1.0
    kind: str = "call"

    def __repr__(self) -> str:
        """Representação informativa da aresta."""
        return (
            f"DependencyEdge({self.source!r} -> {self.target!r}, "
            f"weight={self.weight}, kind={self.kind!r})"
        )


class SymbolDependencyGraph(BaseModel):
    """Representação intermediária (IR JSON) de acoplamento intra-arquivo."""

    file_path: str
    language: str
    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    external_imports: list[str] = Field(default_factory=list)

    def __repr__(self) -> str:
        """Representação informativa do grafo de símbolos."""
        return (
            f"SymbolDependencyGraph(file_path={self.file_path!r}, "
            f"language={self.language!r}, nodes={len(self.nodes)}, edges={len(self.edges)})"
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


def load_optional_module(module_name: str) -> ModuleType | None:
    """Carrega módulo opcional via ``importlib.util.find_spec`` sem try/except em import."""
    if importlib.util.find_spec(module_name) is None:
        return None
    return importlib.import_module(module_name)


def load_tree_sitter_language(language: str, file_suffix: str) -> Any | None:
    """Instancia ``tree_sitter.Language`` para Python, Go ou TypeScript/TSX."""
    ts_mod = load_optional_module("tree_sitter")
    if ts_mod is None:
        return None
    if language == "python":
        py_mod = load_optional_module("tree_sitter_python")
        return ts_mod.Language(py_mod.language()) if py_mod is not None else None
    if language == "go":
        go_mod = load_optional_module("tree_sitter_go")
        return ts_mod.Language(go_mod.language()) if go_mod is not None else None
    if language == "typescript":
        ts_lang_mod = load_optional_module("tree_sitter_typescript")
        if ts_lang_mod is None:
            return None
        raw_lang = (
            ts_lang_mod.language_tsx()
            if file_suffix.lower() == ".tsx"
            else ts_lang_mod.language_typescript()
        )
        return ts_mod.Language(raw_lang)
    return None


def decode_node_text(node: Any) -> str:
    """Decodifica texto UTF-8 de um nó ``tree_sitter.Node``."""
    raw: bytes = getattr(node, "text", b"") or b""
    return raw.decode("utf-8", errors="replace")


def extract_first_line_signature(node: Any) -> str:
    """Extrai a assinatura compacta (primeira linha) de um nó de símbolo."""
    text = decode_node_text(node).strip()
    if not text:
        return ""
    first_line = text.splitlines()[0].strip()
    return first_line[:160]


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


def collect_referenced_identifiers(root_node: Any, self_name: str) -> dict[str, int]:
    """Conta identificadores referenciados dentro do corpo de um símbolo."""
    counts: dict[str, int] = defaultdict(int)
    stack: list[Any] = [root_node]
    while stack:
        current = stack.pop()
        node_type: str = getattr(current, "type", "")
        if node_type in ("identifier", "type_identifier", "field_identifier"):
            name = decode_node_text(current).strip()
            if name and name != self_name:
                counts[name] += 1
        children = getattr(current, "children", ())
        stack.extend(reversed(children))
    return counts


def extract_symbol_name_from_node(node: Any) -> str:
    """Extrai o nome declarado de uma função, classe, método ou declaração léxica."""
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return decode_node_text(name_node).strip()
    if node.type == "type_declaration":
        for child in node.named_children:
            spec_name = child.child_by_field_name("name")
            if spec_name is not None:
                return decode_node_text(spec_name).strip()
    if node.type in ("lexical_declaration", "variable_declaration"):
        return extract_ts_arrow_name(node)
    return ""


def extract_ts_arrow_name(node: Any) -> str:
    """Extrai nome de constante TypeScript associada a função/arrow function."""
    for child in node.named_children:
        if child.type != "variable_declarator":
            continue
        val_node = child.child_by_field_name("value")
        name_node = child.child_by_field_name("name")
        if val_node is None or name_node is None:
            continue
        if val_node.type in ("arrow_function", "function_expression"):
            return decode_node_text(name_node).strip()
    return ""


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


def extract_go_method_symbol_name(node: Any) -> str:
    """Extrai identificador ``Receiver.Method`` ou ``Method`` para métodos Go."""
    name_node = node.child_by_field_name("name")
    return decode_node_text(name_node).strip() if name_node is not None else ""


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


def extract_import_targets_from_node(node: Any, language: str) -> list[str]:
    """Extrai nomes de módulos importados de um nó de import CST."""
    text = decode_node_text(node).strip()
    if language == "python":
        return parse_python_import_line(text)
    if language == "go":
        return parse_go_import_block(text)
    return parse_ts_import_line(text)


def parse_python_import_line(text: str) -> list[str]:
    """Extrai módulos raiz de declarações ``import`` / ``from ... import`` em Python."""
    stripped = text.strip()
    if stripped.startswith("from "):
        parts = stripped.split()
        if len(parts) >= 2:
            return [parts[1].lstrip(".") or parts[1]]
    if stripped.startswith("import "):
        body = stripped[7:]
        results: list[str] = []
        for item in body.split(","):
            token = item.strip().split(" as ")[0].strip()
            if token:
                results.append(token)
        return results
    return []


def parse_go_import_block(text: str) -> list[str]:
    """Extrai caminhos entre aspas de blocos ``import`` em Go."""
    imports: list[str] = []
    for line in text.splitlines():
        start = line.find('"')
        end = line.rfind('"')
        if start != -1 and end > start:
            imports.append(line[start + 1 : end])
    return imports


def parse_ts_import_line(text: str) -> list[str]:
    """Extrai especificadores de módulo de ``import ... from '...'`` em TypeScript."""
    for quote in ('"', "'"):
        idx = text.rfind(f"from {quote}")
        if idx == -1:
            continue
        sub = text[idx + 6 :]
        end = sub.find(quote)
        if end != -1:
            return [sub[:end]]
    return []


def load_query_file_source(language: str) -> str:
    """Carrega o arquivo declarativo ``queries/symbols.scm`` do catálogo da linguagem."""
    query_path = QUERIES_CATALOG_ROOT / language / "queries" / "symbols.scm"
    return query_path.read_text(encoding="utf-8") if query_path.is_file() else ""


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


def match_module_by_suffix(
    suffix: str,
    source_module: str,
    known_modules: set[str],
) -> str | None:
    """Encontra módulo interno distinto de ``source_module`` terminado por ``suffix``."""
    for candidate in sorted(known_modules):
        if candidate != source_module and candidate.endswith(suffix):
            return candidate
    return None


def resolve_python_internal_import(
    imp: str,
    source_module: str,
    known_modules: set[str],
) -> str | None:
    """Resolve import Python para módulo interno correspondente."""
    for candidate in sorted(known_modules):
        if candidate == source_module:
            continue
        if candidate == imp or candidate.endswith(f".{imp}") or imp.endswith(f".{candidate}"):
            return candidate
    return None


def resolve_internal_import_target(
    imp: str,
    source_module: str,
    known_modules: set[str],
    language: str,
) -> str | None:
    """Resolve um import externo para um identificador de módulo interno do pacote."""
    if imp in known_modules and imp != source_module:
        return imp
    if language == "python":
        return resolve_python_internal_import(imp, source_module, known_modules)
    if language == "typescript" and imp.startswith("."):
        return match_module_by_suffix(imp.rsplit("/", 1)[-1], source_module, known_modules)
    if language == "go":
        return match_module_by_suffix(imp.rsplit("/", 1)[-1], source_module, known_modules)
    return None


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


def build_undirected_weights(
    graph: SymbolDependencyGraph,
) -> dict[str, dict[str, float]]:
    """Constrói mapa simétrico de adjacência ponderada sobre ``SymbolDependencyGraph``."""
    adj: dict[str, dict[str, float]] = {node.symbol_id: {} for node in graph.nodes}
    for edge in graph.edges:
        if edge.source == edge.target:
            continue
        adj.setdefault(edge.source, {})
        adj.setdefault(edge.target, {})
        adj[edge.source][edge.target] = adj[edge.source].get(edge.target, 0.0) + edge.weight
        adj[edge.target][edge.source] = adj[edge.target].get(edge.source, 0.0) + edge.weight
    return adj


def compute_lcom4(graph: SymbolDependencyGraph) -> tuple[int, list[list[str]]]:
    """Calcula LCOM4 (Hitz & Montazeri) como número de componentes conexos de ``graph``."""
    if not graph.nodes:
        return 0, []
    adj = build_undirected_weights(graph)
    visited: set[str] = set()
    components: list[list[str]] = []
    for node_id in sorted(adj):
        if node_id in visited:
            continue
        queue: deque[str] = deque([node_id])
        visited.add(node_id)
        comp: list[str] = []
        while queue:
            current = queue.popleft()
            comp.append(current)
            for neighbor in sorted(adj[current]):
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append(neighbor)
        components.append(sorted(comp))
    components.sort(key=lambda item: (-len(item), item[0]))
    return len(components), components


def compute_graph_density(graph: SymbolDependencyGraph) -> float:
    """Calcula a densidade interna ``rho = 2|E| / (|V|(|V|-1))`` de um grafo simples."""
    n = len(graph.nodes)
    if n < 2:
        return 1.0
    unique_pairs = {
        tuple(sorted((edge.source, edge.target)))
        for edge in graph.edges
        if edge.source != edge.target
    }
    return (2.0 * len(unique_pairs)) / (n * (n - 1))


def compute_modularity_q(
    graph: SymbolDependencyGraph,
    partition: dict[str, int],
    resolution: float = 1.0,
) -> float:
    """Calcula a modularidade ponderada de Newman–Girvan (``Q``)."""
    adj = build_undirected_weights(graph)
    degrees = {node: sum(neighbors.values()) for node, neighbors in adj.items()}
    total_mass = sum(degrees.values()) / 2.0
    if total_mass <= 0.0:
        return 0.0

    internal_weight: dict[int, float] = defaultdict(float)
    community_degree: dict[int, float] = defaultdict(float)
    for node, deg in degrees.items():
        comm = partition.get(node, 0)
        community_degree[comm] += deg
        for neighbor, weight in adj[node].items():
            if partition.get(neighbor, 0) == comm:
                internal_weight[comm] += weight

    two_m = 2.0 * total_mass
    q_value = 0.0
    for comm, deg_sum in community_degree.items():
        q_value += (internal_weight[comm] / two_m) - resolution * ((deg_sum / two_m) ** 2)
    return q_value


def compute_node_move_gain(
    node: str,
    target_comm: int,
    node_degree: float,
    adj: dict[str, dict[str, float]],
    partition: dict[str, int],
    comm_degrees: dict[int, float],
    two_m: float,
    resolution: float,
) -> float:
    """Calcula ganho ``Delta Q`` ao mover ``node`` para ``target_comm``."""
    weights_to_comm = sum(
        weight
        for neighbor, weight in adj[node].items()
        if partition[neighbor] == target_comm
    )
    comm_deg = comm_degrees.get(target_comm, 0.0)
    return (weights_to_comm / two_m) - resolution * (comm_deg * node_degree) / (two_m * two_m)


def choose_best_community_for_node(
    node: str,
    current_comm: int,
    node_deg: float,
    adj: dict[str, dict[str, float]],
    partition: dict[str, int],
    comm_degrees: dict[int, float],
    two_m: float,
    resolution: float,
) -> int:
    """Seleciona a comunidade vizinha que maximiza o ganho ``Delta Q`` para ``node``."""
    candidates = {current_comm} | {partition[nb] for nb in adj[node]}
    best_comm = current_comm
    best_gain = -1.0
    for cand in sorted(candidates):
        gain = compute_node_move_gain(
            node, cand, node_deg, adj, partition, comm_degrees, two_m, resolution
        )
        if gain > best_gain + 1e-12:
            best_gain = gain
            best_comm = cand
    return best_comm


def run_local_move_phase(
    adj: dict[str, dict[str, float]],
    partition: dict[str, int],
    degrees: dict[str, float],
    two_m: float,
    resolution: float,
) -> bool:
    """Fase 1 (Louvain/Leiden): move nós localmente maximizando ganho de modularidade."""
    comm_degrees: dict[int, float] = defaultdict(float)
    for node, comm in partition.items():
        comm_degrees[comm] += degrees[node]

    changed = False
    for _ in range(16):
        moved_in_pass = False
        for node in sorted(adj):
            current_comm = partition[node]
            node_deg = degrees[node]
            comm_degrees[current_comm] -= node_deg
            best_comm = choose_best_community_for_node(
                node, current_comm, node_deg, adj, partition, comm_degrees, two_m, resolution
            )
            partition[node] = best_comm
            comm_degrees[best_comm] += node_deg
            if best_comm != current_comm:
                moved_in_pass = True
                changed = True
        if not moved_in_pass:
            break
    return changed


def split_disconnected_community(
    nodes: list[str],
    adj: dict[str, dict[str, float]],
) -> list[list[str]]:
    """Refina uma comunidade dividindo-a em subcomponentes conexos (garantia Leiden)."""
    allowed = set(nodes)
    visited: set[str] = set()
    subcomms: list[list[str]] = []
    for start in sorted(nodes):
        if start in visited:
            continue
        queue: deque[str] = deque([start])
        visited.add(start)
        part: list[str] = []
        while queue:
            current = queue.popleft()
            part.append(current)
            for nb in sorted(adj[current]):
                if nb in allowed and nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        subcomms.append(sorted(part))
    return subcomms


def detect_leiden_communities(
    graph: SymbolDependencyGraph,
    resolution: float = 1.0,
) -> tuple[list[list[str]], float]:
    """Detecta comunidades bem conectadas (Leiden: movimento local + refinamento)."""
    if not graph.nodes:
        return [], 0.0
    adj = build_undirected_weights(graph)
    degrees = {node: sum(neighbors.values()) for node, neighbors in adj.items()}
    two_m = sum(degrees.values())
    if two_m <= 0.0:
        singleton_clusters = [[node] for node in sorted(adj)]
        return singleton_clusters, 0.0

    partition = {node: idx for idx, node in enumerate(sorted(adj))}
    run_local_move_phase(adj, partition, degrees, two_m, resolution)

    grouped: dict[int, list[str]] = defaultdict(list)
    for node, comm in partition.items():
        grouped[comm].append(node)

    refined: list[list[str]] = []
    for members in grouped.values():
        refined.extend(split_disconnected_community(members, adj))

    refined.sort(key=lambda item: (-len(item), item[0]))
    refined_partition = {
        node: idx for idx, cluster in enumerate(refined) for node in cluster
    }
    delta_q = max(0.0, compute_modularity_q(graph, refined_partition, resolution))
    return refined, delta_q


class TarjanSCCFinder:
    """Implementação iterativa/estruturada do algoritmo de Tarjan (O(|V| + |E|))."""

    def __init__(self, adjacency: dict[str, list[str]]) -> None:
        """Inicializa estado de DFS sobre o grafo direcionado de módulos."""
        self.adjacency = adjacency
        self.index_counter = 0
        self.indices: dict[str, int] = {}
        self.lowlinks: dict[str, int] = {}
        self.on_stack: set[str] = set()
        self.stack: list[str] = []
        self.cycles: list[list[str]] = []

    def strong_connect(self, node: str) -> None:
        """Executa DFS de Tarjan a partir de ``node`` coletando SCCs de tamanho > 1."""
        self.indices[node] = self.index_counter
        self.lowlinks[node] = self.index_counter
        self.index_counter += 1
        self.stack.append(node)
        self.on_stack.add(node)

        for neighbor in sorted(self.adjacency.get(node, [])):
            if neighbor not in self.indices:
                self.strong_connect(neighbor)
                self.lowlinks[node] = min(self.lowlinks[node], self.lowlinks[neighbor])
            elif neighbor in self.on_stack:
                self.lowlinks[node] = min(self.lowlinks[node], self.indices[neighbor])

        if self.lowlinks[node] == self.indices[node]:
            component: list[str] = []
            while True:
                member = self.stack.pop()
                self.on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                self.cycles.append(sorted(component))


def compute_tarjan_scc(adjacency: dict[str, list[str]]) -> list[list[str]]:
    """Retorna todos os componentes fortemente conexos cíclicos (``|SCC| > 1``)."""
    all_nodes: set[str] = set(adjacency)
    for targets in adjacency.values():
        all_nodes.update(targets)
    finder = TarjanSCCFinder(adjacency)
    for node in sorted(all_nodes):
        if node not in finder.indices:
            finder.strong_connect(node)
    return sorted(finder.cycles, key=lambda item: (item[0], len(item)))


def compute_martin_metrics(
    module_id: str,
    adjacency: dict[str, list[str]],
) -> tuple[int, int, float]:
    """Calcula métricas de pacote de Robert C. Martin: ``(Ca, Ce, I)``."""
    ce_targets = {target for target in adjacency.get(module_id, []) if target != module_id}
    ca_sources = {
        source
        for source, targets in adjacency.items()
        if source != module_id and module_id in targets
    }
    ca = len(ca_sources)
    ce = len(ce_targets)
    instability = (ce / (ca + ce)) if (ca + ce) > 0 else 0.0
    return ca, ce, instability
