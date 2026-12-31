"""Testes unitários para o motor de melhoria contínua harness_state.learner (REQ-BL-02)."""

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.learner import (
    LearnerTelemetryUnavailableError,
    apply_hotspot_flag,
    fetch_es_sensor_events,
    group_proposals_by_target_repo,
    load_archived_bug_events,
    load_hub_repository_scope,
    resolve_learner_epoch,
    synthesize_learning_proposals,
    write_routed_learning_reports,
)
from harness_state.learning.agent import LearnerVerdict
from harness_state.learning.registry import load_learnings, upsert_learning
from harness_state.learning.service import synthesize_learnings
from harness_state.models import (
    EscapeStage,
    LearningProposal,
    LearningRecord,
    LearningStatus,
)
from harness_state.runtimes.llm_tiers import LLMTierKind, LLMTierSpec


def make_fake_tier() -> LLMTierSpec:
    """Cria um `LLMTierSpec` sintético para testes da CLI `learn`."""
    return LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode",
        model_name="deepseek-v4.1-flash",
        base_url="https://opencode.example/v1",
        api_key="test-key",
    )


def make_fake_verdict(
    title: str = "Adicionar validação determinística",
    signature: str = "sensor_gap:missing_check",
) -> LearnerVerdict:
    """Cria um `LearnerVerdict` sintético para testes da CLI `learn`."""
    return LearnerVerdict(
        title=title,
        signature=signature,
        summary="Criar regra no sensor AST para bloquear recorrência.",
        escape_stage=EscapeStage.SENSOR_GAP,
        affected_components=["harness-state/sensors"],
        confidence=0.9,
        reasoning="Recorrência detectada em bugs arquivados.",
    )


def make_empty_es_config() -> SimpleNamespace:
    """Retorna configuração mínima sem URL de Elasticsearch definida."""
    return SimpleNamespace(
        elasticsearch=SimpleNamespace(
            external_url="",
            internal_url="",
            index="",
        )
    )


def raise_url_error(req: object, timeout: int = 10) -> None:
    """Simula indisponibilidade de rede ao consultar o Elasticsearch."""
    raise urllib.error.URLError("connection refused")


def fake_run_learner_default(context: str) -> tuple[LearnerVerdict, LLMTierSpec]:
    """Retorna veredito padrão para testes da CLI `learn`."""
    return make_fake_verdict(), make_fake_tier()


def fake_run_learner_contract_regression(
    context: str,
) -> tuple[LearnerVerdict, LLMTierSpec]:
    """Retorna veredito de regressão de contrato para teste de `learn record`."""
    return (
        make_fake_verdict(
            title="Prevenir regressão de contrato",
            signature="sensor_gap:contract_regression",
        ),
        make_fake_tier(),
    )


class DummyESResponse:
    """Resposta HTTP sintética para testes de consulta ao Elasticsearch."""

    def __init__(self, payload: Mapping[str, object]) -> None:
        self.payload = payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return

    def read(self) -> bytes:
        """Serializa o payload JSON como bytes UTF-8."""
        return json.dumps(self.payload).encode("utf-8")


class ESUrlOpenCaptureStub:
    """Captura o corpo JSON enviado a `urllib.request.urlopen`."""

    def __init__(self, response_payload: Mapping[str, object]) -> None:
        self.response_payload = response_payload
        self.captured_bodies: list[dict[str, object]] = []

    def __call__(
        self, req: urllib.request.Request, timeout: int = 10
    ) -> DummyESResponse:
        """Armazena o payload da requisição e retorna resposta simulada."""
        if req.data is not None:
            raw_body = bytes(req.data) if isinstance(req.data, (bytes, bytearray)) else b""
            self.captured_bodies.append(json.loads(raw_body.decode("utf-8")))
        return DummyESResponse(self.response_payload)


class RunLearnerSpy:
    """Espião invocável para `run_learner` permitindo configurar veredito."""

    def __init__(self, verdict: LearnerVerdict) -> None:
        self.verdict = verdict
        self.calls: list[str] = []

    def __call__(self, context: str) -> tuple[LearnerVerdict, LLMTierSpec]:
        """Registra o contexto recebido e devolve `(verdict, fake_tier)`."""
        self.calls.append(context)
        return self.verdict, make_fake_tier()


