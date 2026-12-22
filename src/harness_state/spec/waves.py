"""Cálculo determinístico de ondas topológicas compostas (Capability × Repositório)."""

from collections import deque

from harness_state.capabilities import strip_wikilink
from harness_state.models import AffectedCapability, CodeOwnerRef, ExecutionWave

CompositeNodeInfo = tuple[str, str, list[str]]


class CyclicDependencyError(ValueError):
    """Erro disparado quando um ciclo é detectado em DAG de capability, repo ou composto."""


def normalize_repo_key(repo: str) -> str:
    """Normaliza o identificador do repositório para nome curto em minúsculas.

    Args:
        repo: Nome curto ou slug completo (`org/repo`).

    Returns:
        Chave normalizada em minúsculas sem prefixo de organização.
    """
    return repo.strip().lower().split("/")[-1]


def trace_cycle_from_node(
    node: str,
    graph: dict[str, list[str]],
    state: dict[str, int],
    stack: list[str],
    cycles: list[list[str]],
) -> None:
    """Executa DFS de 3 cores a partir de `node` acumulando ciclos encontrados.

    Args:
        node: Nó atualmente visitado.
        graph: Grafo de adjacência (`nó -> dependências`).
        state: Mapa de estados (`0=não visitado`, `1=em pilha`, `2=concluído`).
        stack: Pilha atual do caminho DFS.
        cycles: Lista mutável onde os ciclos fechados são anexados.
    """
    state[node] = 1
    stack.append(node)
    for dep in sorted(set(graph.get(node, []))):
        dep_state = state.get(dep, 0)
        if dep_state == 1:
            start_idx = stack.index(dep)
            cycles.append([*stack[start_idx:], dep])
            continue
        if dep_state == 0:
            trace_cycle_from_node(dep, graph, state, stack, cycles)
    stack.pop()
    state[node] = 2


def detect_dag_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    """Detecta todos os ciclos em um grafo direcionado de dependências.

    Args:
        graph: Dicionário mapeando cada nó à lista de nós dos quais depende.

    Returns:
        Lista de ciclos fechados (ex: `[['a', 'b', 'a']]`), ou lista vazia se acíclico.
    """
    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []
    all_nodes = sorted(
        {key for key in graph} | {dep for deps in graph.values() for dep in deps}
    )
    for node in all_nodes:
        if state.get(node, 0) == 0:
            trace_cycle_from_node(node, graph, state, stack, cycles)
    return cycles


def collect_reachable_nodes(
    start: str,
    adjacency: dict[str, list[str]],
) -> set[str]:
    """Coleta todos os nós transitivamente alcançáveis a partir de `start`.

    Args:
        start: Nó inicial da busca.
        adjacency: Grafo de adjacência (`nó -> vizinhos`).

    Returns:
        Conjunto de nós alcançáveis (excluindo o próprio `start`).
    """
    visited: set[str] = set()
    pending = deque(adjacency.get(start, []))
    while pending:
        current = pending.popleft()
        if current == start or current in visited:
            continue
        visited.add(current)
        for nxt in adjacency.get(current, []):
            if nxt not in visited:
                pending.append(nxt)
    return visited


def compute_transitive_ancestors(
    graph: dict[str, list[str]],
    normalize_keys: bool = False,
) -> dict[str, set[str]]:
    """Calcula o fecho transitivo de dependências para cada nó do grafo.

    Args:
        graph: Mapa `nó -> dependências diretas`.
        normalize_keys: Quando True, normaliza chaves e dependências via `normalize_repo_key`.

    Returns:
        Dicionário `nó -> conjunto de ancestrais transitivos`.
    """
    normalized: dict[str, list[str]] = {}
    for raw_key, raw_deps in graph.items():
        key = normalize_repo_key(raw_key) if normalize_keys else strip_wikilink(raw_key)
        deps = [
            normalize_repo_key(dep) if normalize_keys else strip_wikilink(dep)
            for dep in raw_deps
        ]
        normalized.setdefault(key, []).extend(deps)
        for dep in deps:
            normalized.setdefault(dep, [])

    return {
        node: collect_reachable_nodes(node, normalized)
        for node in normalized
    }


