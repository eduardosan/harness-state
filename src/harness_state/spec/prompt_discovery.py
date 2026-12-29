"""Descoberta e enriquecimento canônico de prompts em repositórios-alvo."""

import re
from pathlib import Path
from typing import Any

from harness_state.sensors.prompt_sensor import discover_prompts_in_repository

__all__ = [
    "discover_prompts_for_single_repo",
    "discover_target_repo_prompts",
    "enrich_declared_prompts",
    "find_matching_suffix_prompt",
    "find_relative_prompt_file",
    "locate_repo_dir",
    "match_canonical_prompt",
    "match_repo_prompt_file",
    "resolve_canonical_prompt_for_item",
    "should_discover_repo_prompts",
]


def locate_repo_dir(
    repo_name: str,
    workspace_root: Path,
    manifest_path: Path | None = None,
) -> Path | None:
    """Localiza o diretório físico de um repositório no workspace.

    Args:
        repo_name: Identificador do repositório (ex: 'customer-support-vehicles').
        workspace_root: Diretório raiz do workspace.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        Path para o repositório ou None se não encontrado.
    """
    short_name = repo_name.split("/")[-1]
    candidates = [
        workspace_root / short_name,
        workspace_root / repo_name,
        workspace_root.parent / short_name,
    ]
    if manifest_path is not None and manifest_path.parent.is_dir():
        candidates.append(manifest_path.parent / short_name)
        candidates.append(manifest_path.parent.parent / short_name)

    for cand in candidates:
        if cand.is_dir():
            return cand
    return None

def find_relative_prompt_file(repo_dir: Path) -> str:
    """Localiza o arquivo principal de prompt relativo à raiz do repositório.

    Args:
        repo_dir: Diretório raiz do repositório.

    Returns:
        Caminho relativo do arquivo de prompt encontrado ou 'prompts.py'.
    """
    for py_file in repo_dir.rglob("prompts.py"):
        rel = py_file.relative_to(repo_dir)
        parts = rel.parts
        if any(p in {".git", ".venv", "__pycache__", "tests"} for p in parts):
            continue
        return str(rel)
    return "prompts.py"

def match_repo_prompt_file(
    target_repos: list[Any],
    workspace_root: Path,
    manifest_path: Path | None,
) -> tuple[str, str]:
    """Localiza o primeiro repo alvo e o caminho relativo do arquivo de prompts.

    Args:
        target_repos: Lista de repositórios alvos do frontmatter.
        workspace_root: Diretório raiz do workspace.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        Tupla com (nome_do_repositorio, caminho_relativo_do_arquivo).
    """
    for item in target_repos:
        repo_name = item.get("repo", "") if isinstance(item, dict) else str(item)
        repo_dir = locate_repo_dir(repo_name, workspace_root, manifest_path)
        if repo_dir:
            return repo_name, find_relative_prompt_file(repo_dir)
    return "", "prompts.py"

def find_matching_suffix_prompt(
    decl_suffix: str,
    discovered: list[str],
) -> str | None:
    """Busca em discovered um prompt cujo sufixo coincida com o declarado."""
    for disc in discovered:
        disc_suffix = disc.split("/", 1)[1] if "/" in disc else disc
        if disc_suffix == decl_suffix:
            return disc
    return None

def match_canonical_prompt(
    declared_name: str,
    discovered: list[str],
    clean_short: str,
) -> str | None:
    """Encontra o nome canônico descoberto correspondente ao declarado.

    Args:
        declared_name: Nome do prompt declarado na especificação.
        discovered: Lista de prompts descobertos no repositório.
        clean_short: Nome curto do repositório normalizado.

    Returns:
        Nome canônico encontrado ou None.
    """
    if not discovered:
        return None
    if declared_name in discovered:
        return declared_name

    norm_decl = declared_name.replace("-", "_")
    for disc in discovered:
        if disc.replace("-", "_") == norm_decl:
            return disc

    if "/" in declared_name:
        decl_suffix = declared_name.split("/", 1)[1]
        suffix_match = find_matching_suffix_prompt(decl_suffix, discovered)
        return suffix_match or declared_name

    suffix_match = find_matching_suffix_prompt(declared_name, discovered)
    if suffix_match:
        return suffix_match

    if len(discovered) == 1:
        return discovered[0]

    return None

