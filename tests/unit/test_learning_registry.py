"""Testes unitários para o registro durável de aprendizados (REQ-BL-02)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness_state.learning.registry import (
    find_learning_by_signature,
    load_learnings,
    next_learning_id,
    set_learning_status,
    upsert_learning,
)
from harness_state.learning.service import resolve_learning_primary_capability
from harness_state.models import EscapeStage, LearningRecord, LearningStatus
from harness_state.spec.lifecycle import extract_yaml_frontmatter


def make_sample_learning(
    learning_id: str = "LRN-001",
    title: str = "Contrato sem validação de schema",
    signature: str = "sensor_gap:missing_schema_validation",
    status: LearningStatus = LearningStatus.PROPOSED,
    escape_stage: EscapeStage = EscapeStage.SENSOR_GAP,
    affected_components: list[str] | None = None,
    source_events: list[str] | None = None,
    created_at: datetime | None = None,
    last_reinforced_at: datetime | None = None,
) -> LearningRecord:
    """Cria um `LearningRecord` determinístico para testes do registro."""
    base_time = created_at or datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    return LearningRecord(
        learning_id=learning_id,
        title=title,
        signature=signature,
        summary="Adicionar validação determinística de schema antes do merge.",
        status=status,
        escape_stage=escape_stage,
        occurrences=1,
        affected_components=affected_components or ["harness-state/sensors"],
        source_events=source_events or ["BUG-001"],
        created_at=base_time,
        last_reinforced_at=last_reinforced_at or base_time,
        model_provenance="opencode/deepseek-v4.1-flash",
    )


@pytest.mark.spec("REQ-BL-02")
def test_learning_status_enum_values() -> None:
    """Business Rule: LearningStatus deve expor exatamente os estados proposed, approved, discarded e applied."""
    assert LearningStatus.PROPOSED.value == "proposed"
    assert LearningStatus.APPROVED.value == "approved"
    assert LearningStatus.DISCARDED.value == "discarded"
    assert LearningStatus.APPLIED.value == "applied"


@pytest.mark.spec("REQ-BL-02")
def test_next_learning_id_starts_at_lrn_001_and_increments(tmp_path: Path) -> None:
    """Business Rule: next_learning_id deve retornar LRN-001 em hub vazio e incrementar sequencialmente."""
    assert next_learning_id(tmp_path) == "LRN-001"

    first_record = make_sample_learning(learning_id="LRN-001")
    upsert_learning(tmp_path, first_record)
    assert next_learning_id(tmp_path) == "LRN-002"

    second_record = make_sample_learning(
        learning_id="LRN-002",
        title="Ausência de teste de regressão",
        signature="test_gap:missing_regression_test",
        escape_stage=EscapeStage.TEST_GAP,
    )
    upsert_learning(tmp_path, second_record)
    assert next_learning_id(tmp_path) == "LRN-003"


@pytest.mark.spec("REQ-BL-02")
def test_upsert_learning_creates_markdown_with_frontmatter(tmp_path: Path) -> None:
    """Business Rule: upsert_learning deve criar learnings/LRN-001-<slug>.md com frontmatter completo e retornar (path, True)."""
    record = make_sample_learning()

    path, created = upsert_learning(tmp_path, record)

    assert created is True
    assert path.is_file()
    assert path.parent == tmp_path / "learnings"
    assert path.name.startswith("LRN-001-")
    assert path.suffix == ".md"

    frontmatter, _ = extract_yaml_frontmatter(path.read_text(encoding="utf-8"))
    assert frontmatter["learning_id"] == "LRN-001"
    assert frontmatter["signature"] == "sensor_gap:missing_schema_validation"
    assert frontmatter["status"] == LearningStatus.PROPOSED.value
    assert frontmatter["escape_stage"] == EscapeStage.SENSOR_GAP.value
    assert frontmatter["occurrences"] == 1
    assert frontmatter["affected_components"] == ["harness-state/sensors"]
    assert frontmatter["source_events"] == ["BUG-001"]
    assert frontmatter["model_provenance"] == "opencode/deepseek-v4.1-flash"
    assert "created_at" in frontmatter
    assert "last_reinforced_at" in frontmatter


@pytest.mark.spec("REQ-BL-02")
def test_upsert_learning_reinforces_existing_normalized_signature(
    tmp_path: Path,
) -> None:
    """Business Rule: upsert_learning com mesma signature normalizada reforça o registro existente preservando created_at e learning_id."""
    initial_time = datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC)
    later_time = initial_time + timedelta(hours=3)
    original = make_sample_learning(
        learning_id="LRN-001",
        signature="sensor_gap:missing_schema_validation",
        affected_components=["harness-state/sensors"],
        source_events=["BUG-001"],
        created_at=initial_time,
        last_reinforced_at=initial_time,
    )
    existing_path, created_first = upsert_learning(tmp_path, original)
    assert created_first is True

    duplicate = make_sample_learning(
        learning_id="LRN-099",
        signature="  SENSOR_GAP:Missing_Schema_Validation  ",
        affected_components=["harness-state/sensors", "harness-state/cli"],
        source_events=["BUG-001", "BUG-002"],
        created_at=later_time,
        last_reinforced_at=later_time,
    )
    updated_path, created_second = upsert_learning(tmp_path, duplicate)

    assert created_second is False
    assert updated_path == existing_path

    found = find_learning_by_signature(tmp_path, "SENSOR_GAP:missing_schema_validation")
    assert found is not None
    found_path, found_record = found
    assert found_path == existing_path
    assert found_record.learning_id == "LRN-001"
    assert found_record.occurrences == 2
    assert set(found_record.affected_components) == {
        "harness-state/sensors",
        "harness-state/cli",
    }
    assert set(found_record.source_events) == {"BUG-001", "BUG-002"}
    assert found_record.created_at == initial_time
    assert found_record.last_reinforced_at >= later_time


@pytest.mark.spec("REQ-BL-02")
def test_upsert_learning_preserves_discarded_status_on_reinforce(
    tmp_path: Path,
) -> None:
    """Business Rule: Reforçar uma signature descartada incrementa occurrences e une metadados sem reverter status discarded."""
    original = make_sample_learning(
        learning_id="LRN-001",
        signature="role_prompt_gap:noisy_rule",
        status=LearningStatus.DISCARDED,
        escape_stage=EscapeStage.ROLE_PROMPT_GAP,
        affected_components=["harness-state/runtimes"],
        source_events=["BUG-010"],
    )
    existing_path, _ = upsert_learning(tmp_path, original)
    set_learning_status(
        tmp_path,
        "LRN-001",
        LearningStatus.DISCARDED,
        discard_reason="falso positivo",
    )

    reinforcing = make_sample_learning(
        learning_id="LRN-002",
        signature="ROLE_PROMPT_GAP:noisy_rule",
        status=LearningStatus.PROPOSED,
        escape_stage=EscapeStage.ROLE_PROMPT_GAP,
        affected_components=["harness-state/cli"],
        source_events=["BUG-011"],
    )
    returned_path, created = upsert_learning(tmp_path, reinforcing)

    assert created is False
    assert returned_path == existing_path

    records = load_learnings(tmp_path)
    assert len(records) == 1
    assert records[0].status == LearningStatus.DISCARDED
    assert records[0].occurrences == 2
    assert set(records[0].affected_components) == {
        "harness-state/runtimes",
        "harness-state/cli",
    }
    assert set(records[0].source_events) == {"BUG-010", "BUG-011"}
    assert records[0].discard_reason == "falso positivo"


@pytest.mark.spec("REQ-BL-02")
def test_set_learning_status_updates_metadata_and_load_learnings_reads_back(
    tmp_path: Path,
) -> None:
    """Business Rule: set_learning_status deve persistir status, discard_reason e linked_change_id legíveis por load_learnings."""
    record = make_sample_learning(learning_id="LRN-001")
    upsert_learning(tmp_path, record)

    set_learning_status(
        tmp_path,
        "LRN-001",
        LearningStatus.APPROVED,
        linked_change_id="CHG-042",
    )
    loaded_approved = load_learnings(tmp_path)
    assert len(loaded_approved) == 1
    assert loaded_approved[0].status == LearningStatus.APPROVED
    assert loaded_approved[0].linked_change_id == "CHG-042"

    set_learning_status(
        tmp_path,
        "LRN-001",
        LearningStatus.DISCARDED,
        discard_reason="coberto por sensor existente",
    )
    loaded_discarded = load_learnings(tmp_path)
    assert len(loaded_discarded) == 1
    assert loaded_discarded[0].status == LearningStatus.DISCARDED
    assert loaded_discarded[0].discard_reason == "coberto por sensor existente"
    assert loaded_discarded[0].linked_change_id == "CHG-042"


@pytest.mark.spec("REQ-BL-02")
def test_load_learnings_extracts_full_id_when_frontmatter_omits_learning_id(
    tmp_path: Path,
) -> None:
    """Business Rule: Quando frontmatter omite learning_id, load_learnings deve extrair o ID completo LRN-XXX do nome do arquivo."""
    learnings_dir = tmp_path / "learnings"
    learnings_dir.mkdir(parents=True)
    learning_file = learnings_dir / "LRN-001-some-slug.md"
    learning_file.write_text(
        "---\n"
        "type: learning\n"
        "title: Fallback de ID\n"
        "status: proposed\n"
        "signature: sensor_gap:id_fallback\n"
        "escape_stage: sensor_gap\n"
        "occurrences: 1\n"
        "affected_components: []\n"
        "source_events: []\n"
        "---\n\n# Aprendizado sem ID no frontmatter\n",
        encoding="utf-8",
    )

    records = load_learnings(tmp_path)
    assert len(records) == 1
    assert records[0].learning_id == "LRN-001"


@pytest.mark.spec("REQ-BL-02")
def test_resolve_learning_primary_capability_falls_back_to_bug_lifecycle(
    tmp_path: Path,
) -> None:
    """Business Rule: resolve_learning_primary_capability deve retornar 'bug-lifecycle' quando affected_components contém caminho de arquivo sem capability correspondente."""
    (tmp_path / "capabilities").mkdir(parents=True)
    record = make_sample_learning(
        affected_components=["src/harness_state/learner.py"]
    )

    capability = resolve_learning_primary_capability(record, tmp_path)
    assert capability == "bug-lifecycle"