def write_hub_manifest_single_repo(hub_dir: Path) -> Path:
    """Grava `manifest.yaml` declarando apenas `paralax-ia/paralax-agents-common`."""
    hub_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = hub_dir / "manifest.yaml"
    manifest_path.write_text(
        "version: '1.0'\n"
        "project: paralax\n"
        "repositories:\n"
        "  - name: paralax-agents-common\n"
        "    repo: paralax-ia/paralax-agents-common\n"
        "    role: lib\n"
        "    language: python\n",
        encoding="utf-8",
    )
    return manifest_path


def write_archived_bug(
    hub_dir: Path,
    filename: str,
    change_id: str,
    extra_frontmatter: str = "",
) -> Path:
    """Grava um arquivo `BUG-*.md` em `changes/archive/`."""
    archive_dir = hub_dir / "changes" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    bug_file = archive_dir / filename
    bug_file.write_text(
        "---\n"
        "type: change\n"
        f"change_id: {change_id}\n"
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
        f"{extra_frontmatter}"
        "---\n\n# Bug\n",
        encoding="utf-8",
    )
    return bug_file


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
    assert any(
        p.priority == 2 and p.escape_stage == EscapeStage.LANGUAGE_PACK_GAP
        for p in proposals
    )
    assert any(
        p.priority == 3 and p.escape_stage == EscapeStage.SPEC_GAP for p in proposals
    )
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
    assert (
        hotspot_proposals[0].target_path == "capabilities/quality-gates/quality-gates.md"
    )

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
def test_resolve_learner_epoch_defaults_and_respects_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: resolve_learner_epoch deve usar 2026-12-30T00:00:00+00:00 por padrão e respeitar LEARNER_EPOCH."""
    monkeypatch.delenv("LEARNER_EPOCH", raising=False)
    default_epoch = resolve_learner_epoch()
    assert default_epoch == datetime(2026, 12, 30, 0, 0, 0, tzinfo=UTC)

    monkeypatch.setenv("LEARNER_EPOCH", "2026-12-31T06:30:00Z")
    custom_epoch = resolve_learner_epoch()
    assert custom_epoch == datetime(2026, 12, 31, 6, 30, 0, tzinfo=UTC)


@pytest.mark.spec("REQ-BL-02")
def test_load_archived_bug_events_filters_by_frontmatter_date_and_epoch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: load_archived_bug_events filtra estritamente por data no frontmatter (finished_at/closed_at/updated_at) e LEARNER_EPOCH."""
    monkeypatch.setenv("LEARNER_EPOCH", "2026-12-30T00:00:00+00:00")

    write_archived_bug(
        tmp_path,
        "BUG-001-after-epoch.md",
        "BUG-001",
        "finished_at: '2026-12-30T10:00:00+00:00'\n",
    )
    write_archived_bug(
        tmp_path,
        "BUG-002-closed-after.md",
        "BUG-002",
        "closed_at: '2026-12-30T12:00:00+00:00'\n",
    )
    write_archived_bug(
        tmp_path,
        "BUG-003-updated-after.md",
        "BUG-003",
        "updated_at: '2026-12-30T14:00:00+00:00'\n",
    )
    write_archived_bug(
        tmp_path,
        "BUG-004-before-epoch.md",
        "BUG-004",
        "finished_at: '2026-12-29T23:59:59+00:00'\n",
    )
    write_archived_bug(
        tmp_path,
        "BUG-005-no-date.md",
        "BUG-005",
    )

    events = load_archived_bug_events(tmp_path, days=7)
    ids = [item["change_id"] for item in events]
    assert ids == ["BUG-001", "BUG-002", "BUG-003"]