def extract_unique_owner_repos(owners: list[CodeOwnerRef]) -> list[str]:
    """Deduplica repositórios de `CodeOwnerRef` preservando a ordem de declaração.

    Args:
        owners: Lista de referências de ownership de uma capability.

    Returns:
        Lista deduplicada de slugs/nomes canônicos de repositório.
    """
    repos: list[str] = []
    seen_keys: set[str] = set()
    for owner in owners:
        repo_key = normalize_repo_key(owner.repo)
        if not repo_key or repo_key in seen_keys:
            continue
        seen_keys.add(repo_key)
        repos.append(owner.repo)
    return repos


def build_composite_nodes(
    affected_capabilities: list[AffectedCapability],
    code_owners_map: dict[str, list[CodeOwnerRef]],
) -> dict[str, CompositeNodeInfo]:
    """Constrói os nós compostos `(capability, repo)` para planejamento de ondas.

    Args:
        affected_capabilities: Capabilities impactadas pelo Change Proposal.
        code_owners_map: Mapa `capability_id -> list[CodeOwnerRef]`.

    Returns:
        Dicionário `f"{cap_id}::{norm_repo}" -> (cap_id, canonical_repo, req_ids)`.
    """
    nodes: dict[str, CompositeNodeInfo] = {}
    for affected in affected_capabilities:
        cap_id = strip_wikilink(affected.capability)
        reqs = [
            strip_wikilink(req)
            for req in affected.requirements
            if strip_wikilink(req)
        ]
        unique_repos = extract_unique_owner_repos(code_owners_map.get(cap_id, []))
        for canonical_repo in unique_repos:
            norm_repo = normalize_repo_key(canonical_repo)
            node_key = f"{cap_id}::{norm_repo}"
            nodes[node_key] = (cap_id, canonical_repo, list(reqs))
    return nodes


