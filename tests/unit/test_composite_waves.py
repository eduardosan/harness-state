"""Testes unitários para ondas topológicas compostas e consolidação (REQ-LC-02)."""

from pathlib import Path

import pytest
import yaml

from harness_state.models import AffectedCapability, CodeOwnerRef, ExecutionWave
from harness_state.spec.lifecycle import (
    create_change_proposal,
    load_change_proposal,
    record_wave_completion,
)
from harness_state.spec.waves import (
    CyclicDependencyError,
    calculate_composite_waves,
    detect_dag_cycles,
)


@pytest.mark.spec("REQ-LC-02")
def test_single_capability_multi_repo_sets_release_gate() -> None:
    """Business Rule: Mesma capability atravessando lib e app deve ordenar upstream -> downstream com release_gate=True."""
    affected = [
        AffectedCapability(
            capability="quality-gates",
            role="upstream-contract",
            requirements=["REQ-QG-01"],
        )
    ]
    capability_dag = {"quality-gates": []}
    repo_dag = {"repo-lib": [], "repo-app": ["repo-lib"]}
    code_owners_map = {
        "quality-gates": [
            CodeOwnerRef(repo="org/repo-app", path="app.py"),
            CodeOwnerRef(repo="org/repo-lib", path="lib.py"),
        ]
    }

    waves = calculate_composite_waves(
        affected_capabilities=affected,
        capability_dag=capability_dag,
        repo_dag=repo_dag,
        code_owners_map=code_owners_map,
    )

    assert len(waves) == 2
    assert waves[0].wave == 1
    assert waves[0].repo == "org/repo-lib"
    assert waves[0].depends_on == []
    assert waves[0].release_gate is False
    assert waves[0].status == "PENDING"

    assert waves[1].wave == 2
    assert waves[1].repo == "org/repo-app"
    assert waves[1].depends_on == [1]
    assert waves[1].release_gate is True
    assert waves[1].status == "BLOCKED"


@pytest.mark.spec("REQ-LC-02")
def test_multi_capability_same_repo_skips_release_gate() -> None:
    """Business Rule: Duas capabilities dependentes no mesmo repo devem ser ordenadas com release_gate=False."""
    affected = [
        AffectedCapability(
            capability="cap-downstream",
            role="downstream-consumer",
            requirements=["REQ-DS-01"],
        ),
        AffectedCapability(
            capability="cap-upstream",
            role="upstream-contract",
            requirements=["REQ-US-01"],
        ),
    ]
    capability_dag = {
        "cap-upstream": [],
        "cap-downstream": ["cap-upstream"],
    }
    repo_dag = {"repo-core": []}
    code_owners_map = {
        "cap-upstream": [CodeOwnerRef(repo="org/repo-core", path="src/up.py")],
        "cap-downstream": [CodeOwnerRef(repo="org/repo-core", path="src/down.py")],
    }

    waves = calculate_composite_waves(
        affected_capabilities=affected,
        capability_dag=capability_dag,
        repo_dag=repo_dag,
        code_owners_map=code_owners_map,
    )

    assert len(waves) == 2
    assert waves[0].capability == "cap-upstream"
    assert waves[0].depends_on == []
    assert waves[0].release_gate is False

    assert waves[1].capability == "cap-downstream"
    assert waves[1].depends_on == [1]
    assert waves[1].release_gate is False


