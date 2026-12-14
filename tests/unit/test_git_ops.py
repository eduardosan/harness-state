"""Testes unitários para operações Git e suporte a repositórios locais/não-GitHub."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_state.git_ops import (
    auto_commit_pending_task_changes,
    ensure_task_issue,
    is_github_repo,
    publish_task_pr,
)


def test_is_github_repo_returns_true_for_github_remote(tmp_path: Path) -> None:
    """Business Rule: is_github_repo deve retornar True quando origin aponta para github.com."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "git@github.com:eduardosan/harness-slack-bot.git\n"

    with patch("subprocess.run", return_value=mock_proc) as mock_run:
        result = is_github_repo(tmp_path)
        assert result is True
        mock_run.assert_called_once_with(
            ["git", "remote", "get-url", "origin"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )


def test_is_github_repo_returns_false_for_internal_git_server(tmp_path: Path) -> None:
    """Business Rule: is_github_repo deve retornar False para servidores Git internos como git.internal.example.com."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "git+ssh://git@git.internal.example.com/trab/ansible-hetzner-new.git/\n"

    with patch("subprocess.run", return_value=mock_proc):
        result = is_github_repo(tmp_path)
        assert result is False


def test_is_github_repo_returns_false_when_no_git_dir(tmp_path: Path) -> None:
    """Business Rule: is_github_repo deve retornar False se o diretório não tiver .git."""
    result = is_github_repo(tmp_path)
    assert result is False


def test_is_github_repo_returns_true_when_no_remote_but_slug_has_owner(
    tmp_path: Path,
) -> None:
    """Business Rule: is_github_repo deve retornar True quando sem remote mas com slug owner/repo (ambiente de teste)."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    mock_proc = MagicMock()
    mock_proc.returncode = 128
    mock_proc.stdout = ""

    with patch("subprocess.run", return_value=mock_proc):
        result = is_github_repo(tmp_path, repo_slug="paralax-ia/paralax-evo-crm")
        assert result is True


def test_is_github_repo_returns_false_when_no_remote_and_slug_has_no_owner(
    tmp_path: Path,
) -> None:
    """Business Rule: is_github_repo deve retornar False quando sem remote e sem owner no slug (ex: infra local)."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    mock_proc = MagicMock()
    mock_proc.returncode = 128
    mock_proc.stdout = ""

    with patch("subprocess.run", return_value=mock_proc):
        result = is_github_repo(tmp_path, repo_slug="ansible-hetzner-new")
        assert result is False


def test_is_github_repo_prioritizes_non_github_remote_over_slug(tmp_path: Path) -> None:
    """Business Rule: is_github_repo deve retornar False se origin apontar para host privado mesmo com slug."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "git+ssh://git@git.internal.example.com/trab/custom.git\n"

    with patch("subprocess.run", return_value=mock_proc):
        result = is_github_repo(tmp_path, repo_slug="custom-org/custom-repo")
        assert result is False


def test_ensure_task_issue_skips_gh_for_non_github_repo(tmp_path: Path) -> None:
    """Business Rule: ensure_task_issue não deve invocar gh para repositórios fora do GitHub."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    with (
        patch("harness_state.git_ops.is_github_repo", return_value=False),
        patch("subprocess.run") as mock_run,
    ):
        num, url = ensure_task_issue(
            repo_dir=tmp_path,
            spec_id="SPEC-014",
            task_id="task-2",
            task_title="Infra Ansible",
        )
        assert num is None
        assert url is None
        mock_run.assert_not_called()


def test_publish_task_pr_skips_pr_creation_for_non_github_repo(tmp_path: Path) -> None:
    """Business Rule: publish_task_pr deve fazer push mas não criar PR via gh em repositório não-GitHub."""
    fake_git = tmp_path / ".git"
    fake_git.mkdir()

    push_proc = MagicMock()
    push_proc.returncode = 0
    push_proc.stdout = ""

    with (
        patch("harness_state.git_ops.is_github_repo", return_value=False),
        patch("subprocess.run", return_value=push_proc) as mock_run,
    ):
        pr_num, pr_url, msg = publish_task_pr(
            repo_dir=tmp_path,
            spec_id="SPEC-014",
            branch_name="agent/harness-spec-014-ansible-hetzner-new",
            spec_title="Infra Ansible",
        )
        assert pr_num is None
        assert pr_url is None
        assert "sem host GitHub" in msg
        mock_run.assert_called_once_with(
            ["git", "push", "-u", "origin", "agent/harness-spec-014-ansible-hetzner-new"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )


def init_temp_git_repo(repo_dir: Path, branch: str = "agent/spec-024-common") -> None:
    """Inicializa repositório Git temporário com commit inicial em main e checkout opcional."""
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=repo_dir, check=True, capture_output=True)
    if branch != "main":
        subprocess.run(["git", "checkout", "-b", branch], cwd=repo_dir, check=True, capture_output=True)


def test_auto_commit_pending_task_changes_commits_dirty_feature_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: auto_commit_pending_task_changes faz stage e commit em feature branch suja."""
    init_temp_git_repo(tmp_path, branch="agent/spec-024-common")
    (tmp_path / "feature.py").write_text("TTL_DAYS = 30\n", encoding="utf-8")

    committed, msg = auto_commit_pending_task_changes(
        repo_dir=tmp_path, spec_id="SPEC-024", spec_title="TTL 30 dias"
    )

    assert committed is True
    assert "commit" in msg.lower()
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert status.stdout.strip() == ""
    log_out = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[SPEC-024]" in log_out.stdout


def test_auto_commit_pending_task_changes_refuses_main_branch(tmp_path: Path) -> None:
    """Business Rule: auto_commit_pending_task_changes recusa commit automático na branch main."""
    init_temp_git_repo(tmp_path, branch="main")
    (tmp_path / "dirty.py").write_text("x = 1\n", encoding="utf-8")

    committed, msg = auto_commit_pending_task_changes(
        repo_dir=tmp_path, spec_id="SPEC-024", spec_title="TTL 30 dias"
    )

    assert committed is False
    assert "main" in msg.lower()

