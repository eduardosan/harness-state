"""Testes unitários para .harness/spec-lock.json read-only e trava de consolidação (REQ-LC-02)."""

import json
from pathlib import Path

import pytest

from harness_state.models import AffectedCapability, ChangeProposal, ExecutionWave
from harness_state.spec.lifecycle import (
    consolidate_change_proposal,
    create_change_proposal,
    enrich_spec_lockfile,
    generate_spec_lockfile,
    write_spec_lockfile,
)


@pytest.mark.spec("REQ-LC-02")
def test_generate_spec_lockfile_read_only_metadata(tmp_path: Path) -> None:
    """Business Rule: generate_spec_lockfile deve emitir metadados read-only com SHA do Spec Hub e gravação em .harness/spec-lock.json."""
    change = ChangeProposal(
        change_id="CHG-001",
        change_type="feature",
        status="APPROVED",
        primary_capability="spec-lifecycle",
        affected_capabilities=[
            AffectedCapability(
                capability="spec-lifecycle",
                role="upstream-contract",
                requirements=["REQ-LC-02"],
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=3,
                capability="spec-lifecycle",
                repo="org/harness-state",
                requirements=["REQ-LC-02"],
                depends_on=[2],
                release_gate=False,
                status="PENDING",
            )
        ],
    )
    wave = change.execution_waves[0]

    lockfile = generate_spec_lockfile(change, wave, spec_hub_sha="abc123def456")

    assert lockfile["read_only"] is True
    assert lockfile["spec_hub_sha"] == "abc123def456"
    assert lockfile["change_id"] == "CHG-001"
    assert lockfile["wave"] == 3
    assert lockfile["capability"] == "spec-lifecycle"
    assert lockfile["repo"] == "org/harness-state"
    assert lockfile["requirements"] == ["REQ-LC-02"]
    assert lockfile["release_gate"] is False
    assert lockfile["affected_capabilities"] == ["spec-lifecycle"]

    out_path = write_spec_lockfile(tmp_path / "spoke", lockfile)
    assert out_path == tmp_path / "spoke" / ".harness" / "spec-lock.json"
    assert out_path.is_file()
    persisted = json.loads(out_path.read_text(encoding="utf-8"))
    assert persisted == lockfile


@pytest.mark.spec("REQ-LC-02")
def test_consolidate_change_proposal_rejects_pending_waves(tmp_path: Path) -> None:
    """Business Rule: consolidate_change_proposal deve recusar consolidação prematura enquanto houver ondas não congeladas."""
    change_path = create_change_proposal(
        title="Mudança em andamento",
        primary_capability="spec-lifecycle",
        spec_hub_dir=tmp_path,
        affected_capabilities=[
            AffectedCapability(
                capability="spec-lifecycle",
                role="upstream-contract",
                requirements=["REQ-LC-02"],
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo="org/harness-state",
                requirements=["REQ-LC-02"],
                depends_on=[],
                status="FROZEN",
            ),
            ExecutionWave(
                wave=2,
                capability="quality-gates",
                repo="org/agentic-flywheel",
                requirements=["REQ-QG-01"],
                depends_on=[1],
                release_gate=True,
                status="PENDING",
            ),
        ],
    )

    with pytest.raises(ValueError, match="onda"):
        consolidate_change_proposal(change_path, tmp_path)
    assert change_path.is_file()
    assert not (tmp_path / "changes" / "archive" / change_path.name).exists()


@pytest.mark.spec("REQ-LC-02")
def test_enrich_spec_lockfile_adds_contracts_upstream_sha_and_digest(
    tmp_path: Path,
) -> None:
    """Business Rule: enrich_spec_lockfile inclui spec_hub_repo, contracts, upstream_contracts_sha e sha256."""
    hub_dir = tmp_path / "hub"
    up_dir = hub_dir / "capabilities" / "upstream-cap"
    down_dir = hub_dir / "capabilities" / "downstream-cap"
    up_dir.mkdir(parents=True)
    down_dir.mkdir(parents=True)
    (up_dir / "upstream-cap.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: upstream-cap\n"
        "contracts:\n"
        "- symbol: 'repo:src/up.py::base_fn'\n"
        "  signature: '() -> str'\n"
        "---\n",
        encoding="utf-8",
    )
    (down_dir / "downstream-cap.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: downstream-cap\n"
        "depends_on_capabilities:\n"
        "- '[[upstream-cap]]'\n"
        "contracts:\n"
        "- symbol: 'repo:src/down.py::child_fn'\n"
        "  signature: '(x: int) -> bool'\n"
        "---\n",
        encoding="utf-8",
    )
    change = ChangeProposal(
        change_id="CHG-006",
        change_type="feature",
        status="APPROVED",
        primary_capability="downstream-cap",
        affected_capabilities=[
            AffectedCapability(
                capability="downstream-cap",
                role="upstream-contract",
                requirements=["REQ-LC-02"],
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="downstream-cap",
                repo="org/repo",
                requirements=["REQ-LC-02"],
                depends_on=[],
                required_release="harness-state>=1.2.46",
                status="PENDING",
            )
        ],
    )
    base_lock = generate_spec_lockfile(change, change.execution_waves[0], "sha123")
    enriched = enrich_spec_lockfile(
        base_lock,
        spec_hub_dir=hub_dir,
        spec_hub_repo="org/hub",
    )
    assert enriched["spec_hub_repo"] == "org/hub"
    assert enriched["depends_on_waves"] == []
    assert enriched["req_ids"] == ["REQ-LC-02"]
    assert enriched["required_releases"] == [{"requirement": "harness-state>=1.2.46"}]
    assert len(enriched["contracts"]) == 1
    assert enriched["contracts"][0]["symbol"] == "repo:src/down.py::child_fn"
    assert len(enriched["upstream_contracts_sha"]) == 64
    assert len(enriched["sha256"]) == 64
    assert enriched["sha256"] != base_lock["sha256"]