@pytest.mark.spec("REQ-LC-02")
def test_multi_capability_multi_repo_composite_dag() -> None:
    """Business Rule: DAG composto deve ordenar pares (capability, repo) marcando release_gate=True apenas em bordas cross-repo."""
    affected = [
        AffectedCapability(
            capability="cap-a", role="upstream-contract", requirements=["REQ-A-01"]
        ),
        AffectedCapability(
            capability="cap-b", role="downstream-consumer", requirements=["REQ-B-01"]
        ),
        AffectedCapability(
            capability="cap-c", role="downstream-consumer", requirements=["REQ-C-01"]
        ),
    ]
    capability_dag = {
        "cap-a": [],
        "cap-b": ["cap-a"],
        "cap-c": ["cap-b"],
    }
    repo_dag = {
        "repo-1": [],
        "repo-2": ["repo-1"],
    }
    code_owners_map = {
        "cap-a": [CodeOwnerRef(repo="org/repo-1", path="a.py")],
        "cap-b": [CodeOwnerRef(repo="org/repo-2", path="b.py")],
        "cap-c": [CodeOwnerRef(repo="org/repo-2", path="c.py")],
    }

    waves = calculate_composite_waves(
        affected_capabilities=affected,
        capability_dag=capability_dag,
        repo_dag=repo_dag,
        code_owners_map=code_owners_map,
    )

    assert [(w.capability, w.repo) for w in waves] == [
        ("cap-a", "org/repo-1"),
        ("cap-b", "org/repo-2"),
        ("cap-c", "org/repo-2"),
    ]
    assert waves[0].release_gate is False
    assert waves[1].depends_on == [1]
    assert waves[1].release_gate is True
    assert waves[2].depends_on == [2]
    assert waves[2].release_gate is False


@pytest.mark.spec("REQ-LC-02")
def test_cycle_detection_fails_fast() -> None:
    """Business Rule: Ciclos em capability_dag, repo_dag ou no DAG composto devem falhar imediatamente com erro descritivo."""
    assert detect_dag_cycles({"a": ["b"], "b": ["a"]}) != []
    assert detect_dag_cycles({"a": ["b"], "b": []}) == []

    affected = [
        AffectedCapability(capability="cap-a", requirements=[]),
        AffectedCapability(capability="cap-b", requirements=[]),
    ]
    owners = {
        "cap-a": [CodeOwnerRef(repo="org/repo-1", path="a.py")],
        "cap-b": [CodeOwnerRef(repo="org/repo-2", path="b.py")],
    }

    # Ciclo em capability_dag
    with pytest.raises(CyclicDependencyError, match="cap-a"):
        calculate_composite_waves(
            affected,
            {"cap-a": ["cap-b"], "cap-b": ["cap-a"]},
            {"repo-1": [], "repo-2": []},
            owners,
        )

    # Ciclo em repo_dag
    with pytest.raises(CyclicDependencyError, match="repo-1"):
        calculate_composite_waves(
            affected,
            {"cap-a": [], "cap-b": []},
            {"repo-1": ["repo-2"], "repo-2": ["repo-1"]},
            owners,
        )

    # Ciclo somente no DAG composto: cap-b depende de cap-a, mas repo-1 depende de repo-2
    with pytest.raises(CyclicDependencyError, match="composto"):
        calculate_composite_waves(
            affected,
            {"cap-a": [], "cap-b": ["cap-a"]},
            {"repo-1": ["repo-2"], "repo-2": []},
            owners,
        )


