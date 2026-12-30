"""Marcador `.harness/baseline.json` e checagens leves de baseline (REQ-QG-06)."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness_state.capability_manifest import is_restricted_repo, load_manifest
from harness_state.installer_assets import (
    discover_spec_hub_dir,
    get_catalog_root,
)


def detect_project_language(project_root: Path) -> str:
    """Detecta a linguagem principal do repositório a partir de manifestos."""
    if (project_root / "pyproject.toml").is_file() or (
        project_root / "setup.py"
    ).is_file():
        return "python"
    if (project_root / "go.mod").is_file():
        return "go"
    if (project_root / "package.json").is_file() or (
        project_root / "tsconfig.json"
    ).is_file():
        return "typescript"
    if (project_root / "manifest.yaml").is_file():
        return "hub"
    if (project_root / ".github" / "workflows").is_dir() or (
        project_root / "cloudbuild"
    ).is_dir():
        return "cicd"
    return "python"

__all__ = [
    "BASELINE_LANGUAGE_ALIASES",
    "BASELINE_MARKER_REL",
    "REQUIRED_LANG_SKILLS",
    "SUPPORTED_BASELINE_LANGUAGES",
    "BaselineComponentState",
    "RepoBaselineMarker",
    "compute_language_pack_fingerprint",
    "find_pending_baseline_repo_names",
    "has_complete_baseline_marker",
    "is_language_harness_installed",
    "load_repo_baseline_marker",
    "normalize_baseline_language",
    "parse_component_state",
    "write_repo_baseline_marker",
]

BASELINE_MARKER_REL = Path(".harness") / "baseline.json"
SUPPORTED_BASELINE_LANGUAGES: tuple[str, ...] = ("python", "go", "typescript")
BASELINE_LANGUAGE_ALIASES: dict[str, str] = {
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
}
REQUIRED_LANG_SKILLS: dict[str, tuple[str, ...]] = {
    "python": ("fluent-python", "python-style"),
    "go": ("go-idioms",),
    "typescript": ("ts-react",),
}


@dataclass(slots=True)
class BaselineComponentState:
    """Estado persistido de um pilar do baseline (`language_harness` ou `modularity`)."""

    applied: bool = False
    applied_at: str = ""
    verified_commit: str = ""
    pack_fingerprint: str = ""
    waves_completed: int = 0

    def __repr__(self) -> str:
        """Representação concisa do estado do pilar."""
        return (
            f"BaselineComponentState(applied={self.applied}, "
            f"commit={self.verified_commit!r})"
        )


@dataclass(slots=True)
class RepoBaselineMarker:
    """Conteúdo estruturado do arquivo `.harness/baseline.json`."""

    schema_version: str
    language: str
    language_harness: BaselineComponentState
    modularity: BaselineComponentState

    def __repr__(self) -> str:
        """Representação concisa do marcador de baseline."""
        return (
            f"RepoBaselineMarker(language={self.language!r}, "
            f"harness={self.language_harness.applied}, "
            f"modularity={self.modularity.applied})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Serializa o marcador para gravação em JSON."""
        return {
            "schema_version": self.schema_version,
            "language": self.language,
            "language_harness": {
                "applied": self.language_harness.applied,
                "pack_fingerprint": self.language_harness.pack_fingerprint,
                "applied_at": self.language_harness.applied_at,
                "verified_commit": self.language_harness.verified_commit,
            },
            "modularity": {
                "applied": self.modularity.applied,
                "applied_at": self.modularity.applied_at,
                "verified_commit": self.modularity.verified_commit,
                "waves_completed": self.modularity.waves_completed,
            },
        }


def normalize_baseline_language(raw: str | None) -> str:
    """Normaliza nome/alias da linguagem do repositório."""
    if not raw:
        return ""
    cleaned = raw.strip().lower()
    return BASELINE_LANGUAGE_ALIASES.get(cleaned, cleaned)


def compute_language_pack_fingerprint(language: str) -> str:
    """Calcula SHA-256 dos arquivos de regras/skills do Language Pack."""
    norm = normalize_baseline_language(language)
    catalog_root = get_catalog_root()
    hasher = hashlib.sha256()
    hasher.update(f"lang:{norm}\n".encode())
    for base_dir in (
        catalog_root / "languages" / norm,
        catalog_root / "skills" / norm,
    ):
        if not base_dir.is_dir():
            continue
        for item in sorted(base_dir.rglob("*")):
            if not item.is_file():
                continue
            hasher.update(item.relative_to(base_dir).as_posix().encode())
            hasher.update(item.read_bytes())
    return hasher.hexdigest()