def resolve_canonical_prompt_for_item(
    item: dict[str, Any],
    workspace_root: Path,
    manifest_path: Path | None,
) -> tuple[dict[str, Any], bool]:
    """Ajusta o nome do prompt declarado se houver divergência com o descoberto.

    Args:
        item: Dicionário descritor do prompt.
        workspace_root: Raiz do workspace.
        manifest_path: Caminho do manifest.yaml opcional.

    Returns:
        Tupla com o item e flag indicando se houve alteração.
    """
    declared_name = str(item.get("name", ""))
    matched_repo = str(item.get("target_repo", ""))
    if not declared_name or not matched_repo:
        return item, False

    target_dir = locate_repo_dir(matched_repo, workspace_root, manifest_path)
    if not target_dir or not target_dir.is_dir():
        return item, False

    discovered = discover_prompts_in_repository(target_dir)
    clean_short = matched_repo.split("/")[-1].replace("-", "_")
    canonical = match_canonical_prompt(declared_name, discovered, clean_short)
    if canonical and canonical != declared_name:
        item["name"] = canonical
        return item, True

    return item, False

def enrich_declared_prompts(
    raw_prompts: list[Any],
    target_repos: list[Any],
    workspace_root: Path,
    manifest_path: Path | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Enriquece prompts do frontmatter que possam estar apenas como strings.

    Args:
        raw_prompts: Lista de prompts brutos extraídos do frontmatter.
        target_repos: Repositórios alvos declarados na especificação.
        workspace_root: Raiz do workspace.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        Tupla com a lista de prompts enriquecidos e a flag de needs_update.
    """
    enriched: list[dict[str, Any]] = []
    needs_update = False
    for item in raw_prompts:
        if isinstance(item, dict) and item.get("name"):
            item_resolved, updated = resolve_canonical_prompt_for_item(
                item, workspace_root, manifest_path
            )
            if updated:
                needs_update = True
            enriched.append(item_resolved)
            continue
        if not isinstance(item, str) or not item.strip():
            continue
        prompt_name = item.strip()
        matched_repo, prompt_file = match_repo_prompt_file(
            target_repos, workspace_root, manifest_path
        )
        enriched.append(
            {
                "name": prompt_name,
                "target_repo": matched_repo,
                "file": prompt_file,
                "symbol": "INSTRUCTION",
                "description": f"Instrução governada de prompt '{prompt_name}'",
            }
        )
        needs_update = True
    return enriched, needs_update

def should_discover_repo_prompts(repo_item: Any, body_text: str) -> bool:
    """Verifica se um repositório alvo deve passar por autodescoberta de prompts.

    Args:
        repo_item: Dicionário ou string do repositório no frontmatter.
        body_text: Texto do corpo da especificação técnica.

    Returns:
        True se o papel for 'ai-agent' ou o corpo da spec mencionar prompts/instrução.
    """
    role = repo_item.get("role", "") if isinstance(repo_item, dict) else ""
    if role == "ai-agent":
        return True
    return bool(
        re.search(r"\bprompts?\.py\b", body_text, re.IGNORECASE)
        or re.search(r"\binstruction\b", body_text, re.IGNORECASE)
        or re.search(r"\blangfuse\b", body_text, re.IGNORECASE)
    )

def discover_prompts_for_single_repo(
    repo_name: str,
    workspace_root: Path,
    manifest_path: Path | None,
) -> list[dict[str, Any]]:
    """Descobre e estrutura metadados de prompts para um único repositório.

    Args:
        repo_name: Nome do repositório alvo.
        workspace_root: Raiz do workspace.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        Lista de dicionários de prompts descobertos.
    """
    repo_dir = locate_repo_dir(repo_name, workspace_root, manifest_path)
    if not repo_dir or not repo_dir.is_dir():
        return []
    names = discover_prompts_in_repository(repo_dir)
    rel_file = find_relative_prompt_file(repo_dir)
    prompts: list[dict[str, Any]] = []
    for name in names:
        prompts.append(
            {
                "name": name,
                "target_repo": repo_name,
                "file": rel_file,
                "symbol": "INSTRUCTION",
                "description": f"Instruções governadas de prompt para {repo_name}",
            }
        )
    return prompts

def discover_target_repo_prompts(
    target_repos: list[Any],
    body_text: str,
    workspace_root: Path,
    manifest_path: Path | None,
) -> list[dict[str, Any]]:
    """Descobre prompts em repositórios alvos caso a spec não os declare explicitamente.

    Args:
        target_repos: Lista de repositórios alvos da especificação.
        body_text: Corpo textual da especificação técnica.
        workspace_root: Raiz do workspace.
        manifest_path: Caminho opcional do manifest.yaml.

    Returns:
        Lista de dicionários de prompts descobertos.
    """
    discovered: list[dict[str, Any]] = []
    for item in target_repos:
        if not should_discover_repo_prompts(item, body_text):
            continue
        repo_name = item.get("repo", "") if isinstance(item, dict) else str(item)
        repo_prompts = discover_prompts_for_single_repo(
            repo_name=repo_name,
            workspace_root=workspace_root,
            manifest_path=manifest_path,
        )
        discovered.extend(repo_prompts)
    return discovered
