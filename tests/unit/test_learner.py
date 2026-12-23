"""Testes unitários para o motor de melhoria contínua harness_state.learner (REQ-BL-02)."""

import json
from pathlib import Path
from typing import Self

import pytest
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.learner import (
    apply_hotspot_flag,
    load_archived_bug_events,
    synthesize_learning_proposals,
)
from harness_state.models import EscapeStage


@pytest.mark.spec("REQ-BL-02")
def test_synthesize_prioritizes_deterministic_sensor_over_prompt() -> None:
    """Business Rule: Propostas devem seguir estritamente a hierarquia sensor (1) > language pack (2) > spec/hotspot (3) > role brief (4)."""
    sensor_events = [
        {
            "violation_type": "PYF007",
            "tool": "ast_sensor",
            "count": 4,
            "target_repo": "eduardosan/harness-state",
        }
    ]
    bug_events = [
        {
            "change_id": "BUG-001",
            "primary_capability": "spec-lifecycle",
            "escape_stage": EscapeStage.ROLE_PROMPT_GAP.value,
            "proposed_prevention": "Refinar brief do CODER.",
        },
        {
            "change_id": "BUG-002",
            "primary_capability": "agent-runtime",
            "escape_stage": EscapeStage.LANGUAGE_PACK_GAP.value,
            "proposed_prevention": "Adicionar regra ao Language Pack Python.",
        },
        {
            "change_id": "BUG-003",
            "primary_capability": "quality-gates",
            "escape_stage": EscapeStage.SENSOR_GAP.value,
            "proposed_prevention": "Criar novo sensor AST determinístico.",
        },
        {
            "change_id": "BUG-004",
            "primary_capability": "capability-registry",
            "escape_stage": EscapeStage.SPEC_GAP.value,
            "proposed_prevention": "Adicionar cenário Gherkin e eval.",
        },
    ]

    proposals = synthesize_learning_proposals(sensor_events, bug_events)

    assert len(proposals) >= 4
    priorities = [p.priority for p in proposals]
    assert priorities == sorted(priorities)
    assert proposals[0].priority == 1
    assert proposals[0].escape_stage == EscapeStage.SENSOR_GAP
    assert any(p.priority == 2 and p.escape_stage == EscapeStage.LANGUAGE_PACK_GAP for p in proposals)
    assert any(p.priority == 3 and p.escape_stage == EscapeStage.SPEC_GAP for p in proposals)
    assert proposals[-1].priority == 4
    assert proposals[-1].escape_stage == EscapeStage.ROLE_PROMPT_GAP


