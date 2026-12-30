"""Sincronização canônica de contexto de workspace e pré-voo Git seguro (REQ-AR-06)."""

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.capabilities import load_manifest
from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK
from harness_state.installer import (
    build_spec_hub_rules_block,
    copy_skill_group,
    discover_spec_hub_dir,
    get_catalog_root,
    install_agent_guidelines,
    install_claude_agents,
)
from harness_state.mcp_server import write_mcp_client_config

WORKSPACE_SYNC_MARKER_REL = Path(".harness") / "workspace-sync.json"
REQUIRED_WORKSPACE_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".claude/skills/workspace-sync/SKILL.md",
    ".claude/skills/hub-orchestration/SKILL.md",
    ".claude/agents/harness-coder.md",
)
MCP_CLIENT_FORMATS: tuple[tuple[str, str], ...] = (
    ("opencode", "opencode.json"),
    ("mcp-json", ".mcp.json"),
)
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


@dataclass(slots=True)
class WorkspaceGitRepoResult:
    """Resultado individual da sincronização Git segura de um repositório."""

    repo_name: str
    repo_path: Path
    action: str
    updated: bool
    message: str = ""

    def __repr__(self) -> str:
        """Representação concisa do resultado Git."""
        return (
            f"WorkspaceGitRepoResult(repo_name={self.repo_name!r}, "
            f"action={self.action!r}, updated={self.updated})"
        )


@dataclass(slots=True)
class WorkspaceSyncResult:
    """Relatório consolidado de `sync_workspace_context`."""

    workspace_root: Path
    spec_hub_dir: Path | None
    languages: list[str]
    fingerprint: str
    instructions_updated: bool
    installed_skills: list[str] = field(default_factory=list)
    updated_guidelines: list[str] = field(default_factory=list)
    mcp_configs: list[str] = field(default_factory=list)
    git_results: list[WorkspaceGitRepoResult] = field(default_factory=list)

    def __repr__(self) -> str:
        """Representação concisa do resultado de sincronização do workspace."""
        return (
            f"WorkspaceSyncResult(workspace_root={str(self.workspace_root)!r}, "
            f"languages={self.languages!r}, "
            f"instructions_updated={self.instructions_updated})"
        )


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