@pytest.mark.spec("REQ-BL-02")
def test_fetch_es_sensor_events_unconfigured_warns_and_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: Quando ES não está configurado, fetch_es_sensor_events retorna [] e emite aviso em stderr."""
    monkeypatch.delenv("ES_URL", raising=False)
    monkeypatch.delenv("ES_INTERNAL_URL", raising=False)
    monkeypatch.setattr(
        "harness_state.learner.get_active_config",
        make_empty_es_config,
    )

    events = fetch_es_sensor_events(es_url="", days=7)
    captured = capsys.readouterr()

    assert events == []
    assert captured.err.strip() != ""


@pytest.mark.spec("REQ-BL-02")
def test_fetch_es_sensor_events_configured_url_error_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: Quando ES está configurado e ocorre URLError, fetch_es_sensor_events levanta LearnerTelemetryUnavailableError."""

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)

    with pytest.raises(LearnerTelemetryUnavailableError):
        fetch_es_sensor_events(es_url="http://example.invalid:9200", days=7)


@pytest.mark.spec("REQ-BL-02")
def test_fetch_es_sensor_events_parses_aggregations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: fetch_es_sensor_events deve converter agregações válidas do Elasticsearch em eventos estruturados."""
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


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_synthesize_write_learnings_json_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness learn synthesize --write-learnings --json-output` deve persistir LRN-*.md e retornar chaves new, reinforced e tier."""
    monkeypatch.setenv("LEARNER_EPOCH", "2026-12-30T00:00:00+00:00")
    write_archived_bug(
        tmp_path,
        "BUG-001-sample.md",
        "BUG-001",
        "finished_at: '2026-12-30T10:00:00+00:00'\n",
    )
    monkeypatch.setattr(
        "harness_state.learning.agent.run_learner",
        fake_run_learner_default,
    )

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
            "--write-learnings",
            "--json-output",
        ],
    )

    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert "new" in payload
    assert "reinforced" in payload
    assert "tier" in payload
    created_files = list((tmp_path / "learnings").glob("LRN-*.md"))
    assert len(created_files) == 1


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_check_outputs_match_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness learn check --bug <path> --spec-hub-dir <tmp> --json-output` deve avaliar recorrência via agente LEARNER."""
    bug_file = write_archived_bug(
        tmp_path,
        "BUG-010-check.md",
        "BUG-010",
        "finished_at: '2026-12-30T11:00:00+00:00'\n",
    )
    upsert_learning(
        tmp_path,
        LearningRecord(
            learning_id="LRN-001",
            title="Adicionar validação determinística",
            signature="sensor_gap:missing_check",
            summary="Regra AST preventiva.",
            status=LearningStatus.PROPOSED,
            escape_stage=EscapeStage.SENSOR_GAP,
            occurrences=1,
            affected_components=["harness-state/sensors"],
            source_events=["BUG-001"],
            created_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            last_reinforced_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            model_provenance="opencode/deepseek-v4.1-flash",
        ),
    )
    monkeypatch.setattr(
        "harness_state.learning.agent.run_learner",
        fake_run_learner_default,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "learn",
            "check",
            "--bug",
            str(bug_file),
            "--spec-hub-dir",
            str(tmp_path),
            "--json-output",
        ],
    )

    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert isinstance(payload, dict)
    assert "matches" in payload or "matched" in payload


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_record_persists_learning_from_archived_bug(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness learn record --bug <archived_path> --spec-hub-dir <tmp>` deve registrar aprendizado em learnings/."""
    bug_file = write_archived_bug(
        tmp_path,
        "BUG-020-record.md",
        "BUG-020",
        "finished_at: '2026-12-30T15:00:00+00:00'\n",
    )
    monkeypatch.setattr(
        "harness_state.learning.agent.run_learner",
        fake_run_learner_contract_regression,
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "learn",
            "record",
            "--bug",
            str(bug_file),
            "--spec-hub-dir",
            str(tmp_path),
        ],
    )

    assert res.exit_code == 0, res.output
    records = load_learnings(tmp_path)
    assert len(records) == 1
    assert records[0].signature == "sensor_gap:contract_regression"
    assert "BUG-020" in records[0].source_events


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_approve_creates_chg_and_links_learning(tmp_path: Path) -> None:
    """Business Rule: `harness learn approve LRN-001` deve aprovar o registro, criar CHG com source_learning e gravar linked_change_id."""
    upsert_learning(
        tmp_path,
        LearningRecord(
            learning_id="LRN-001",
            title="Adicionar regra de validação",
            signature="sensor_gap:missing_rule",
            summary="Regra AST determinística.",
            status=LearningStatus.PROPOSED,
            escape_stage=EscapeStage.SENSOR_GAP,
            occurrences=2,
            affected_components=["harness-state/sensors"],
            source_events=["BUG-001", "BUG-002"],
            created_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            last_reinforced_at=datetime(2026, 12, 30, 9, 0, 0, tzinfo=UTC),
            model_provenance="opencode/deepseek-v4.1-flash",
        ),
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        ["learn", "approve", "LRN-001", "--spec-hub-dir", str(tmp_path)],
    )

    assert res.exit_code == 0, res.output
    records = load_learnings(tmp_path)
    assert len(records) == 1
    assert records[0].status == LearningStatus.APPROVED
    assert records[0].linked_change_id.startswith("CHG-")

    chg_files = list((tmp_path / "changes" / "active").glob("CHG-*.md"))
    assert len(chg_files) == 1
    chg_text = chg_files[0].read_text(encoding="utf-8")
    assert "source_learning: LRN-001" in chg_text


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_approve_copies_learning_suggestions_and_context_into_chg(
    tmp_path: Path,
) -> None:
    """Business Rule: `harness learn approve` copia sugestões e contexto do LRN."""
    proposed = (
        "1) Enforce pre-commit sensor gate. "
        "2) Add checked-in baseline ratchet keyed by file+rule+line-hash."
    )
    upsert_learning(
        tmp_path,
        LearningRecord(
            learning_id="LRN-001",
            title="Bloquear violações recorrentes no pre-commit",
            signature="sensor_gap:pre_commit_blocking_gate",
            summary="Sensores rodam apenas como relatório pós-hoc.",
            proposed_action=proposed,
            status=LearningStatus.PROPOSED,
            escape_stage=EscapeStage.SENSOR_GAP,
            priority=1,
            target_repo="harness-state",
            target_path="src/harness_state/sensors/",
            occurrences=3,
            affected_components=["harness-state", "lint sensor"],
            source_events=["Lint", "Cognitive Complexity"],
            created_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            last_reinforced_at=datetime(2026, 12, 30, 9, 0, 0, tzinfo=UTC),
            model_provenance="opencode/deepseek-v4.1-flash",
        ),
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        ["learn", "approve", "LRN-001", "--spec-hub-dir", str(tmp_path)],
    )

    assert res.exit_code == 0, res.output
    chg_files = list((tmp_path / "changes" / "active").glob("CHG-*.md"))
    assert len(chg_files) == 1
    chg_text = chg_files[0].read_text(encoding="utf-8")
    assert "source_learning: LRN-001" in chg_text
    assert "## Ação Proposta" in chg_text
    assert proposed in chg_text
    assert "sensor_gap" in chg_text
    assert "P1" in chg_text
    assert "harness-state" in chg_text
    assert "src/harness_state/sensors/" in chg_text
    assert "lint sensor" in chg_text
    assert "Cognitive Complexity" in chg_text


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_discard_updates_status_and_reason(tmp_path: Path) -> None:
    """Business Rule: `harness learn discard LRN-001 --reason ...` deve marcar status discarded e gravar discard_reason."""
    upsert_learning(
        tmp_path,
        LearningRecord(
            learning_id="LRN-001",
            title="Ruído de telemetria",
            signature="infra_env_gap:transient_timeout",
            summary="Timeout transitório sem ação.",
            status=LearningStatus.PROPOSED,
            escape_stage=EscapeStage.INFRA_ENV_GAP,
            occurrences=1,
            affected_components=["agentic-flywheel"],
            source_events=["BUG-099"],
            created_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            last_reinforced_at=datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC),
            model_provenance="opencode/deepseek-v4.1-flash",
        ),
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "learn",
            "discard",
            "LRN-001",
            "--reason",
            "falso positivo",
            "--spec-hub-dir",
            str(tmp_path),
        ],
    )

    assert res.exit_code == 0, res.output
    records = load_learnings(tmp_path)
    assert len(records) == 1
    assert records[0].status == LearningStatus.DISCARDED
    assert records[0].discard_reason == "falso positivo"


@pytest.mark.spec("REQ-BL-02")
def test_cli_learn_synthesize_accepts_deprecated_out_dir_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `harness learn synthesize --out-dir` permanece aceito como flag depreciada emitindo aviso em stderr."""
    monkeypatch.setenv("LEARNER_EPOCH", "2026-12-30T00:00:00+00:00")
    write_archived_bug(
        tmp_path,
        "BUG-001-deprecated-out-dir.md",
        "BUG-001",
        "finished_at: '2026-12-30T10:00:00+00:00'\n",
    )
    monkeypatch.setattr(
        "harness_state.learning.agent.run_learner",
        fake_run_learner_default,
    )
    out_dir = tmp_path / "legacy_reports"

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
            "--out-dir",
            str(out_dir),
            "--json-output",
        ],
    )

    assert res.exit_code == 0, res.output
    stderr_lower = res.stderr.lower()
    assert "--out-dir" in stderr_lower
    assert "deprecat" in stderr_lower or "depreciad" in stderr_lower


