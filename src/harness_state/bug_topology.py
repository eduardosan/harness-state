"""Topologia de spokes, cálculo de ondas e descoberta de prompts para fluxos de bug."""

import re
from pathlib import Path
from typing import Any

import yaml

from harness_state.bug_parser import BugPlan
from harness_state.sensors.prompt_sensor import discover_prompts_in_repository
from harness_state.spec.lifecycle import locate_repo_dir
from harness_state.workspace import find_manifest_path

__all__ = [
    "bug_plan_mentions_prompts",
    "build_spoke_dependency_map",
    "calculate_spoke_wave_recursive",
    "discover_prompts_for_bug_spoke",
    "ensure_bug_plan_has_prompts",
    "find_matching_spoke_child_dir",
    "is_ai_agent_spoke",
    "resolve_spoke_directory",
    "resolve_spoke_wave_and_dependencies",
]


def calculate_spoke_wave_recursive(
    spoke_name: str, dep_map: dict[str, list[str]], visited: set[str]
) -> int:
    """Calcula recursivamente a onda topológica de um spoke a partir de dependências.

    Args:
        spoke_name: Nome limpo do spoke.
        dep_map: Mapeamento de spokes para suas dependências.
        visited: Conjunto de nós já visitados para evitar ciclos.

    Returns:
        Número da onda (1 para base, 2+ para consumidores).
    """
    if spoke_name in visited:
        return 1
    visited.add(spoke_name)
    deps = dep_map.get(spoke_name, [])
    if not deps:
        return 1
    return 1 + max(
        (calculate_spoke_wave_recursive(dep, dep_map, visited) for dep in deps),
        default=0,
    )

