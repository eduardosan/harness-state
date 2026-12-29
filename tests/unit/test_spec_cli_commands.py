"""Testes unitários dos comandos standalone `harness spec start/run/continue/finish`."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from harness_state.agents import DetectedAgent
from harness_state.cli import main
from harness_state.models import TaskState
from harness_state.orchestrator import PipelineStepOutcome


def make_fake_agent(agent_id: str = "pydantic-coder") -> DetectedAgent:
    """Cria um agente fictício para testes da CLI `harness spec run`.

    Args:
        agent_id: Identificador do agente simulado.

    Returns:
        Instância de `DetectedAgent`.
    """
    return DetectedAgent(
        id=agent_id,
        name="Pydantic Coder",
        binary_path="/usr/bin/python3",
        description="Runtime interno de teste",
        default_model="default-model",
    )


@pytest.mark.spec("REQ-AR-01")
@pytest.mark.bug("deploy-slackbot-spec-run")
def test_spec_run_help_exits_zero_standalone() -> None:
    """Business Rule: `harness spec start/run/continue/finish --help` funcionam standalone sem plugin do flywheel."""
    runner = CliRunner()
    for subcommand in ("start", "run", "continue", "finish"):
        result = runner.invoke(main, ["spec", subcommand, "--help"])
        assert result.exit_code == 0, (
            f"harness spec {subcommand} --help falhou: {result.output}"
        )

    run_help = runner.invoke(main, ["spec", "run", "--help"]).output
    for option in ("--manifest", "--path", "--config", "--ci", "--agent", "--model"):
        assert option in run_help, f"Opção {option} ausente em `harness spec run --help`."


@pytest.mark.spec("REQ-AR-01")
def test_spec_start_creates_draft_file_in_target_dir(tmp_path: Path) -> None:
    """Business Rule: `harness spec start` cria rascunho `SPEC-*.md` em status DRAFT no diretório informado."""
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["spec", "start", "Nova feature standalone", "--dir", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    created_files = sorted(tmp_path.glob("SPEC-*.md"))
    assert len(created_files) == 1
    content = created_files[0].read_text(encoding="utf-8")
    assert "DRAFT" in content


@pytest.mark.spec("REQ-AR-01")
def test_spec_run_invokes_orchestrator_run_pipeline(tmp_path: Path) -> None:
    """Business Rule: `harness spec run` repassa `--ci`, `--agent`, `--model` e `closure_only=False` ao orquestrador."""
    spec_file = tmp_path / "SPEC-042.md"
    spec_file.write_text("# SPEC-042\n", encoding="utf-8")
    fake_run = AsyncMock(
        return_value=PipelineStepOutcome(
            spec_id="SPEC-042",
            active_task_id="T1",
            active_repo="eduardosan/harness-state",
            wave=1,
            task_status=TaskState.READY,
            all_waves_complete=False,
        )
    )

    runner = CliRunner()
    with (
        patch(
            "harness_state.cli.AgentDetector.detect_all",
            return_value=[make_fake_agent("pydantic-coder")],
        ),
        patch(
            "harness_state.cli.HarnessOrchestrator.run_pipeline",
            new=fake_run,
        ),
    ):
        result = runner.invoke(
            main,
            [
                "spec",
                "run",
                str(spec_file),
                "--path",
                str(tmp_path),
                "--ci",
                "--agent",
                "pydantic-coder",
                "--model",
                "agentic-qwen",
            ],
        )

    assert result.exit_code == 0, result.output
    captured = fake_run.call_args.kwargs
    assert captured["closure_only"] is False
    assert captured["ci_mode"] is True
    assert captured["spec_path"] == spec_file.resolve()
    assert captured["selected_agent"].default_model == "agentic-qwen"


@pytest.mark.spec("REQ-AR-01")
def test_spec_finish_invokes_orchestrator_with_closure_only(tmp_path: Path) -> None:
    """Business Rule: `harness spec finish` invoca `HarnessOrchestrator.run_pipeline` com `closure_only=True`."""
    spec_file = tmp_path / "SPEC-043.md"
    spec_file.write_text("# SPEC-043\n", encoding="utf-8")
    fake_run = AsyncMock(
        return_value=PipelineStepOutcome(
            spec_id="SPEC-043",
            active_task_id=None,
            active_repo=None,
            wave=1,
            task_status=TaskState.READY,
            all_waves_complete=True,
        )
    )

    runner = CliRunner()
    with (
        patch(
            "harness_state.cli.AgentDetector.detect_all",
            return_value=[make_fake_agent("pydantic-coder")],
        ),
        patch(
            "harness_state.cli.HarnessOrchestrator.run_pipeline",
            new=fake_run,
        ),
    ):
        result = runner.invoke(
            main,
            ["spec", "finish", str(spec_file), "--path", str(tmp_path), "--ci"],
        )

    assert result.exit_code == 0, result.output
    captured = fake_run.call_args.kwargs
    assert captured["closure_only"] is True
    assert captured["ci_mode"] is True


@pytest.mark.spec("REQ-AR-01")
def test_spec_continue_invokes_run_resume() -> None:
    """Business Rule: `harness spec continue <SPEC-ID>` delega para `run_resume`."""
    fake_resume = AsyncMock(return_value=None)

    runner = CliRunner()
    with patch("harness_state.cli.run_resume", new=fake_resume):
        result = runner.invoke(main, ["spec", "continue", "SPEC-042"])

    assert result.exit_code == 0, result.output
    fake_resume.assert_awaited_once_with(spec_id="SPEC-042")