@pytest.mark.spec("REQ-BL-02")
def test_deprecated_routed_report_helpers_emit_deprecation_warning(
    tmp_path: Path,
) -> None:
    """Business Rule: Helpers públicos legados group_proposals_by_target_repo e write_routed_learning_reports emitem DeprecationWarning preservando retorno original."""
    proposals = [
        LearningProposal(
            priority=1,
            escape_stage=EscapeStage.SENSOR_GAP,
            target_repo="harness-state",
            target_path="src/harness_state/sensors/",
            summary="Adicionar regra AST.",
            evidence_count=2,
        ),
        LearningProposal(
            priority=3,
            escape_stage=EscapeStage.SPEC_GAP,
            target_repo="harness-spec-hub",
            target_path="capabilities/",
            summary="Atualizar spec da capability.",
            evidence_count=1,
        ),
    ]

    with pytest.warns(DeprecationWarning):
        grouped = group_proposals_by_target_repo(proposals)

    assert isinstance(grouped, dict)
    assert set(grouped.keys()) == {"harness-state", "harness-spec-hub"}
    assert all(isinstance(items, list) for items in grouped.values())
    assert all(
        isinstance(item, LearningProposal)
        for items in grouped.values()
        for item in items
    )

    out_dir = tmp_path / "reports"
    with pytest.warns(DeprecationWarning):
        reports = write_routed_learning_reports(proposals, out_dir)

    assert isinstance(reports, dict)
    assert set(reports.keys()) == {"harness-state", "harness-spec-hub"}
    for repo_key, report_path in reports.items():
        assert isinstance(report_path, Path)
        assert report_path.is_file()
        assert report_path.suffix == ".md"
        assert (out_dir / f"{repo_key.replace('/', '_')}.json").is_file()


