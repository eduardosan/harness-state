"""Testes unitários do Fail-First Proof (`Red → Green`) para features (`REQ-QG-01`, `REQ-AR-02`)."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from harness_state.models import SubTask
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.roles import AgentRole
from harness_state.sensors.fail_first import (
    resolve_pytest_command,
    verify_fail_first_green,
    verify_fail_first_red,
)


def write_marked_test(repo_dir: Path, req_id: str = "REQ-QG-01") -> Path:
    """Grava arquivo de teste mínimo anotado com `@pytest.mark.spec`."""
    tests_dir = repo_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_file = tests_dir / "test_feature.py"
    test_file.write_text(
        f"import pytest\n\n@pytest.mark.spec('{req_id}')\ndef test_feat() -> None:\n    assert False\n",
        encoding="utf-8",
    )
    return test_file


@pytest.mark.spec("REQ-QG-01")
def test_verify_fail_first_red_accepts_only_exit_1_with_marker(tmp_path: Path) -> None:
    """Business Rule: Prova Red exige marcador `@pytest.mark.spec` e falha de teste (exit 1)."""
    # Sem teste marcado -> exit 5
    missing_ok, missing_code, missing_out = verify_fail_first_red(
        tmp_path, ["REQ-QG-01"]
    )
    assert missing_ok is False
    assert missing_code == 5
    assert "REQ-QG-01" in missing_out

    write_marked_test(tmp_path, "REQ-QG-01")

    red_ok, red_code, _ = verify_fail_first_red(
        tmp_path, ["REQ-QG-01"], runner=lambda _cmd, cwd: (1, "1 failed")
    )
    assert red_ok is True
    assert red_code == 1

    # Exit 0 significa teste já passa -> não comprova Red
    already_green_ok, already_green_code, _ = verify_fail_first_red(
        tmp_path, ["REQ-QG-01"], runner=lambda _cmd, cwd: (0, "1 passed")
    )
    assert already_green_ok is False
    assert already_green_code == 0

    # Exit 2 indica erro de coleta/sintaxe -> não comprova Red
    syntax_err_ok, syntax_err_code, _ = verify_fail_first_red(
        tmp_path, ["REQ-QG-01"], runner=lambda _cmd, cwd: (2, "collection error")
    )
    assert syntax_err_ok is False
    assert syntax_err_code == 2


@pytest.mark.spec("REQ-QG-01")
def test_verify_fail_first_green_checks_exit_0(tmp_path: Path) -> None:
    """Business Rule: Prova Green aprova apenas quando pytest retorna exit 0."""
    write_marked_test(tmp_path, "REQ-QG-01")

    ok, code, _ = verify_fail_first_green(
        tmp_path, ["REQ-QG-01"], runner=lambda _cmd, cwd: (0, "1 passed")
    )
    assert ok is True
    assert code == 0

    fail_ok, fail_code, _ = verify_fail_first_green(
        tmp_path, ["REQ-QG-01"], runner=lambda _cmd, cwd: (1, "1 failed")
    )
    assert fail_ok is False
    assert fail_code == 1


class SequencedPytestStub:
    """Stub determinístico de pytest retornando exit 0 na 1ª chamada e exit 1 na 2ª."""

    def __init__(self, expected_cwd: Path) -> None:
        self.expected_cwd = expected_cwd
        self.calls = 0

    def __call__(self, _cmd: list[str], cwd: Path) -> tuple[int, str]:
        self.calls += 1
        assert cwd == self.expected_cwd
        if self.calls == 1:
            return (0, "1 passed")
        return (1, "1 failed")


class RecordingRoleStub:
    """Stub determinístico de executor de papéis multi-agente."""

    def __init__(self) -> None:
        self.roles_seen: list[AgentRole] = []

    def __call__(self, role: AgentRole, _brief: str, _dir: Path) -> str:
        self.roles_seen.append(role)
        return f"done:{role.value}"


@pytest.mark.spec("REQ-AR-02")
def test_pydantic_coder_enforce_fail_first_runs_red_retry_and_green(
    tmp_path: Path,
) -> None:
    """Business Rule: PydanticCoderRunner com enforce_fail_first aciona TEST_ENGINEER -> Red -> CODER -> Green."""
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir()
    write_marked_test(spoke_dir, "REQ-QG-01")

    change_path = tmp_path / "CHG-006-test.md"
    change_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-006\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: quality-gates\n"
        "affected_capabilities:\n"
        "- capability: quality-gates\n"
        "  role: upstream-contract\n"
        "  requirements:\n"
        "  - REQ-QG-01\n"
        "---\n\n# Feature\n",
        encoding="utf-8",
    )

    pytest_stub = SequencedPytestStub(expected_cwd=spoke_dir)
    role_stub = RecordingRoleStub()
    runner = PydanticCoderRunner(
        role_executor=role_stub,
        enforce_fail_first=True,
        pytest_runner=pytest_stub,
    )
    task = SubTask(id="CHG-006-W1", repo="org/spoke", wave=1, branch="change/chg-006")
    runner.execute_role_pipeline(task, change_path, spoke_dir)

    assert role_stub.roles_seen == [
        AgentRole.TEST_ENGINEER,
        AgentRole.TEST_ENGINEER,
        AgentRole.CODER,
        AgentRole.CODER,
        AgentRole.VERIFIER,
    ]
    assert pytest_stub.calls == 4


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_command_prefers_spoke_venv_then_uv_run(
    tmp_path: Path,
) -> None:
    """Business Rule: Resolve pytest via `.venv` do spoke, `uv run` ou fallback."""
    extra = ["-q", "-m", "spec", "tests/test_a.py"]

    venv_pytest = tmp_path / ".venv" / "bin" / "pytest"
    venv_pytest.parent.mkdir(parents=True)
    venv_pytest.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    venv_pytest.chmod(0o755)
    assert resolve_pytest_command(tmp_path, extra) == [str(venv_pytest), *extra]

    venv_pytest.unlink()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    with patch(
        "harness_state.sensors.fail_first.shutil.which",
        side_effect=lambda name: "/usr/bin/uv" if name == "uv" else None,
    ):
        assert resolve_pytest_command(tmp_path, extra, validate=False) == [
            "uv",
            "run",
            "pytest",
            *extra,
        ]

    (tmp_path / "pyproject.toml").unlink()
    with patch("harness_state.sensors.fail_first.shutil.which", return_value=None):
        assert resolve_pytest_command(tmp_path, extra, validate=False) == [
            sys.executable,
            "-m",
            "pytest",
            *extra,
        ]
