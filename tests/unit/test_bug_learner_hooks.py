"""Testes unitários para os hooks do Learner v2 no ciclo de bugs (REQ-BL-02)."""

import json
from datetime import datetime
from functools import partial
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state.bug import BugPlan, persist_bug_rca_and_freeze_waves
from harness_state.cli import main
from harness_state.models import BugClassification, EscapeStage
from harness_state.runtimes.llm_tiers import LLMTiersExhaustedError
from harness_state.spec.lifecycle import extract_yaml_frontmatter


def stub_plan_bug(
    plan: BugPlan,
    spec_hub_dir: Path,
    stack_or_log: str = "",
    *,
    bug_path: Path,
) -> tuple[Path, BugClassification, list[str]]:
    """Simula criação determinística de `BUG-001` no teste de `bug_plan_cmd`."""
    plan.linked_spec = "BUG-001"
    plan.affected_capability = "quality-gates"
    return bug_path, BugClassification.TYPE_A_VIOLATION, ["REQ-QG-01"]


def stub_check_hook_with_match(
    bug_file: Path,
    spec_hub_dir: Path,
) -> dict[str, object]:
    """Simula correspondência de aprendizado existente no check de recorrência."""
    return {
        "matches": [
            {
                "learning_id": "LRN-001",
                "title": "Validação de contrato ausente",
                "signature": "sensor_gap:missing_contract",
            }
        ]
    }


def stub_check_hook_exhausted(
    bug_file: Path,
    spec_hub_dir: Path,
) -> dict[str, object]:
    """Simula indisponibilidade de todos os tiers LLM no check de recorrência."""
    raise LLMTiersExhaustedError("all tiers failed")


def stub_finish_bug(
    *,
    bug_path: Path,
    **kwargs: object,
) -> dict[str, object]:
    """Simula conclusão bem-sucedida de `finish_bug_proposal`."""
    return {
        "change_id": "BUG-001",
        "consolidated": True,
        "archived_path": str(bug_path),
    }


class RecordingLearnerHook:
    """Captura chamadas ao hook `record_learning_for_finished_bug`."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, archived_bug_path: Path, spec_hub_dir: Path) -> None:
        """Registra argumentos recebidos na chamada do hook."""
        self.calls.append((archived_bug_path, spec_hub_dir))


def stub_finish_bug_with_archived_path(
    *,
    archived_path: Path,
    **kwargs: object,
) -> dict[str, object]:
    """Simula conclusão de `finish_bug_proposal` retornando bug arquivado e fechamento de issue."""
    return {
        "change_id": "BUG-001",
        "consolidated": True,
        "archived_path": str(archived_path),
        "should_close_origin_issue": True,
    }


def stub_record_hook_exhausted(
    archived_bug_path: Path,
    spec_hub_dir: Path,
) -> None:
    """Simula indisponibilidade de todos os tiers LLM ao registrar aprendizado."""
    raise LLMTiersExhaustedError("all tiers failed")


class CloseBugIssueSpy:
    """Espião invocável para capturar chamadas a `maybe_close_bug_issue_on_finish`."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs: object) -> None:
        """Registra os argumentos recebidos na tentativa de fechamento da issue."""
        self.calls.append(kwargs)


def noop_close_bug_issue(**kwargs: object) -> None:
    """No-op para fechamento de issue GitHub nos testes unitários."""
    return


def write_active_bug(hub_dir: Path, filename: str = "BUG-001-demo.md") -> Path:
    """Cria um `BUG-*.md` ativo mínimo para testes dos hooks."""
    active_dir = hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    bug_path = active_dir / filename
    bug_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: BUG-001\n"
        "change_type: bug\n"
        "status: IN_PROGRESS\n"
        "primary_capability: quality-gates\n"
        "bug_classification: type_a_violation\n"
        "affected_capabilities: []\n"
        "execution_waves:\n"
        "  - wave: 1\n"
        "    capability: quality-gates\n"
        "    repo: harness-state\n"
        "    status: PENDING\n"
        "---\n\n# Bug 001\n",
        encoding="utf-8",
    )
    return bug_path


@pytest.mark.spec("REQ-BL-02")
def test_persist_bug_rca_and_freeze_waves_records_finished_at_utc(
    tmp_path: Path,
) -> None:
    """Business Rule: persist_bug_rca_and_freeze_waves deve gravar finished_at em ISO 8601 UTC no frontmatter."""
    bug_path = write_active_bug(tmp_path)

    persist_bug_rca_and_freeze_waves(
        bug_path=bug_path,
        escape_stage=EscapeStage.SENSOR_GAP,
        ishikawa_axis="Método",
        root_cause_category="missing_rule",
        proposed_prevention="Criar sensor AST determinístico.",
    )

    frontmatter, _ = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    assert "finished_at" in frontmatter
    finished_at_raw = str(frontmatter["finished_at"])
    parsed = datetime.fromisoformat(finished_at_raw)
    assert parsed.tzinfo is not None
    utc_offset = parsed.utcoffset()
    assert utc_offset is not None
    assert utc_offset.total_seconds() == 0


