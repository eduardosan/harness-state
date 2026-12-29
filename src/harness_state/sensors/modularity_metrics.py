"""Métricas agnósticas de grafos de modularidade (LCOM4, Leiden, Tarjan SCC e Martin)."""

from collections import defaultdict, deque

from harness_state.sensors.modularity_types import SymbolDependencyGraph

__all__ = [
    "TarjanSCCFinder",
    "build_undirected_weights",
    "choose_best_community_for_node",
    "compute_graph_density",
    "compute_lcom4",
    "compute_martin_metrics",
    "compute_modularity_q",
    "compute_node_move_gain",
    "compute_tarjan_scc",
    "detect_leiden_communities",
    "run_local_move_phase",
    "split_disconnected_community",
]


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