@pytest.mark.spec("REQ-BL-02")
def test_load_hub_repository_scope_reads_manifest_and_handles_missing(
    tmp_path: Path,
) -> None:
    """Business Rule: load_hub_repository_scope deve extrair name, repo completo e sufixo após '/' em lowercase, ou retornar set() quando manifest.yaml não existe."""
    empty_hub = tmp_path / "empty-hub"
    empty_hub.mkdir()
    assert load_hub_repository_scope(empty_hub) == set()

    hub_dir = tmp_path / "paralax-spec-hub"
    hub_dir.mkdir()
    (hub_dir / "manifest.yaml").write_text(
        "version: '1.0'\n"
        "project: paralax\n"
        "repositories:\n"
        "  - name: Agents-Lib\n"
        "    repo: Paralax-IA/paralax-agents-common\n"
        "    role: lib\n"
        "    language: python\n",
        encoding="utf-8",
    )

    scope = load_hub_repository_scope(hub_dir)
    assert scope == {
        "agents-lib",
        "paralax-ia/paralax-agents-common",
        "paralax-agents-common",
    }


@pytest.mark.spec("REQ-BL-02")
def test_fetch_es_sensor_events_filters_by_allowed_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: fetch_es_sensor_events com allowed_repos deve filtrar query.bool.must via terms e descartar buckets fora do escopo."""
    allowed_repos = {"paralax-agents-common", "paralax-ia/paralax-agents-common"}
    es_payload = {
        "aggregations": {
            "by_violation": {
                "buckets": [
                    {
                        "key": "PYF006",
                        "doc_count": 3,
                        "by_tool": {"buckets": [{"key": "ast_sensor"}]},
                        "by_repo": {"buckets": [{"key": "paralax-agents-common"}]},
                    },
                    {
                        "key": "PYF001",
                        "doc_count": 9,
                        "by_tool": {"buckets": [{"key": "ast_sensor"}]},
                        "by_repo": {"buckets": [{"key": "harness-state"}]},
                    },
                ]
            }
        }
    }
    stub = ESUrlOpenCaptureStub(es_payload)
    monkeypatch.setattr(urllib.request, "urlopen", stub)

    events = fetch_es_sensor_events(
        es_url="http://example.invalid:9200",
        days=7,
        allowed_repos=allowed_repos,
    )

    assert len(stub.captured_bodies) == 1
    query = stub.captured_bodies[0]["query"]
    assert isinstance(query, dict)
    must_clauses = query["bool"]["must"]
    assert {"terms": {"repository.keyword": sorted(allowed_repos)}} in must_clauses
    assert events == [
        {
            "violation_type": "PYF006",
            "tool": "ast_sensor",
            "count": 3,
            "target_repo": "paralax-agents-common",
        }
    ]


@pytest.mark.spec("REQ-BL-02")
def test_synthesize_learnings_skips_learner_when_only_out_of_scope_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: synthesize_learnings não deve invocar run_learner quando todos os eventos de sensores estão fora do escopo do manifest.yaml e não há bugs no hub."""
    hub_dir = tmp_path / "paralax-spec-hub"
    write_hub_manifest_single_repo(hub_dir)
    events_file = tmp_path / "sensor_events.json"
    events_file.write_text(
        json.dumps(
            [
                {
                    "violation_type": "PYF001",
                    "tool": "ast_sensor",
                    "count": 5,
                    "target_repo": "harness-state",
                }
            ]
        ),
        encoding="utf-8",
    )
    spy = RunLearnerSpy(make_fake_verdict())
    monkeypatch.setattr("harness_state.learning.agent.run_learner", spy)

    result = synthesize_learnings(
        hub_dir,
        days=7,
        sensor_events_file=events_file,
        write_learnings=True,
    )

    assert spy.calls == []
    assert result == {"new": [], "reinforced": [], "tier": ""}
    assert list((hub_dir / "learnings").glob("LRN-*.md")) == []