def build_spoke_dependency_map(
    repos: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Constrói o mapeamento bidirecional de nomes/slugs para dependências limpas.

    Args:
        repos: Lista de dicionários de repositórios extraídos do manifesto.

    Returns:
        Dicionário associando nomes e slugs às suas dependências.
    """
    dep_map: dict[str, list[str]] = {}
    for entry in repos:
        name = entry.get("name", "")
        slug = entry.get("repo", "")
        deps = entry.get("depends_on", []) or []
        clean_deps = [d.split("/")[-1].strip() for d in deps if d]
        if name:
            dep_map[name] = clean_deps
        if slug:
            dep_map[slug] = clean_deps
            dep_map[slug.split("/")[-1]] = clean_deps
    return dep_map

def resolve_spoke_wave_and_dependencies(
    spoke: str, workspace_root: Path | None = None
) -> tuple[int, list[str]]:
    """Calcula a onda topológica e as dependências diretas de um spoke no manifesto.

    Args:
        spoke: Nome ou slug do spoke afetado (ex: 'customer-support-vehicles').
        workspace_root: Diretório opcional da raiz do workspace.

    Returns:
        Tupla contendo `(wave, direct_dependencies)`.
    """
    if not spoke or spoke == "unknown":
        return 1, []

    manifest_path = find_manifest_path(workspace_root=workspace_root)
    if not manifest_path or not manifest_path.is_file():
        return 1, []

    try:
        data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return 1, []

    repos = data.get("repositories", [])
    dep_map = build_spoke_dependency_map(repos)

    clean_spoke = spoke.split("/")[-1].strip()
    direct_deps = dep_map.get(spoke, []) or dep_map.get(clean_spoke, [])

    wave = calculate_spoke_wave_recursive(clean_spoke, dep_map, set())
    return wave, direct_deps

def is_ai_agent_spoke(spoke: str, manifest_path: Path | None) -> bool:
    """Verifica se o spoke possui o papel 'ai-agent' no manifesto corporativo.

    Args:
        spoke: Nome ou identificador do repositório/spoke.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        True se o papel configurado for 'ai-agent', False caso contrário.
    """
    if not manifest_path or not manifest_path.is_file():
        return False
    try:
        data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return False

    clean_spoke = spoke.split("/")[-1].strip()
    for repo_item in data.get("repositories", []):
        if not isinstance(repo_item, dict):
            continue
        repo_name = str(repo_item.get("repo", "")).split("/")[-1].strip()
        if repo_name == clean_spoke:
            return repo_item.get("role") == "ai-agent"
    return False

def bug_plan_mentions_prompts(plan: BugPlan) -> bool:
    """Verifica se os campos textuais do BugPlan mencionam termos de prompts.

    Args:
        plan: Instância do BugPlan inspecionada.

    Returns:
        True se contiver termos relacionados a instruções de prompts ou Langfuse.
    """
    combined = " ".join(
        [
            plan.intake_prompt or "",
            plan.summary or "",
            plan.observed_behavior or "",
            plan.expected_behavior or "",
        ]
    )
    return bool(
        re.search(r"\bprompts?\.py\b", combined, re.IGNORECASE)
        or re.search(r"\binstruction\b", combined, re.IGNORECASE)
        or re.search(r"\blangfuse\b", combined, re.IGNORECASE)
    )

def discover_prompts_for_bug_spoke(
    spoke: str,
    workspace_root: Path,
    manifest: Path | None,
) -> list[str]:
    """Descobre prompts em um spoke do bug caso o diretório exista.

    Args:
        spoke: Nome do repositório/spoke afetado.
        workspace_root: Diretório raiz do workspace.
        manifest: Caminho opcional do manifest.yaml.

    Returns:
        Lista de identificadores de prompts localizados.
    """
    repo_dir = locate_repo_dir(
        repo_name=spoke,
        workspace_root=workspace_root,
        manifest_path=manifest,
    )
    if not (repo_dir and repo_dir.is_dir()):
        return []
    return discover_prompts_in_repository(repo_dir)

def ensure_bug_plan_has_prompts(
    plan: BugPlan,
    workspace_root: Path = Path("."),
    manifest_path: Path | None = None,
) -> list[str]:
    """Garante que o BugPlan contenha declaração formal de prompts governados.

    Se `plan.prompts` já contiver itens, normaliza strings e retorna. Caso esteja
    vazio, investiga se o spoke afetado é um agente de IA ou se o defeito menciona
    prompts, auto-descobrindo os prompts do repositório via Langfuse governance.

    Args:
        plan: Especificação formal do defeito.
        workspace_root: Diretório raiz do workspace.
        manifest_path: Caminho opcional para o manifest.yaml.

    Returns:
        Lista de identificadores de prompts governados associados ao defeito.
    """
    if plan.prompts:
        raw_prompts: list[Any] = list(plan.prompts)
        plan.prompts = [
            p["name"] if isinstance(p, dict) else str(p) for p in raw_prompts if p
        ]
        return plan.prompts

    if not plan.affected_spoke:
        return []

    manifest = manifest_path or find_manifest_path(workspace_root=workspace_root)
    should_discover = is_ai_agent_spoke(
        plan.affected_spoke, manifest
    ) or bug_plan_mentions_prompts(plan)
    if not should_discover:
        return []

    discovered = discover_prompts_for_bug_spoke(
        spoke=plan.affected_spoke,
        workspace_root=workspace_root,
        manifest=manifest,
    )
    if discovered:
        plan.prompts = list(discovered)

    return plan.prompts

def find_matching_spoke_child_dir(
    workspace_root: Path,
    clean_spoke: str,
) -> Path | None:
    """Procura nos subdiretórios de `workspace_root` um spoke correspondente.

    Args:
        workspace_root: Diretório raiz do workspace.
        clean_spoke: Nome normalizado do spoke em minúsculas.

    Returns:
        Path do subdiretório correspondente ou None.
    """
    if not workspace_root.is_dir():
        return None
    for child in workspace_root.iterdir():
        if not child.is_dir():
            continue
        child_lower = child.name.lower()
        if child_lower == clean_spoke or (
            clean_spoke == "spec-hub" and child_lower.endswith("-spec-hub")
        ):
            return child
    return None

def resolve_spoke_directory(
    affected_spoke: str,
    workspace_root: Path = Path("."),
) -> Path:
    """Resolve o diretório do spoke impactado pelo defeito.

    Args:
        affected_spoke: Nome do spoke/repositório indicado no BugPlan.
        workspace_root: Raiz do diretório de execução atual.

    Returns:
        Path absoluto ou relativo do diretório onde o teste e fix serão aplicados.
    """
    raw_spoke = re.sub(r"\s*\(.*?\)", "", affected_spoke).strip()
    clean_spoke = raw_spoke.split("/")[-1].strip().lower()
    if clean_spoke in ("", "unknown", "none", "null"):
        return workspace_root

    if workspace_root.resolve().name.lower() == clean_spoke:
        return workspace_root

    direct_candidate = workspace_root / clean_spoke
    if direct_candidate.is_dir():
        return direct_candidate

    child_match = find_matching_spoke_child_dir(workspace_root, clean_spoke)
    return child_match if child_match is not None else workspace_root