@pytest.mark.spec("REQ-LC-02")
def test_intermediate_wave_freezes_without_consolidation(tmp_path: Path) -> None:
    """Business Rule: Onda intermediária deve gravar FROZEN/WAVE_MERGED sem arquivar nem consolidar; última onda consolida tudo."""
    manifest = {
        "version": "1.0",
        "project": "harness",
        "repositories": [
            {"name": "repo-1", "repo": "org/repo-1", "role": "lib", "language": "python", "depends_on": []},
            {"name": "repo-2", "repo": "org/repo-2", "role": "app", "language": "python", "depends_on": ["repo-1"]},
        ],
    }
    (tmp_path / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
    )

    cap_a = tmp_path / "capabilities" / "cap-a"
    cap_a.mkdir(parents=True)
    (cap_a / "cap-a.md").write_text(
        "---\ntype: capability\ncapability_id: cap-a\nstatus: planned\nphase: 1\nrequirements:\n  - \"[[REQ-A-01]]\"\n---\n# Cap A\n",
        encoding="utf-8",
    )
    (cap_a / "REQ-A-01.md").write_text(
        "---\ntype: requirement\nreq_id: REQ-A-01\ncapability: \"[[cap-a]]\"\nphase: 1\nstatus: planned\n---\n# REQ-A-01\n",
        encoding="utf-8",
    )

    cap_b = tmp_path / "capabilities" / "cap-b"
    cap_b.mkdir(parents=True)
    (cap_b / "cap-b.md").write_text(
        "---\ntype: capability\ncapability_id: cap-b\nstatus: planned\nphase: 2\nrequirements:\n  - \"[[REQ-B-01]]\"\n---\n# Cap B\n",
        encoding="utf-8",
    )
    (cap_b / "REQ-B-01.md").write_text(
        "---\ntype: requirement\nreq_id: REQ-B-01\ncapability: \"[[cap-b]]\"\nphase: 2\nstatus: planned\n---\n# REQ-B-01\n",
        encoding="utf-8",
    )

    change_path = create_change_proposal(
        title="Evolução cross-repo",
        primary_capability="cap-a",
        spec_hub_dir=tmp_path,
        affected_capabilities=[
            AffectedCapability(
                capability="cap-a", role="upstream-contract", requirements=["REQ-A-01"]
            ),
            AffectedCapability(
                capability="cap-b", role="downstream-consumer", requirements=["REQ-B-01"]
            ),
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="cap-a",
                repo="org/repo-1",
                requirements=["REQ-A-01"],
                depends_on=[],
                release_gate=False,
                status="PENDING",
            ),
            ExecutionWave(
                wave=2,
                capability="cap-b",
                repo="org/repo-2",
                requirements=["REQ-B-01"],
                depends_on=[1],
                release_gate=True,
                status="BLOCKED",
            ),
        ],
    )

    # Concluir onda 1 (intermediária)
    mid = record_wave_completion(change_path, wave_number=1, spec_hub_dir=tmp_path)
    assert mid.wave_status == "FROZEN"
    assert mid.lifecycle_event == "WAVE_MERGED"
    assert mid.is_final_wave is False
    assert mid.consolidated is False
    assert mid.should_close_origin_issue is False
    assert mid.unblocked_waves == [2]
    assert change_path.is_file()
    assert not (tmp_path / "changes" / "archive" / change_path.name).exists()

    mid_proposal = load_change_proposal(change_path)
    assert mid_proposal.execution_waves[0].status == "FROZEN"
    assert mid_proposal.execution_waves[1].status == "PENDING"
    assert "status: planned" in (cap_a / "REQ-A-01.md").read_text(encoding="utf-8")

    # Concluir onda 2 (final)
    final = record_wave_completion(change_path, wave_number=2, spec_hub_dir=tmp_path)
    assert final.wave_status == "FROZEN"
    assert final.lifecycle_event == "CHANGE_CONSOLIDATED"
    assert final.is_final_wave is True
    assert final.consolidated is True
    assert final.should_close_origin_issue is True
    assert not change_path.exists()

    archived_path = tmp_path / "changes" / "archive" / change_path.name
    assert archived_path.is_file()
    archived_proposal = load_change_proposal(archived_path)
    assert archived_proposal.status == "CONSOLIDATED"

    assert (tmp_path / "catalog.yaml").is_file()
    assert (tmp_path / "Dashboard.base").is_file()
    assert "status: active" in (cap_a / "REQ-A-01.md").read_text(encoding="utf-8")
    assert "status: active" in (cap_b / "REQ-B-01.md").read_text(encoding="utf-8")
    assert archived_path.stem in (cap_a / "REQ-A-01.md").read_text(encoding="utf-8")
    assert archived_path.stem in (cap_b / "REQ-B-01.md").read_text(encoding="utf-8")