def parse_component_state(raw: Any) -> BaselineComponentState:
    """Constrói `BaselineComponentState` a partir de dicionário JSON bruto."""
    if not isinstance(raw, dict):
        return BaselineComponentState()
    return BaselineComponentState(
        applied=bool(raw.get("applied", False)),
        applied_at=str(raw.get("applied_at") or ""),
        verified_commit=str(raw.get("verified_commit") or ""),
        pack_fingerprint=str(raw.get("pack_fingerprint") or ""),
        waves_completed=int(raw.get("waves_completed") or 0),
    )


def load_repo_baseline_marker(repo_dir: Path) -> RepoBaselineMarker | None:
    """Carrega `.harness/baseline.json` se existir e for JSON válido."""
    marker_path = repo_dir / BASELINE_MARKER_REL
    if not marker_path.is_file():
        return None
    try:
        raw = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return RepoBaselineMarker(
        schema_version=str(raw.get("schema_version") or "1.0"),
        language=str(raw.get("language") or ""),
        language_harness=parse_component_state(raw.get("language_harness")),
        modularity=parse_component_state(raw.get("modularity")),
    )


def write_repo_baseline_marker(repo_dir: Path, marker: RepoBaselineMarker) -> Path:
    """Grava `.harness/baseline.json` no repositório informado."""
    marker_path = repo_dir / BASELINE_MARKER_REL
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.write_text(
        json.dumps(marker.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return marker_path


def has_complete_baseline_marker(repo_dir: Path) -> bool:
    """Checagem rápida O(1) indicando se `.harness/baseline.json` está completo."""
    marker = load_repo_baseline_marker(repo_dir)
    if marker is None:
        return False
    return marker.language_harness.applied and marker.modularity.applied


def is_language_harness_installed(repo_dir: Path, language: str) -> bool:
    """Verifica se `justfile`, sensores e skills da linguagem existem no repo."""
    if not (repo_dir / "justfile").is_file():
        return False
    if not (repo_dir / ".harness" / "sensors" / "ast_sensor.py").is_file():
        return False
    required_skills = REQUIRED_LANG_SKILLS.get(language, ())
    skills_dir = repo_dir / ".claude" / "skills"
    return all(
        (skills_dir / skill_name / "SKILL.md").is_file()
        for skill_name in required_skills
    )


def find_pending_from_manifest(resolved_ws: Path, manifest_path: Path) -> list[str]:
    """Lista repos proprietários pendentes declarados em `manifest.yaml`."""
    manifest = load_manifest(manifest_path)
    pending: list[str] = []
    for repo_meta in manifest.repositories:
        if repo_meta.role == "hub" or is_restricted_repo(repo_meta):
            continue
        if normalize_baseline_language(repo_meta.language) not in SUPPORTED_BASELINE_LANGUAGES:
            continue
        repo_dir = resolved_ws / repo_meta.name
        if repo_dir.is_dir() and not has_complete_baseline_marker(repo_dir):
            pending.append(repo_meta.name)
    return sorted(pending)


def find_pending_from_subdirs(
    resolved_ws: Path, resolved_hub: Path | None
) -> list[str]:
    """Lista subdiretórios imediatos de código sem marcador de baseline completo."""
    if not resolved_ws.is_dir():
        return []
    pending: list[str] = []
    for child in sorted(resolved_ws.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if resolved_hub is not None and child.resolve() == resolved_hub:
            continue
        norm_lang = normalize_baseline_language(detect_project_language(child))
        if norm_lang not in SUPPORTED_BASELINE_LANGUAGES:
            continue
        if not has_complete_baseline_marker(child):
            pending.append(child.name)
    return sorted(pending)


def find_pending_baseline_repo_names(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
) -> list[str]:
    """Checagem rápida O(N repos) retornando repos proprietários sem marcador completo."""
    resolved_ws = workspace_root.resolve()
    resolved_hub = (
        spec_hub_dir.resolve()
        if spec_hub_dir is not None
        else discover_spec_hub_dir(resolved_ws)
    )
    manifest_path = (resolved_hub / "manifest.yaml") if resolved_hub else None
    if manifest_path is not None and manifest_path.is_file():
        return find_pending_from_manifest(resolved_ws, manifest_path)
    return find_pending_from_subdirs(resolved_ws, resolved_hub)
