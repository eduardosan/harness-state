"""Sincronização Git segura de repositórios no workspace (REQ-AR-06)."""

import subprocess
from dataclasses import dataclass
from pathlib import Path

from harness_state.installer import discover_spec_hub_dir

__all__ = [
    "WorkspaceGitRepoResult",
    "discover_workspace_git_repos",
    "run_git_capture",
    "sync_single_git_repo_safe",
    "sync_workspace_git_repos",
]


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