def hash_directory_into(hasher: Any, base_dir: Path, label: str) -> None:
    """Atualiza um hash SHA-256 com caminhos relativos e conteúdo de um diretório."""
    if not base_dir.is_dir():
        return
    hasher.update(f"dir:{label}\n".encode())
    for item in sorted(base_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(base_dir).as_posix()
        hasher.update(f"file:{rel}\n".encode())
        hasher.update(item.read_bytes())


def compute_workspace_catalog_fingerprint(
    languages: list[str],
    spec_hub_dir: Path | None = None,
    include_mcp_config: bool = True,
) -> str:
    """Calcula fingerprint SHA-256 determinístico do contexto de workspace.

    Args:
        languages: Linguagens selecionadas para instalação na raiz.
        spec_hub_dir: Diretório opcional do Spec Hub (inclui `SPEC-HUB-RULES`).
        include_mcp_config: Indica se configs MCP fazem parte do contrato.

    Returns:
        Digest hexadecimal SHA-256.
    """
    catalog_root = get_catalog_root()
    hasher = hashlib.sha256()
    hasher.update(SUPERPOWERS_GUIDELINES_BLOCK.encode("utf-8"))
    hasher.update(f"\nlanguages:{','.join(sorted(languages))}\n".encode())
    hasher.update(f"mcp:{include_mcp_config}\n".encode())

    if spec_hub_dir is not None:
        rules_block = build_spec_hub_rules_block(spec_hub_dir)
        hasher.update(f"rules:{rules_block}\n".encode())

    hash_directory_into(hasher, catalog_root / "skills" / "common", "skills/common")
    hash_directory_into(hasher, catalog_root / "skills" / "hub", "skills/hub")
    for lang in sorted(languages):
        hash_directory_into(
            hasher, catalog_root / "skills" / lang, f"skills/{lang}"
        )
    hash_directory_into(hasher, catalog_root / "agents", "agents")
    return hasher.hexdigest()


def load_workspace_sync_marker(workspace_root: Path) -> dict[str, Any] | None:
    """Lê o marcador `.harness/workspace-sync.json` quando existir e for JSON válido."""
    marker_path = workspace_root / WORKSPACE_SYNC_MARKER_REL
    if not marker_path.is_file():
        return None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def is_workspace_context_current(
    workspace_root: Path,
    fingerprint: str,
    include_mcp_config: bool = True,
    require_superpowers: bool = False,
) -> bool:
    """Verifica se o fingerprint gravado coincide e se os arquivos obrigatórios existem."""
    marker = load_workspace_sync_marker(workspace_root)
    if marker is None or marker.get("fingerprint") != fingerprint:
        return False
    for rel_path in REQUIRED_WORKSPACE_FILES:
        if not (workspace_root / rel_path).is_file():
            return False
    if include_mcp_config and marker.get("spec_hub_dir"):
        for _, filename in MCP_CLIENT_FORMATS:
            if not (workspace_root / filename).is_file():
                return False
    if require_superpowers:
        superpowers_skill = (
            workspace_root / ".claude" / "skills" / "using-superpowers" / "SKILL.md"
        )
        if not superpowers_skill.is_file():
            return False
    return True


def run_git_capture(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Executa um subcomando git não-interativo capturando stdout/stderr."""
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def sync_single_git_repo_safe(
    repo_dir: Path,
    branch: str = "main",
) -> WorkspaceGitRepoResult:
    """Atualiza repositório Git via `pull --ff-only` somente se estiver em `main` limpa.

    Repositórios em branch de trabalho ou com modificações locais recebem
    apenas `git fetch --prune` sem descartar estado.

    Args:
        repo_dir: Caminho do repositório Git local.
        branch: Branch principal esperada (padrão: `main`).

    Returns:
        Instância de `WorkspaceGitRepoResult`.
    """
    resolved = repo_dir.resolve()
    branch_proc = run_git_capture(resolved, ["branch", "--show-current"])
    current_branch = branch_proc.stdout.strip()
    if branch_proc.returncode != 0:
        return WorkspaceGitRepoResult(
            repo_name=resolved.name,
            repo_path=resolved,
            action="failed",
            updated=False,
            message=branch_proc.stderr.strip(),
        )

    fetch_proc = run_git_capture(resolved, ["fetch", "--prune", "origin"])
    if current_branch != branch:
        return WorkspaceGitRepoResult(
            repo_name=resolved.name,
            repo_path=resolved,
            action="skipped_branch",
            updated=False,
            message=(
                f"Mantida branch '{current_branch or 'detached'}' "
                f"(fetch rc={fetch_proc.returncode})."
            ),
        )

    status_proc = run_git_capture(resolved, ["status", "--porcelain"])
    if status_proc.stdout.strip():
        return WorkspaceGitRepoResult(
            repo_name=resolved.name,
            repo_path=resolved,
            action="skipped_dirty",
            updated=False,
            message="Working tree com alterações locais; pull ignorado.",
        )

    if fetch_proc.returncode != 0:
        return WorkspaceGitRepoResult(
            repo_name=resolved.name,
            repo_path=resolved,
            action="fetch_failed",
            updated=False,
            message=fetch_proc.stderr.strip(),
        )

    pull_proc = run_git_capture(resolved, ["pull", "--ff-only", "origin", branch])
    if pull_proc.returncode != 0:
        return WorkspaceGitRepoResult(
            repo_name=resolved.name,
            repo_path=resolved,
            action="pull_failed",
            updated=False,
            message=(pull_proc.stderr or pull_proc.stdout).strip(),
        )

    return WorkspaceGitRepoResult(
        repo_name=resolved.name,
        repo_path=resolved,
        action="pulled",
        updated=True,
        message=pull_proc.stdout.strip() or "Already up to date.",
    )


def discover_workspace_git_repos(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
) -> list[Path]:
    """Descobre repositórios Git locais do workspace com o `spec_hub_dir` primeiro."""
    root = workspace_root.resolve()
    candidates: list[Path] = []
    if spec_hub_dir is not None:
        candidates.append(spec_hub_dir.resolve())
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                candidates.append(child.resolve())

    unique: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        if path in seen or not (path / ".git").exists():
            continue
        seen.add(path)
        unique.append(path)
    return unique


def sync_workspace_git_repos(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
    branch: str = "main",
) -> list[WorkspaceGitRepoResult]:
    """Sincroniza de forma segura todos os repositórios Git do workspace.

    Args:
        workspace_root: Raiz do workspace local.
        spec_hub_dir: Diretório opcional do Spec Hub (atualizado primeiro).
        branch: Branch principal esperada (padrão: `main`).

    Returns:
        Lista de `WorkspaceGitRepoResult` na ordem processada.
    """
    resolved_hub = (
        spec_hub_dir.resolve()
        if spec_hub_dir is not None
        else discover_spec_hub_dir(workspace_root)
    )
    repos = discover_workspace_git_repos(workspace_root, spec_hub_dir=resolved_hub)
    return [sync_single_git_repo_safe(repo_path, branch=branch) for repo_path in repos]


def write_workspace_mcp_configs(workspace_root: Path, spec_hub_dir: Path) -> list[str]:
    """Provisiona `opencode.json` e `.mcp.json` na raiz do workspace."""
    exclude_from_git = (workspace_root / ".git").exists()
    written: list[str] = []
    for client_format, _ in MCP_CLIENT_FORMATS:
        cfg_path = write_mcp_client_config(
            target_dir=workspace_root,
            spec_hub_dir=spec_hub_dir,
            workspace_root=workspace_root,
            client_format=client_format,
            exclude_from_git=exclude_from_git,
        )
        written.append(str(cfg_path.relative_to(workspace_root)))
    return written


def write_workspace_sync_marker(
    workspace_root: Path,
    fingerprint: str,
    languages: list[str],
    spec_hub_dir: Path | None,
    include_mcp_config: bool,
) -> None:
    """Grava o marcador `.harness/workspace-sync.json` com metadados da última sincronização."""
    marker_path = workspace_root / WORKSPACE_SYNC_MARKER_REL
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "fingerprint": fingerprint,
        "languages": sorted(languages),
        "spec_hub_dir": str(spec_hub_dir) if spec_hub_dir is not None else "",
        "include_mcp_config": include_mcp_config,
    }
    marker_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def sync_workspace_context(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
    *,
    sync_git: bool = False,
    with_superpowers: bool = False,
    all_languages: bool = False,
    include_mcp_config: bool = True,
    force: bool = False,
) -> WorkspaceSyncResult:
    """Sincroniza instruções, skills multi-linguagem, agentes e configs MCP no workspace.

    Não cria arquivos de spoke (`justfile`, `.github/workflows/`, `specs/`,
    `.harness/sensors/`) na raiz do workspace.

    Args:
        workspace_root: Diretório raiz do workspace (ex.: `/srv/workspace/<projeto>`).
        spec_hub_dir: Diretório opcional do `<project>-spec-hub`.
        sync_git: Se True, executa `sync_workspace_git_repos` antes de calcular o fingerprint.
        with_superpowers: Se True, garante skills upstream do Superpowers quando ausentes ou `force=True`.
        all_languages: Se True, instala todas as linguagens disponíveis no catálogo.
        include_mcp_config: Se True e houver `spec_hub_dir`, gera `opencode.json` e `.mcp.json`.
        force: Se True, ignora cache de fingerprint e regrava todos os artefatos.

    Returns:
        Instância de `WorkspaceSyncResult`.
    """
    resolved_root = workspace_root.resolve()
    resolved_root.mkdir(parents=True, exist_ok=True)
    resolved_hub = (
        spec_hub_dir.resolve()
        if spec_hub_dir is not None
        else discover_spec_hub_dir(resolved_root)
    )

    git_results = (
        sync_workspace_git_repos(resolved_root, spec_hub_dir=resolved_hub)
        if sync_git
        else []
    )
    languages = resolve_workspace_languages(
        resolved_root,
        spec_hub_dir=resolved_hub,
        all_languages=all_languages,
    )
    fingerprint = compute_workspace_catalog_fingerprint(
        languages=languages,
        spec_hub_dir=resolved_hub,
        include_mcp_config=include_mcp_config,
    )

    if not force and is_workspace_context_current(
        resolved_root,
        fingerprint=fingerprint,
        include_mcp_config=include_mcp_config,
        require_superpowers=with_superpowers,
    ):
        return WorkspaceSyncResult(
            workspace_root=resolved_root,
            spec_hub_dir=resolved_hub,
            languages=languages,
            fingerprint=fingerprint,
            instructions_updated=False,
            git_results=git_results,
        )

    catalog_root = get_catalog_root()
    target_skills_dir = resolved_root / ".claude" / "skills"
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    installed_skills: list[str] = []
    installed_skills.extend(
        copy_skill_group(catalog_root / "skills" / "common", target_skills_dir, resolved_root)
    )
    installed_skills.extend(
        copy_skill_group(catalog_root / "skills" / "hub", target_skills_dir, resolved_root)
    )
    for lang in languages:
        installed_skills.extend(
            copy_skill_group(
                catalog_root / "skills" / lang, target_skills_dir, resolved_root
            )
        )
    installed_skills.extend(install_claude_agents(resolved_root))
    updated_guidelines = install_agent_guidelines(
        resolved_root, spec_hub_dir=resolved_hub
    )

    superpowers_skill = target_skills_dir / "using-superpowers" / "SKILL.md"
    if with_superpowers and (force or not superpowers_skill.is_file()):
        from harness_state.superpowers import install_superpowers_from_upstream

        installed_skills.extend(
            install_superpowers_from_upstream(project_root=resolved_root)
        )

    mcp_configs = (
        write_workspace_mcp_configs(resolved_root, resolved_hub)
        if include_mcp_config and resolved_hub is not None
        else []
    )
    write_workspace_sync_marker(
        workspace_root=resolved_root,
        fingerprint=fingerprint,
        languages=languages,
        spec_hub_dir=resolved_hub,
        include_mcp_config=include_mcp_config,
    )

    return WorkspaceSyncResult(
        workspace_root=resolved_root,
        spec_hub_dir=resolved_hub,
        languages=languages,
        fingerprint=fingerprint,
        instructions_updated=True,
        installed_skills=installed_skills,
        updated_guidelines=updated_guidelines,
        mcp_configs=mcp_configs,
        git_results=git_results,
    )
