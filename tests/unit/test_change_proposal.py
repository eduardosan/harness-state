"""Testes unitários para criação e carregamento de Change Proposals (REQ-LC-01)."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.change_orchestrator import select_wave
from harness_state.cli import main
from harness_state.models import AffectedCapability, ChangeProposal, ExecutionWave
from harness_state.spec.lifecycle import (
    create_change_proposal,
    extract_yaml_frontmatter,
    get_next_change_id,
    load_change_proposal,
)
from harness_state.spec.proposals import parse_execution_waves


def create_minimal_hub(hub_dir: Path) -> None:
    """Cria um spec-hub mínimo com capability, requisito e manifest.yaml."""
    manifest = {
        "version": "1.0",
        "project": "harness",
        "repositories": [
            {
                "name": "harness-state",
                "repo": "org/harness-state",
                "role": "lib",
                "language": "python",
                "depends_on": [],
            }
        ],
    }
    (hub_dir / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
    )
    cap_dir = hub_dir / "capabilities" / "spec-lifecycle"
    cap_dir.mkdir(parents=True)
    (cap_dir / "spec-lifecycle.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: spec-lifecycle\n"
        "product: harness\n"
        "status: active\n"
        "phase: 2\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        "  - repo: org/harness-state\n"
        "    path: src/harness_state/spec/discovery.py\n"
        "    symbols:\n"
        "      - SpecDiscoveryEngine\n"
        "requirements:\n"
        '  - "[[REQ-LC-01]]"\n'
        "---\n\n"
        "# Spec Lifecycle\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-LC-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-LC-01\n"
        'capability: "[[spec-lifecycle]]"\n'
        "phase: 2\n"
        "status: active\n"
        "---\n\n"
        "# REQ-LC-01: Descoberta semântica de Change Proposals\n\n"
        "Evita criação duplicada de especificações cronológicas.\n",
        encoding="utf-8",
    )


@pytest.mark.spec("REQ-LC-01")
def test_create_change_proposal_in_active_dir(tmp_path: Path) -> None:
    """Business Rule: create_change_proposal deve gerar changes/active/CHG-XXX-<slug>.md com frontmatter válido."""
    create_minimal_hub(tmp_path)
    affected = [
        AffectedCapability(
            capability="spec-lifecycle",
            role="upstream-contract",
            requirements=["REQ-LC-01"],
        )
    ]
    waves = [
        ExecutionWave(
            wave=1,
            capability="spec-lifecycle",
            repo="org/harness-state",
            requirements=["REQ-LC-01"],
            depends_on=[],
            release_gate=False,
            status="PENDING",
        )
    ]

    out_path = create_change_proposal(
        title="Nova regra de descoberta semântica",
        primary_capability="spec-lifecycle",
        spec_hub_dir=tmp_path,
        affected_capabilities=affected,
        execution_waves=waves,
        intent="Adicionar filtro por domínio na descoberta.",
        delta_action="MODIFY_REQ",
        target_req_ids=["REQ-LC-01"],
    )

    assert out_path.parent == tmp_path / "changes" / "active"
    assert out_path.name.startswith("CHG-001-")
    assert out_path.is_file()

    frontmatter, body = extract_yaml_frontmatter(out_path.read_text(encoding="utf-8"))
    assert frontmatter["type"] == "change"
    assert frontmatter["change_id"] == "CHG-001"
    assert frontmatter["change_type"] == "feature"
    assert frontmatter["status"] == "DRAFT"
    assert frontmatter["primary_capability"] == "spec-lifecycle"
    assert len(frontmatter["affected_capabilities"]) == 1
    assert len(frontmatter["execution_waves"]) == 1
    assert "MODIFY_REQ" in body
    assert "REQ-LC-01" in body


@pytest.mark.spec("REQ-LC-01")
def test_load_change_proposal_and_sequential_id(tmp_path: Path) -> None:
    """Business Rule: get_next_change_id deve considerar active e archive e load_change_proposal deve normalizar wikilinks."""
    archive_dir = tmp_path / "changes" / "archive"
    archive_dir.mkdir(parents=True)
    (archive_dir / "CHG-002-archived.md").write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-002\n"
        "change_type: feature\n"
        "status: CONSOLIDATED\n"
        "primary_capability: spec-lifecycle\n"
        "affected_capabilities:\n"
        '  - capability: "[[spec-lifecycle]]"\n'
        "    role: upstream-contract\n"
        "    requirements:\n"
        '      - "[[REQ-LC-01]]"\n'
        "execution_waves: []\n"
        "---\n\n"
        "# CHG-002\n",
        encoding="utf-8",
    )

    assert get_next_change_id(tmp_path, change_type="feature") == "CHG-003"
    assert get_next_change_id(tmp_path, change_type="bug") == "BUG-001"

    loaded = load_change_proposal(archive_dir / "CHG-002-archived.md")
    assert loaded.change_id == "CHG-002"
    assert loaded.status == "CONSOLIDATED"
    assert loaded.affected_capabilities[0].capability == "spec-lifecycle"
    assert loaded.affected_capabilities[0].requirements == ["REQ-LC-01"]


@pytest.mark.spec("REQ-LC-01")
def test_cli_cap_change_detects_modify_req_and_creates_proposal(
    tmp_path: Path,
) -> None:
    """Business Rule: harness cap change deve detectar REQ relacionada, propor MODIFY_REQ e criar CHG em changes/active."""
    create_minimal_hub(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "cap",
            "change",
            "spec-lifecycle",
            "Descoberta semântica de Change Proposals",
            "--spec-hub-dir",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "MODIFY_REQ" in result.output
    assert "CHG-001" in result.output
    active_files = list((tmp_path / "changes" / "active").glob("CHG-001-*.md"))
    assert len(active_files) == 1
    proposal = load_change_proposal(active_files[0])
    assert proposal.primary_capability == "spec-lifecycle"
    assert proposal.status == "DRAFT"
    assert len(proposal.execution_waves) == 1


@pytest.mark.spec("REQ-LC-01")
def test_parse_execution_waves_preserves_explicit_wave_zero() -> None:
    """Business Rule: `wave: 0` (spike) é numeração válida e não pode ser coagido para 1."""
    waves = parse_execution_waves(
        [
            {
                "wave": 0,
                "capability": "bug-lifecycle",
                "repo": "org/harness-state",
                "requirements": ["REQ-BL-018-02"],
                "depends_on": [],
                "release_gate": False,
            },
            {
                "wave": 1,
                "capability": "bug-lifecycle",
                "repo": "org/harness-state",
                "requirements": ["REQ-BL-018-01"],
                "depends_on": [0],
                "release_gate": True,
            },
        ]
    )

    assert [w.wave for w in waves] == [0, 1]
    assert waves[1].depends_on == [0]


@pytest.mark.spec("REQ-LC-01")
def test_parse_execution_waves_falls_back_to_positional_when_wave_missing() -> None:
    """Business Rule: `wave` ausente ou vazio continua caindo no fallback posicional (len+1)."""
    waves = parse_execution_waves(
        [
            {"capability": "bug-lifecycle", "repo": "org/harness-state"},
            {"wave": None, "capability": "bug-lifecycle", "repo": "org/harness-state"},
        ]
    )

    assert [w.wave for w in waves] == [1, 2]


@pytest.mark.spec("REQ-LC-01")
def test_select_wave_zero_returns_spike_wave_not_none() -> None:
    """Business Rule: `select_wave(prop, 0)` devolve a onda de spike; duas ondas não podem colidir em `wave == 1`."""
    waves = parse_execution_waves(
        [
            {"wave": 0, "capability": "bug-lifecycle", "repo": "org/harness-state"},
            {"wave": 1, "capability": "bug-lifecycle", "repo": "org/harness-state", "depends_on": [0]},
        ]
    )
    proposal = ChangeProposal(
        change_id="CHG-999",
        primary_capability="bug-lifecycle",
        execution_waves=waves,
    )

    selected = select_wave(proposal, 0)

    assert selected is not None
    assert selected.wave == 0
    assert len({w.wave for w in proposal.execution_waves}) == 2