@pytest.mark.spec("REQ-BL-02")
def test_bug_plan_cmd_warns_and_attaches_related_learnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: bug_plan_cmd deve acionar o check de aprendizados, avisar recorrência e anexar seção 'Aprendizados relacionados'."""
    bug_path = write_active_bug(tmp_path)

    monkeypatch.setattr(
        "harness_state.cli_bug.plan_unified_bug_proposal",
        partial(stub_plan_bug, bug_path=bug_path),
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.check_related_learnings_for_bug",
        stub_check_hook_with_match,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "bug",
            "plan",
            "Falha recorrente de contrato",
            "--spec-hub-dir",
            str(tmp_path),
            "--spoke",
            "harness-state",
            "--capability",
            "quality-gates",
            "--no-create-issue",
        ],
    )

    assert res.exit_code == 0, res.output
    assert "LRN-001" in res.output
    bug_text = bug_path.read_text(encoding="utf-8")
    assert "Aprendizados relacionados" in bug_text
    assert "LRN-001" in bug_text


@pytest.mark.spec("REQ-BL-02")
def test_bug_plan_cmd_handles_llm_tiers_exhausted_without_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: LLMTiersExhaustedError no check do learner não bloqueia detecção (exit 0), grava learner_check: unavailable e avisa em stderr."""
    bug_path = write_active_bug(tmp_path)

    monkeypatch.setattr(
        "harness_state.cli_bug.plan_unified_bug_proposal",
        partial(stub_plan_bug, bug_path=bug_path),
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.check_related_learnings_for_bug",
        stub_check_hook_exhausted,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "bug",
            "plan",
            "Falha com LLM indisponível",
            "--spec-hub-dir",
            str(tmp_path),
            "--spoke",
            "harness-state",
            "--capability",
            "quality-gates",
            "--no-create-issue",
        ],
    )

    assert res.exit_code == 0, res.output
    frontmatter, _ = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    assert frontmatter.get("learner_check") == "unavailable"
    assert res.stderr.strip() != "" or "unavailable" in res.output


@pytest.mark.spec("REQ-BL-02")
def test_bug_finish_cmd_invokes_learner_record_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: bug_finish_cmd deve invocar o hook de registro de aprendizado após finish_bug_proposal concluir com sucesso."""
    bug_path = write_active_bug(tmp_path)
    recorder = RecordingLearnerHook()

    monkeypatch.setattr(
        "harness_state.cli_bug.finish_bug_proposal",
        partial(stub_finish_bug, bug_path=bug_path),
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.record_learning_for_finished_bug",
        recorder,
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.maybe_close_bug_issue_on_finish",
        noop_close_bug_issue,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "bug",
            "finish",
            "BUG-001",
            "--bug-change",
            str(bug_path),
            "--spec-hub-dir",
            str(tmp_path),
            "--escape-stage",
            "sensor_gap",
            "--ishikawa-axis",
            "Método",
            "--root-cause",
            "missing_rule",
        ],
    )

    assert res.exit_code == 0, res.output
    assert len(recorder.calls) == 1
    assert recorder.calls[0][1] == tmp_path


@pytest.mark.spec("REQ-BL-02")
def test_bug_finish_cmd_handles_llm_tiers_exhausted_without_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: LLMTiersExhaustedError no record pós-arquivo não bloqueia bug finish (exit 0), grava learner_record: unavailable, avisa em stderr e fecha a issue."""
    active_bug_path = write_active_bug(tmp_path)
    archive_dir = tmp_path / "changes" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived_bug_path = archive_dir / active_bug_path.name
    archived_bug_path.write_text(
        active_bug_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    close_spy = CloseBugIssueSpy()

    monkeypatch.setattr(
        "harness_state.cli_bug.finish_bug_proposal",
        partial(stub_finish_bug_with_archived_path, archived_path=archived_bug_path),
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.record_learning_for_finished_bug",
        stub_record_hook_exhausted,
    )
    monkeypatch.setattr(
        "harness_state.cli_bug.maybe_close_bug_issue_on_finish",
        close_spy,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "bug",
            "finish",
            "BUG-001",
            "--bug-change",
            str(active_bug_path),
            "--spec-hub-dir",
            str(tmp_path),
            "--escape-stage",
            "sensor_gap",
            "--ishikawa-axis",
            "Método",
            "--root-cause",
            "missing_rule",
        ],
    )

    assert res.exit_code == 0, res.output
    assert res.stderr.strip() != ""
    payload = json.loads(res.stdout)
    assert payload.get("learner_record") == "unavailable"
    frontmatter, _ = extract_yaml_frontmatter(
        archived_bug_path.read_text(encoding="utf-8")
    )
    assert frontmatter.get("learner_record") == "unavailable"
    assert len(close_spy.calls) == 1