def build_composite_edges(
    nodes: dict[str, CompositeNodeInfo],
    cap_ancestors: dict[str, set[str]],
    repo_ancestors: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Conecta nós compostos segundo `capability_dag` e `repo_dag`.

    Args:
        nodes: Nós compostos produzidos por `build_composite_nodes`.
        cap_ancestors: Fecho transitivo do DAG de capabilities.
        repo_ancestors: Fecho transitivo do DAG de repositórios.

    Returns:
        Grafo direcionado `node_key -> lista ordenada de dependências`.
    """
    graph: dict[str, list[str]] = {key: [] for key in nodes}
    node_keys = sorted(nodes)
    for target_key in node_keys:
        cap_u, repo_u, _ = nodes[target_key]
        norm_repo_u = normalize_repo_key(repo_u)
        cap_deps = cap_ancestors.get(cap_u, set())
        repo_deps = repo_ancestors.get(norm_repo_u, set())
        for dep_key in node_keys:
            if dep_key == target_key:
                continue
            cap_v, repo_v, _ = nodes[dep_key]
            norm_repo_v = normalize_repo_key(repo_v)
            if cap_v in cap_deps or norm_repo_v in repo_deps:
                graph[target_key].append(dep_key)
    return graph


def reduce_transitive_edges(graph: dict[str, list[str]]) -> dict[str, list[str]]:
    """Remove arestas redundantes já implicadas por dependência transitiva.

    Args:
        graph: Grafo acíclico de dependências (`nó -> dependências`).

    Returns:
        Grafo reduzido mantendo apenas dependências diretas essenciais.
    """
    reachability = {
        node: collect_reachable_nodes(node, graph)
        for node in graph
    }
    reduced: dict[str, list[str]] = {}
    for node, deps in graph.items():
        indirect: set[str] = set()
        for dep in deps:
            indirect.update(reachability.get(dep, set()))
        reduced[node] = [dep for dep in sorted(set(deps)) if dep not in indirect]
    return reduced


def topological_sort_composite(
    graph: dict[str, list[str]],
    nodes: dict[str, CompositeNodeInfo],
) -> list[str]:
    """Ordena topologicamente os nós compostos de forma determinística (Kahn).

    Args:
        graph: DAG reduzido (`nó -> dependências`).
        nodes: Metadados dos nós compostos.

    Returns:
        Lista de `node_key` em ordem segura de execução.
    """
    in_degree: dict[str, int] = {key: len(deps) for key, deps in graph.items()}
    dependents: dict[str, list[str]] = {key: [] for key in graph}
    for node, deps in graph.items():
        for dep in deps:
            dependents[dep].append(node)

    ready = [key for key, deg in in_degree.items() if deg == 0]
    ordered: list[str] = []
    while ready:
        ready.sort(
            key=lambda k: (normalize_repo_key(nodes[k][1]), nodes[k][0], k)
        )
        current = ready.pop(0)
        ordered.append(current)
        for nxt in dependents[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                ready.append(nxt)
    return ordered


def format_cycles_message(label: str, cycles: list[list[str]]) -> str:
    """Formata mensagem descritiva para erro de ciclo em DAG."""
    rendered = "; ".join(" -> ".join(cycle) for cycle in cycles)
    return f"Ciclo detectado no DAG {label}: {rendered}"


def calculate_composite_waves(
    affected_capabilities: list[AffectedCapability],
    capability_dag: dict[str, list[str]],
    repo_dag: dict[str, list[str]],
    code_owners_map: dict[str, list[CodeOwnerRef]],
) -> list[ExecutionWave]:
    """Calcula ondas topológicas compostas sobre pares `(capability, repo)`.

    Args:
        affected_capabilities: Lista de capabilities impactadas pela mudança.
        capability_dag: Mapa `capability_id -> capabilities upstream`.
        repo_dag: Mapa `repo -> repositórios upstream`.
        code_owners_map: Mapa `capability_id -> list[CodeOwnerRef]`.

    Returns:
        Lista ordenada de `ExecutionWave` com `release_gate` calculado nas bordas cross-repo.

    Raises:
        CyclicDependencyError: Se houver ciclo em `capability_dag`, `repo_dag` ou no DAG composto.
    """
    cap_cycles = detect_dag_cycles(capability_dag)
    if cap_cycles:
        raise CyclicDependencyError(format_cycles_message("de capabilities", cap_cycles))

    repo_cycles = detect_dag_cycles(repo_dag)
    if repo_cycles:
        raise CyclicDependencyError(format_cycles_message("de repositórios", repo_cycles))

    nodes = build_composite_nodes(affected_capabilities, code_owners_map)
    if not nodes:
        return []

    cap_ancestors = compute_transitive_ancestors(capability_dag, normalize_keys=False)
    repo_ancestors = compute_transitive_ancestors(repo_dag, normalize_keys=True)
    composite_graph = build_composite_edges(nodes, cap_ancestors, repo_ancestors)

    composite_cycles = detect_dag_cycles(composite_graph)
    if composite_cycles:
        raise CyclicDependencyError(format_cycles_message("composto", composite_cycles))

    reduced = reduce_transitive_edges(composite_graph)
    ordered_keys = topological_sort_composite(reduced, nodes)
    wave_index = {key: idx for idx, key in enumerate(ordered_keys, start=1)}

    waves: list[ExecutionWave] = []
    for key in ordered_keys:
        cap_id, canonical_repo, reqs = nodes[key]
        curr_repo_key = normalize_repo_key(canonical_repo)
        dep_numbers = sorted(wave_index[dep] for dep in reduced[key])
        needs_release_gate = any(
            normalize_repo_key(nodes[dep][1]) != curr_repo_key
            for dep in reduced[key]
        )
        waves.append(
            ExecutionWave(
                wave=wave_index[key],
                capability=cap_id,
                repo=canonical_repo,
                requirements=reqs,
                depends_on=dep_numbers,
                release_gate=needs_release_gate,
                status="PENDING" if not dep_numbers else "BLOCKED",
            )
        )
    return waves
