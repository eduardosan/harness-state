"""Descoberta de dependências pyproject.toml, DAG de capabilities e code_owners legados."""

from pathlib import Path
from typing import Any

from harness_state.capabilities import ManifestConfig
from harness_state.pyproject_packages import (
    normalize_dist_name,
    read_project_name,
    resolve_internal_dependencies,
    resolve_python_package_roots,
)
from harness_state.spec.legacy_spec_codec import LegacySpecRecord, normalize_repo_short
from harness_state.spec.waves import CyclicDependencyError, detect_dag_cycles

__all__ = [
    "build_capability_code_owners",
    "build_owners_for_repo",
    "collect_capability_candidate_repos",
    "collect_repo_dependency_maps",
    "compute_capability_dag_from_pyproject",
    "compute_transitive_deps",
]


def build_capability_code_owners(
    cap_data: dict[str, Any],
    cap_specs: list[LegacySpecRecord],
    manifest: ManifestConfig,
    workspace_root: Path,
) -> list[dict[str, Any]]:
    """Constrói entradas `code_owners` usando raízes reais do `pyproject.toml`."""
    manifest_by_name = {repo.name: repo for repo in manifest.repositories}
    owners: list[dict[str, Any]] = []
    for name in collect_capability_candidate_repos(cap_data, cap_specs):
        repo_meta = manifest_by_name.get(name)
        if repo_meta is None:
            continue
        owners.extend(build_owners_for_repo(repo_meta, workspace_root))
    return owners

def build_owners_for_repo(repo_meta: Any, workspace_root: Path) -> list[dict[str, Any]]:
    """Constrói entradas `code_owners` para um único repositório do manifest."""
    repo_dir = workspace_root / repo_meta.name
    is_python_pkg = (
        repo_meta.language.lower() == "python"
        and (repo_dir / "pyproject.toml").is_file()
    )
    if not is_python_pkg:
        return [{"repo": repo_meta.repo, "path": "", "symbols": []}]
    roots = resolve_python_package_roots(repo_dir)
    return [{"repo": repo_meta.repo, "path": f"{root}/", "symbols": []} for root in roots]

def collect_capability_candidate_repos(
    cap_data: dict[str, Any],
    cap_specs: list[LegacySpecRecord],
) -> list[str]:
    """Reúne nomes curtos únicos de repos do `context_map` e das specs da capability."""
    names: list[str] = []
    raw_candidates: list[Any] = []
    ctx = cap_data.get("context_map") or {}
    if isinstance(ctx, dict):
        raw_candidates.append(ctx.get("sdk_layer") or "")
        raw_candidates.extend(ctx.get("downstream_consumers") or [])
    for spec in cap_specs:
        raw_candidates.extend(spec.target_repos)
    for raw in raw_candidates:
        short = normalize_repo_short(str(raw))
        if short and short not in names:
            names.append(short)
    return names

def collect_repo_dependency_maps(
    manifest: ManifestConfig,
    workspace_root: Path,
) -> tuple[dict[str, list[str]], list[str]]:
    """Calcula dependências internas via `pyproject.toml` e lista divergências com o manifest."""
    dist_to_repo: dict[str, str] = {}
    python_dirs: dict[str, Path] = {}
    for repo in manifest.repositories:
        repo_dir = workspace_root / repo.name
        if (repo_dir / "pyproject.toml").is_file():
            python_dirs[repo.name] = repo_dir
            dist_name = read_project_name(repo_dir) or repo.name
            dist_to_repo[normalize_dist_name(dist_name)] = repo.name

    direct_deps: dict[str, list[str]] = {}
    warnings: list[str] = []
    manifest_map = {r.name: r for r in manifest.repositories}
    for repo_name, repo_dir in sorted(python_dirs.items()):
        deps = resolve_internal_dependencies(repo_dir, dist_to_repo)
        direct_deps[repo_name] = deps
        manifest_deps = {
            normalize_repo_short(d) for d in manifest_map[repo_name].depends_on
        }
        py_deps = set(deps)
        if manifest_deps != py_deps:
            only_manifest = sorted(manifest_deps - py_deps)
            only_pyproject = sorted(py_deps - manifest_deps)
            warnings.append(
                f"Divergência depends_on em {repo_name}: "
                f"apenas manifest={only_manifest}, apenas pyproject={only_pyproject}."
            )
    return direct_deps, warnings

def compute_capability_dag_from_pyproject(
    raw_caps: dict[str, dict[str, Any]],
    direct_deps: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Deriva `depends_on_capabilities` a partir das dependências transitivas dos `sdk_layer`."""
    primary_repo: dict[str, str] = {}
    for cap_id, data in raw_caps.items():
        ctx = data.get("context_map") or {}
        if isinstance(ctx, dict):
            primary_repo[cap_id] = normalize_repo_short(str(ctx.get("sdk_layer") or ""))
        else:
            primary_repo[cap_id] = ""

    dag: dict[str, list[str]] = {}
    for cap_id in sorted(raw_caps):
        repo_a = primary_repo.get(cap_id, "")
        if not repo_a or repo_a not in direct_deps:
            dag[cap_id] = []
            continue
        transitive = compute_transitive_deps(repo_a, direct_deps)
        deps = [
            other_cap
            for other_cap in sorted(raw_caps)
            if other_cap != cap_id and primary_repo.get(other_cap, "") in transitive
        ]
        dag[cap_id] = deps

    cycles = detect_dag_cycles(dag)
    if cycles:
        rendered = "; ".join(" -> ".join(cycle) for cycle in cycles)
        raise CyclicDependencyError(f"Ciclo detectado no DAG de capabilities: {rendered}")
    return dag

def compute_transitive_deps(
    start: str,
    direct_deps: dict[str, list[str]],
) -> set[str]:
    """Calcula o conjunto transitivo de dependências internas a partir de `start`."""
    visited: set[str] = set()
    stack = list(direct_deps.get(start, []))
    while stack:
        current = stack.pop()
        if current == start or current in visited:
            continue
        visited.add(current)
        stack.extend(direct_deps.get(current, []))
    return visited