@pytest.mark.spec("REQ-BL-02")
def test_synthesize_learnings_blocks_out_of_scope_target_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: synthesize_learnings deve bloquear persistência de LRN-*.md e avisar em stderr quando run_learner retorna target_repo fora de allowed_repos."""
    hub_dir = tmp_path / "paralax-spec-hub"
    write_hub_manifest_single_repo(hub_dir)
    events_file = tmp_path / "sensor_events.json"
    events_file.write_text(
        json.dumps(
            [
                {
                    "violation_type": "PYF006",
                    "tool": "ast_sensor",
                    "count": 3,
                    "target_repo": "paralax-agents-common",
                }
            ]
        ),
        encoding="utf-8",
    )
    out_of_scope_verdict = LearnerVerdict(
        title="Proposta fora do escopo do hub",
        signature="sensor_gap:out_of_scope_sensor",
        summary="Sugestão indevida para repositório externo ao manifest.",
        escape_stage=EscapeStage.SENSOR_GAP,
        affected_components=["harness-state/sensors"],
        target_repo="harness-state",
        confidence=0.9,
        reasoning="Regressão de isolamento de escopo.",
    )
    spy = RunLearnerSpy(out_of_scope_verdict)
    monkeypatch.setattr("harness_state.learning.agent.run_learner", spy)

    result = synthesize_learnings(
        hub_dir,
        days=7,
        sensor_events_file=events_file,
        write_learnings=True,
    )
    captured = capsys.readouterr()

    assert result["new"] == []
    assert list((hub_dir / "learnings").glob("LRN-*.md")) == []
    assert captured.err.strip() != ""
