"""Resolução de raízes de pacote e dependências internas a partir do `pyproject.toml`."""

import re
import tomllib
from pathlib import Path
from typing import Any

PEP508_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+")


def normalize_dist_name(name: str) -> str:
    """Normaliza nome de distribuição Python conforme PEP 503 (minúsculas e hífens).

    Args:
        name: Nome bruto do pacote (ex.: `paralax_agents_common`).

    Returns:
        Nome normalizado (ex.: `paralax-agents-common`).
    """
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def load_pyproject_data(repo_dir: Path) -> dict[str, Any]:
    """Lê e parseia `pyproject.toml` de `repo_dir`, retornando `{}` se ausente ou inválido.

    Args:
        repo_dir: Diretório raiz do repositório.

    Returns:
        Dicionário com o conteúdo TOML ou `{}` quando não disponível.
    """
    pyproject_path = repo_dir / "pyproject.toml"
    if not pyproject_path.is_file():
        return {}
    try:
        parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def read_project_name(repo_dir: Path) -> str:
    """Retorna `[project].name` do `pyproject.toml`, ou string vazia se ausente.

    Args:
        repo_dir: Diretório raiz do repositório Python.

    Returns:
        Nome declarado em `[project].name` ou `""`.
    """
    data = load_pyproject_data(repo_dir)
    project = data.get("project")
    if not isinstance(project, dict):
        return ""
    return str(project.get("name") or "").strip()


def normalize_existing_roots(repo_dir: Path, candidates: list[str]) -> list[str]:
    """Normaliza raízes relativas POSIX, deduplica e filtra apenas diretórios existentes."""
    roots: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        cleaned = raw.replace("\\", "/").strip().lstrip("./").rstrip("/")
        if not cleaned or cleaned == ".":
            continue
        if cleaned in seen:
            continue
        if (repo_dir / cleaned).is_dir():
            seen.add(cleaned)
            roots.append(cleaned)
    return roots


def extract_hatch_packages(tool: dict[str, Any]) -> list[str]:
    """Extrai `[tool.hatch.build.targets.wheel].packages`."""
    hatch = tool.get("hatch")
    if not isinstance(hatch, dict):
        return []
    build = hatch.get("build")
    if not isinstance(build, dict):
        return []
    targets = build.get("targets")
    if not isinstance(targets, dict):
        return []
    wheel = targets.get("wheel")
    if not isinstance(wheel, dict):
        return []
    packages = wheel.get("packages")
    if not isinstance(packages, list):
        return []
    return [str(item) for item in packages if str(item).strip()]


def extract_setuptools_packages(tool: dict[str, Any]) -> list[str]:
    """Extrai `[tool.setuptools].packages` (lista de nomes pontuados)."""
    setuptools_cfg = tool.get("setuptools")
    if not isinstance(setuptools_cfg, dict):
        return []
    packages = setuptools_cfg.get("packages")
    if not isinstance(packages, list):
        return []
    return [str(item).replace(".", "/") for item in packages if str(item).strip()]


def extract_setuptools_find_where(tool: dict[str, Any]) -> list[str]:
    """Extrai `[tool.setuptools.packages.find].where`."""
    setuptools_cfg = tool.get("setuptools")
    if not isinstance(setuptools_cfg, dict):
        return []
    packages = setuptools_cfg.get("packages")
    if not isinstance(packages, dict):
        return []
    find_cfg = packages.get("find")
    if not isinstance(find_cfg, dict):
        return []
    where = find_cfg.get("where")
    if not isinstance(where, list):
        return []
    return [str(item) for item in where if str(item).strip()]


def extract_poetry_packages(tool: dict[str, Any]) -> list[str]:
    """Extrai raízes `from/include` de `[tool.poetry].packages`."""
    poetry = tool.get("poetry")
    if not isinstance(poetry, dict):
        return []
    packages = poetry.get("packages")
    if not isinstance(packages, list):
        return []
    result: list[str] = []
    for entry in packages:
        if not isinstance(entry, dict):
            continue
        include = str(entry.get("include") or "").replace(".", "/").strip("/")
        base_from = str(entry.get("from") or "").replace("\\", "/").strip("/")
        if include and base_from:
            result.append(f"{base_from}/{include}")
        elif include:
            result.append(include)
    return result


def resolve_python_package_roots(repo_dir: Path) -> list[str]:
    """Resolve as raízes de código Python de um repositório a partir do `pyproject.toml`.

    Ordem de precedência (a primeira fonte que produzir diretórios existentes vence):
    1. `[tool.hatch.build.targets.wheel].packages`
    2. `[tool.setuptools].packages`
    3. `[tool.setuptools.packages.find].where`
    4. `[tool.poetry].packages`
    5. diretório `src`
    6. `[project].name` normalizado (`-` → `_`)
    7. `[]`

    Args:
        repo_dir: Diretório raiz do repositório Python.

    Returns:
        Lista deduplicada de caminhos relativos POSIX sem barra final.
    """
    data = load_pyproject_data(repo_dir)
    tool = data.get("tool")
    tool_dict = tool if isinstance(tool, dict) else {}

    extractors = (
        extract_hatch_packages,
        extract_setuptools_packages,
        extract_setuptools_find_where,
        extract_poetry_packages,
    )
    for extractor in extractors:
        roots = normalize_existing_roots(repo_dir, extractor(tool_dict))
        if roots:
            return roots

    src_roots = normalize_existing_roots(repo_dir, ["src"])
    if src_roots:
        return src_roots

    project_name = read_project_name(repo_dir)
    if project_name:
        pkg_dir = project_name.replace("-", "_").replace(".", "_")
        return normalize_existing_roots(repo_dir, [pkg_dir])

    return []


def resolve_internal_dependencies(
    repo_dir: Path,
    dist_to_repo: dict[str, str],
) -> list[str]:
    """Resolve dependências internas declaradas em `[project].dependencies`.

    Extrai o nome PEP 508 de cada dependência, normaliza para minúsculas com
    hífens e mapeia para o nome do repositório via `dist_to_repo`.

    Args:
        repo_dir: Diretório raiz do repositório Python.
        dist_to_repo: Mapa de nome de distribuição normalizado para nome do repo.

    Returns:
        Lista deduplicada de nomes de repositórios internos encontrados.
    """
    data = load_pyproject_data(repo_dir)
    project = data.get("project")
    if not isinstance(project, dict):
        return []
    raw_deps = project.get("dependencies")
    if not isinstance(raw_deps, list):
        return []

    normalized_map = {
        normalize_dist_name(dist_name): repo_name
        for dist_name, repo_name in dist_to_repo.items()
        if dist_name.strip() and repo_name.strip()
    }
    resolved: list[str] = []
    seen: set[str] = set()
    for dep in raw_deps:
        if not isinstance(dep, str):
            continue
        match = PEP508_NAME_RE.match(dep.strip())
        if match is None:
            continue
        dist_key = normalize_dist_name(match.group(0))
        target_repo = normalized_map.get(dist_key)
        if target_repo and target_repo not in seen:
            seen.add(target_repo)
            resolved.append(target_repo)
    return resolved
