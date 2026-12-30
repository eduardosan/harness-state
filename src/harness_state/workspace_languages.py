"""Resolução e detecção automática de linguagens de um workspace (REQ-AR-06)."""

from pathlib import Path

from harness_state.capabilities import load_manifest
from harness_state.installer import discover_spec_hub_dir, get_catalog_root

__all__ = [
    "LANGUAGE_ALIASES",
    "collect_manifest_languages",
    "detect_single_dir_languages",
    "detect_subdir_languages",
    "list_catalog_skill_languages",
    "normalize_workspace_language",
    "resolve_workspace_languages",
]

LANGUAGE_ALIASES: dict[str, str] = {
    "py": "python",
    "python": "python",
    "python3": "python",
    "go": "go",
    "golang": "go",
    "ts": "typescript",
    "tsx": "typescript",
    "js": "typescript",
    "jsx": "typescript",
    "javascript": "typescript",
    "typescript": "typescript",
    "node": "typescript",
    "cicd": "cicd",
    "yaml": "cicd",
    "yml": "cicd",
    "gha": "cicd",
    "github-actions": "cicd",
}


def list_catalog_skill_languages() -> list[str]:
    """Lista todas as linguagens disponíveis em `catalog/skills/` (exceto common/hub)."""
    skills_root = get_catalog_root() / "skills"
    if not skills_root.is_dir():
        return []
    return sorted(
        child.name
        for child in skills_root.iterdir()
        if child.is_dir() and child.name not in ("common", "hub")
    )


def normalize_workspace_language(raw: str) -> str | None:
    """Normaliza nome/alias de linguagem para uma pasta existente em `catalog/skills/`."""
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    mapped = LANGUAGE_ALIASES.get(cleaned)
    if mapped is not None and mapped in list_catalog_skill_languages():
        return mapped
    return None


def detect_single_dir_languages(directory: Path) -> set[str]:
    """Identifica linguagens presentes em um único subdiretório."""
    detected: set[str] = set()
    if (directory / "pyproject.toml").is_file() or (directory / "setup.py").is_file():
        detected.add("python")
    if (directory / "go.mod").is_file():
        detected.add("go")
    if (directory / "package.json").is_file() or (directory / "tsconfig.json").is_file():
        detected.add("typescript")
    if (directory / ".github" / "workflows").is_dir() or (directory / "cloudbuild").is_dir():
        detected.add("cicd")
    return detected


def detect_subdir_languages(workspace_root: Path) -> set[str]:
    """Detecta linguagens inspecionando apenas subdiretórios imediatos do workspace."""
    detected: set[str] = set()
    if not workspace_root.is_dir():
        return detected
    for child in sorted(workspace_root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        detected.update(detect_single_dir_languages(child))
    return detected


def collect_manifest_languages(spec_hub_dir: Path | None) -> set[str]:
    """Coleta linguagens declaradas nos repositórios de `manifest.yaml`."""
    if spec_hub_dir is None:
        return set()
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return set()
    manifest = load_manifest(manifest_path)
    detected: set[str] = set()
    for repo_meta in manifest.repositories:
        normalized = normalize_workspace_language(repo_meta.language)
        if normalized is not None:
            detected.add(normalized)
    return detected


def resolve_workspace_languages(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
    all_languages: bool = False,
) -> list[str]:
    """Resolve as linguagens cujas skills devem ser instaladas na raiz do workspace.

    Combina linguagens de `manifest.yaml` e subdiretórios imediatos do
    workspace; caso nenhuma seja encontrada ou `all_languages=True`, retorna
    todas as linguagens disponíveis no catálogo.

    Args:
        workspace_root: Raiz do workspace.
        spec_hub_dir: Diretório opcional do Spec Hub.
        all_languages: Se True, retorna todas as linguagens do catálogo.

    Returns:
        Lista ordenada de identificadores de linguagem.
    """
    available = list_catalog_skill_languages()
    if all_languages:
        return available

    resolved_hub = (
        spec_hub_dir.resolve()
        if spec_hub_dir is not None
        else discover_spec_hub_dir(workspace_root)
    )
    detected = detect_subdir_languages(workspace_root.resolve())
    detected.update(collect_manifest_languages(resolved_hub))
    filtered = sorted(lang for lang in detected if lang in available)
    return filtered or available
