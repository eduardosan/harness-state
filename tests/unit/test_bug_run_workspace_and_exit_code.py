"""Testes unitários de resolução de workspace e exit code de `harness bug/change run`."""

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from harness_state.cli import main


def create_minimal_git_repo(repo_dir: Path) -> None:
    """Inicializa um repositório git mínimo com commit inicial limpo."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
    )
    (repo_dir / "README.md").write_text("# spoke\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True)


def create_bug_workspace(tmp_path: Path, bug_id: str = "BUG-001") -> tuple[Path, Path]:
    """Cria workspace com spec-hub contendo `BUG-*.md` aprovado e spoke git."""
    hub_dir = tmp_path / "demo-spec-hub"
    active_dir = hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True)
    spoke_dir = tmp_path / "my-spoke"
    create_minimal_git_repo(spoke_dir)

    bug_file = active_dir / f"{bug_id}-demo.md"
    bug_file.write_text(
        "---\n"
        f"change_id: {bug_id}\n"
        "type: change\n"
        "change_type: bug\n"
        "bug_classification: type_a_violation\n"
        "status: APPROVED\n"
        "primary_capability: core\n"
        "prompts: []\n"
        "affected_capabilities:\n"
        "  - capability: core\n"
        "    role: upstream-contract\n"
        "    requirements:\n"
        "      - REQ-CORE-01\n"
        "execution_waves:\n"
        "  - wave: 1\n"
        "    repo: eduardosan/my-spoke\n"
        "    status: PENDING\n"
        "    depends_on: []\n"
        "---\n\n"
        f"# {bug_id}: Demo Bug\n",
        encoding="utf-8",
    )
    return hub_dir, spoke_dir


def create_change_workspace(
    tmp_path: Path, change_id: str = "CHG-001"
) -> tuple[Path, Path]:
    """Cria workspace com spec-hub contendo `CHG-*.md` aprovado e spoke git."""
    hub_dir = tmp_path / "demo-spec-hub"
    active_dir = hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True)
    spoke_dir = tmp_path / "my-spoke"
    create_minimal_git_repo(spoke_dir)

    chg_file = active_dir / f"{change_id}-demo.md"
    chg_file.write_text(
        "---\n"
        f"change_id: {change_id}\n"
        "type: change\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: core\n"
        "prompts: []\n"
        "affected_capabilities:\n"
        "  - capability: core\n"
        "    role: upstream-contract\n"
        "    requirements:\n"
        "      - REQ-CORE-01\n"
        "execution_waves:\n"
        "  - wave: 1\n"
        "    repo: eduardosan/my-spoke\n"
        "    status: PENDING\n"
        "    depends_on: []\n"
        "---\n\n"
        f"# {change_id}: Demo Change\n",
        encoding="utf-8",
    )
    return hub_dir, spoke_dir


class RecordingWaveRunner:
    """Stub top-level que captura argumentos passados para `run_change_wave`."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.captured: dict[str, Any] = {}

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        """Armazena kwargs recebidos e retorna o resultado configurado."""
        self.captured.update(kwargs)
        return self.result


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-001")
def test_bug_run_cmd_resolves_workspace_root_from_spec_hub_parent_when_run_from_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness bug run` sem `--repo-dir` deve resolver workspace_root como o pai do spec-hub."""
    hub_dir, _spoke_dir = create_bug_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    fake_runner = RecordingWaveRunner(
        {"change_id": "BUG-001", "wave": 1, "exit_code": 0, "blocked": False}
    )

    runner = CliRunner()
    with (
        patch("harness_state.cli_bug.run_change_wave", side_effect=fake_runner),
        patch("harness_state.cli_bug.sync_artifact_tracking_issue"),
        patch("harness_state.cli_bug.comment_artifact_tracking_issue"),
    ):
        res = runner.invoke(
            main,
            ["bug", "run", "BUG-001", "--spec-hub-dir", str(hub_dir)],
        )

    assert res.exit_code == 0, res.output
    assert fake_runner.captured["workspace_root"] == tmp_path.resolve()


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-001")
def test_bug_run_cmd_accepts_explicit_workspace_root_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness bug run` deve repassar `--workspace-root` explícito para `run_change_wave`."""
    hub_dir, _spoke_dir = create_bug_workspace(tmp_path)
    custom_ws = tmp_path / "custom-ws"
    custom_ws.mkdir()
    monkeypatch.chdir(tmp_path)
    fake_runner = RecordingWaveRunner(
        {"change_id": "BUG-001", "wave": 1, "exit_code": 0, "blocked": False}
    )

    runner = CliRunner()
    with (
        patch("harness_state.cli_bug.run_change_wave", side_effect=fake_runner),
        patch("harness_state.cli_bug.sync_artifact_tracking_issue"),
        patch("harness_state.cli_bug.comment_artifact_tracking_issue"),
    ):
        res = runner.invoke(
            main,
            [
                "bug",
                "run",
                "BUG-001",
                "--spec-hub-dir",
                str(hub_dir),
                "--workspace-root",
                str(custom_ws),
            ],
        )

    assert res.exit_code == 0, res.output
    assert fake_runner.captured["workspace_root"] == custom_ws.resolve()


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-001")
@pytest.mark.parametrize(
    ("wave_result", "expected_exit"),
    [
        (
            {
                "change_id": "BUG-001",
                "wave": 1,
                "exit_code": 1,
                "blocked": False,
                "output": "deliverable: spoke git não auditável",
            },
            1,
        ),
        (
            {
                "change_id": "BUG-001",
                "wave": 1,
                "blocked": True,
                "gate_waiting": "Gate 2 (Change Proposal em DRAFT)",
            },
            2,
        ),
    ],
)
def test_bug_run_cmd_exits_nonzero_when_wave_fails_or_blocks(
    tmp_path: Path,
    wave_result: dict[str, Any],
    expected_exit: int,
) -> None:
    """Business Rule: `harness bug run` deve sair com código não-zero quando a onda falhar ou bloquear, preservando JSON."""
    hub_dir, _spoke_dir = create_bug_workspace(tmp_path)
    runner = CliRunner()
    with (
        patch("harness_state.cli_bug.run_change_wave", return_value=wave_result),
        patch("harness_state.cli_bug.sync_artifact_tracking_issue"),
        patch("harness_state.cli_bug.comment_artifact_tracking_issue"),
    ):
        res = runner.invoke(
            main,
            ["bug", "run", "BUG-001", "--spec-hub-dir", str(hub_dir)],
        )

    assert res.exit_code == expected_exit
    payload = json.loads(res.output)
    assert payload["change_id"] == "BUG-001"


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
@pytest.mark.parametrize("subcommand", ["run", "continue"])
@pytest.mark.parametrize(
    ("wave_result", "expected_exit"),
    [
        ({"change_id": "CHG-001", "wave": 1, "exit_code": 1, "blocked": False}, 1),
        (
            {
                "change_id": "CHG-001",
                "wave": 1,
                "blocked": True,
                "gate_waiting": "Release Gate bloqueado",
            },
            2,
        ),
    ],
)
def test_change_run_and_continue_cmd_exit_nonzero_when_wave_fails_or_blocks(
    tmp_path: Path,
    subcommand: str,
    wave_result: dict[str, Any],
    expected_exit: int,
) -> None:
    """Business Rule: `harness change run/continue` devem sair com código não-zero quando a onda falhar ou bloquear."""
    hub_dir, _spoke_dir = create_change_workspace(tmp_path)
    target_patch = (
        "harness_state.cli_spec_hub.run_change_wave"
        if subcommand == "run"
        else "harness_state.cli_spec_hub.continue_change_proposal"
    )
    runner = CliRunner()
    with (
        patch(target_patch, return_value=wave_result),
        patch("harness_state.cli_spec_hub.comment_artifact_tracking_issue"),
    ):
        res = runner.invoke(
            main,
            ["change", subcommand, "CHG-001", "--spec-hub-dir", str(hub_dir)],
        )

    assert res.exit_code == expected_exit
    payload = json.loads(res.output)
    assert payload["change_id"] == "CHG-001"