@pytest.mark.spec("REQ-BL-02")
def test_synthesize_flags_capability_hotspot(tmp_path: Path) -> None:
    """Business Rule: Reincidência de bugs na mesma capability deve gerar proposta capability_hotspot: true e atualizar <cap>.md."""
    bug_events = [
        {
            "change_id": "BUG-010",
            "primary_capability": "quality-gates",
            "escape_stage": EscapeStage.TEST_GAP.value,
            "proposed_prevention": "Reforçar teste de contrato.",
        },
        {
            "change_id": "BUG-011",
            "primary_capability": "quality-gates",
            "escape_stage": EscapeStage.TEST_GAP.value,
            "proposed_prevention": "Adicionar caso de borda.",
        },
    ]

    proposals = synthesize_learning_proposals([], bug_events)
    hotspot_proposals = [
        p for p in proposals if "capability_hotspot: true" in p.summary
    ]
    assert len(hotspot_proposals) == 1
    assert hotspot_proposals[0].priority == 3
    assert hotspot_proposals[0].evidence_count == 2
    assert hotspot_proposals[0].target_path == "capabilities/quality-gates/quality-gates.md"

    cap_dir = tmp_path / "capabilities" / "quality-gates"
    cap_dir.mkdir(parents=True)
    cap_file = cap_dir / "quality-gates.md"
    cap_file.write_text(
        "---\n"
        "type: capability\n"
        "capability_id: quality-gates\n"
        "capability_hotspot: false\n"
        "---\n\n# Quality Gates\n",
        encoding="utf-8",
    )

    updated = apply_hotspot_flag(tmp_path, "quality-gates")
    assert updated == cap_file
    assert "capability_hotspot: true" in cap_file.read_text(encoding="utf-8")


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_synthesize_reads_archived_bugs(tmp_path: Path) -> None:
    """Business Rule: `harness learn synthesize --days 7` deve ler BUG-*.md arquivados e emitir propostas em JSON."""
    archive_dir = tmp_path / "changes" / "archive"
    archive_dir.mkdir(parents=True)
    for idx in (1, 2):
        (archive_dir / f"BUG-00{idx}-sample.md").write_text(
            "---\n"
            "type: change\n"
            f"change_id: BUG-00{idx}\n"
            "change_type: bug\n"
            "status: CONSOLIDATED\n"
            "primary_capability: bug-lifecycle\n"
            "bug_classification: type_a_violation\n"
            "escape_stage: sensor_gap\n"
            "ishikawa_axis: Método\n"
            "root_cause_category: missing_rule\n"
            "proposed_prevention: Adicionar sensor determinístico.\n"
            "affected_capabilities: []\n"
            "execution_waves: []\n"
            "---\n\n# Bug\n",
            encoding="utf-8",
        )

    events = load_archived_bug_events(tmp_path, days=7)
    assert len(events) == 2

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "learn",
            "synthesize",
            "--days",
            "7",
            "--spec-hub-dir",
            str(tmp_path),
            "--json-output",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert isinstance(payload, list)
    assert payload[0]["priority"] == 1
    assert any("capability_hotspot: true" in item["summary"] for item in payload)


@pytest.mark.spec("REQ-BL-02")
def test_learner_es_fetch_hotspots_and_routed_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Business Rule: learner deve converter agregações ES, aplicar hotspot e gravar relatórios por repositório alvo."""
    import urllib.request

    from harness_state.learner import (
        apply_hotspot_proposals,
        fetch_es_sensor_events,
        write_routed_learning_reports,
    )

    cap_dir = tmp_path / "capabilities" / "quality-gates"
    cap_dir.mkdir(parents=True)
    cap_file = cap_dir / "quality-gates.md"
    cap_file.write_text(
        "---\ntype: capability\ncapability_id: quality-gates\ncapability_hotspot: false\n---\n\n# QG\n",
        encoding="utf-8",
    )

    es_payload = {
        "aggregations": {
            "by_violation": {
                "buckets": [
                    {
                        "key": "PYF006",
                        "doc_count": 3,
                        "by_tool": {"buckets": [{"key": "ast_sensor"}]},
                        "by_repo": {"buckets": [{"key": "harness-state"}]},
                    }
                ]
            }
        }
    }

    class DummyHTTPResp:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(es_payload).encode("utf-8")

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=10: DummyHTTPResp()
    )

    sensor_events = fetch_es_sensor_events(es_url="http://example.invalid:9200", days=7)
    assert sensor_events == [
        {
            "violation_type": "PYF006",
            "tool": "ast_sensor",
            "count": 3,
            "target_repo": "harness-state",
        }
    ]

    bug_events = [
        {"primary_capability": "quality-gates", "escape_stage": "test_gap"},
        {"primary_capability": "quality-gates", "escape_stage": "test_gap"},
    ]
    proposals = synthesize_learning_proposals(sensor_events, bug_events)
    updated = apply_hotspot_proposals(tmp_path, proposals)
    assert cap_file in updated
    assert "capability_hotspot: true" in cap_file.read_text(encoding="utf-8")
    assert (tmp_path / "catalog.yaml").is_file()
    assert (tmp_path / "Dashboard.base").is_file()

    reports = write_routed_learning_reports(proposals, tmp_path / "reports")
    assert "harness-state" in reports
    assert "harness-spec-hub" in reports
    assert reports["harness-state"].is_file()

