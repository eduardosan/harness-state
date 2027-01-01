"""Testes unitários do orquestrador local `ChangeProposal` e CLI `harness change`."""

import asyncio
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state.change_orchestrator import (
    approve_change_proposal,
    continue_change_proposal,
    finish_change_wave,
    get_next_runnable_wave,
    run_change_wave,
    verify_change_wave,
)
from harness_state.cli import main
from harness_state.client import InMemoryStateStore, redis_change_key
from harness_state.models import (
    AffectedCapability,
    ChangeProposal,
    ExecutionWave,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.roles import AgentRole
from harness_state.spec.lifecycle import create_change_proposal, load_change_proposal


def setup_sample_hub_and_spoke(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Cria spec-hub mínimo e spoke com módulo + teste `@pytest.mark.spec`."""
    hub_dir = tmp_path / "demo-spec-hub"
    cap_dir = hub_dir / "capabilities" / "core"
    cap_dir.mkdir(parents=True)
    (cap_dir / "core.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: core\n"
        "status: active\n"
        "code_owners:\n"
        "- repo: org/demo-spoke\n"
        "  path: src/pkg/app.py\n"
        "  symbols:\n"
        "  - greet\n"
        "contracts:\n"
        "- symbol: demo-spoke:src/pkg/app.py::greet\n"
        "  signature: '(name: str) -> str'\n"
        "requirements:\n"
        "- '[[REQ-CORE-01]]'\n"
        "---\n\n# Core\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-CORE-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-CORE-01\n"
        "capability: core\n"
        "status: active\n"
        "---\n\n# REQ-CORE-01\n",
        encoding="utf-8",
    )

    spoke_dir = tmp_path / "demo-spoke"
    (spoke_dir / "src" / "pkg").mkdir(parents=True)
    (spoke_dir / "src" / "pkg" / "app.py").write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    (spoke_dir / "tests").mkdir(parents=True)
    (spoke_dir / "tests" / "test_app.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.spec('REQ-CORE-01')\n"
        "def test_greet() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )

    change_path = create_change_proposal(
        title="Adicionar saudação",
        primary_capability="core",
        spec_hub_dir=hub_dir,
        affected_capabilities=[
            AffectedCapability(
                capability="core",
                role="upstream-contract",
                requirements=["REQ-CORE-01"],
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="core",
                repo="org/demo-spoke",
                requirements=["REQ-CORE-01"],
                depends_on=[],
                status="PENDING",
            ),
            ExecutionWave(
                wave=2,
                capability="core",
                repo="org/demo-spoke",
                requirements=["REQ-CORE-01"],
                depends_on=[1],
                status="BLOCKED",
            ),
        ],
        change_id="CHG-006",
    )
    return hub_dir, spoke_dir, change_path


@pytest.mark.spec("REQ-LC-01")
def test_run_change_wave_blocks_draft_proposal_at_gate_2(tmp_path: Path) -> None:
    """Business Rule: ChangeProposal em DRAFT não executa sem aprovação humana no Gate 2."""
    hub_dir, _spoke_dir, change_path = setup_sample_hub_and_spoke(tmp_path)

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
    )

    assert result["blocked"] is True
    assert "Gate 2" in result["gate_waiting"]


class RecordingRoleExecutor:
    """Executor de papéis determinístico para testes."""

    def __init__(self) -> None:
        self.called_roles: list[AgentRole] = []

    def __call__(self, role: AgentRole, brief: str, _dir: Path) -> str:
        self.called_roles.append(role)
        return f"ok:{role.value}:{len(brief)}"


@pytest.mark.spec("REQ-LC-02")
def test_approve_run_verify_continue_and_finish_lifecycle(tmp_path: Path) -> None:
    """Business Rule: Ciclo completo aprova, emite lockfile, respeita ondas, congela e consolida."""
    hub_dir, spoke_dir, change_path = setup_sample_hub_and_spoke(tmp_path)

    approved = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_repo="org/demo-spec-hub",
        spec_hub_sha="deadbeef",
    )
    assert approved["status"] == "APPROVED"
    assert approved["active_waves"] == [1]
    lock_path = spoke_dir / ".harness" / "spec-lock.json"
    assert lock_path.is_file()
    lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    assert lock_data["spec_hub_repo"] == "org/demo-spec-hub"
    assert lock_data["req_ids"] == ["REQ-CORE-01"]
    assert len(lock_data["sha256"]) == 64

    role_exec = RecordingRoleExecutor()
    runner = PydanticCoderRunner(
        role_executor=role_exec,
        include_test_engineer=False,
        enforce_fail_first=False,
    )
    run_res = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
    )
    assert run_res["blocked"] is False
    assert run_res["wave"] == 1
    assert AgentRole.CODER in role_exec.called_roles

    verify_ok = verify_change_wave(change_path, hub_dir, tmp_path, wave_number=1)
    assert verify_ok["passed"] is True
    assert verify_ok["contracts_passed"] is True
    assert verify_ok["traceability_passed"] is True

    # Quebra contrato AST para confirmar falha determinística
    (spoke_dir / "src" / "pkg" / "app.py").write_text(
        "def greet(name: int) -> str:\n    return str(name)\n",
        encoding="utf-8",
    )
    verify_bad = verify_change_wave(change_path, hub_dir, tmp_path, wave_number=1)
    assert verify_bad["passed"] is False
    assert verify_bad["contracts_passed"] is False

    # Restaura contrato e finaliza wave 1 (congela sem consolidar)
    (spoke_dir / "src" / "pkg" / "app.py").write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    w1_outcome = finish_change_wave(change_path, hub_dir, wave_number=1)
    assert w1_outcome["wave_status"] == "FROZEN"
    assert w1_outcome["consolidated"] is False
    assert w1_outcome["unblocked_waves"] == [2]

    proposal_after_w1 = load_change_proposal(change_path)
    next_wave = get_next_runnable_wave(proposal_after_w1)
    assert next_wave is not None and next_wave.wave == 2

    resumed = continue_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
    )
    assert resumed["wave"] == 2

    w2_outcome = finish_change_wave(change_path, hub_dir, wave_number=2)
    assert w2_outcome["consolidated"] is True
    assert w2_outcome["is_final_wave"] is True
    assert not change_path.exists()
    assert (hub_dir / "changes" / "archive" / change_path.name).is_file()


@pytest.mark.spec("REQ-LC-02")
def test_in_memory_store_change_key_and_wave_updates() -> None:
    """Business Rule: StateStore persiste ChangeProposal em `change:<id>` preservando API legada."""
    assert redis_change_key("", "CHG-006") == "change:CHG-006"
    assert redis_change_key("harness", "CHG-006") == "change:harness:CHG-006"

    change = ChangeProposal(
        change_id="CHG-006",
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
                wave=1,
                capability="spec-lifecycle",
                repo="org/harness-state",
                requirements=["REQ-LC-02"],
                depends_on=[],
                status="PENDING",
            )
        ],
    )

    store = InMemoryStateStore()
    asyncio.run(
        store.save_change(
            change, ecosystem="harness", spec_hub_sha="abc123", products=["harness"]
        )
    )
    loaded = asyncio.run(store.get_change("CHG-006", ecosystem="harness"))
    assert loaded is not None
    assert loaded["spec_hub_sha"] == "abc123"
    assert loaded["waves"]["wave-1"]["status"] == "PENDING"

    updated = asyncio.run(
        store.update_change_wave(
            "CHG-006",
            1,
            "READY",
            ecosystem="harness",
            pr_number=42,
            pr_url="https://github.com/org/harness-state/pull/42",
        )
    )
    assert updated is not None
    assert updated["waves"]["wave-1"]["status"] == "READY"
    assert updated["waves"]["wave-1"]["pr_number"] == 42


@pytest.mark.spec("REQ-LC-01")
def test_cli_change_group_status_approve_verify_and_finish(tmp_path: Path) -> None:
    """Business Rule: Grupo CLI `harness change` expõe status, approve, verify e finish."""
    hub_dir, _spoke_dir, _change_path = setup_sample_hub_and_spoke(tmp_path)
    runner = CliRunner()

    status_res = runner.invoke(
        main,
        ["change", "status", "CHG-006", "--spec-hub-dir", str(hub_dir), "--json-output"],
    )
    assert status_res.exit_code == 0, status_res.output
    assert json.loads(status_res.output)["change_id"] == "CHG-006"

    approve_res = runner.invoke(
        main,
        [
            "change",
            "approve",
            "CHG-006",
            "--spec-hub-dir",
            str(hub_dir),
            "--workspace-root",
            str(tmp_path),
        ],
    )
    assert approve_res.exit_code == 0, approve_res.output
    assert json.loads(approve_res.output)["status"] == "APPROVED"

    verify_res = runner.invoke(
        main,
        [
            "change",
            "verify",
            "CHG-006",
            "--spec-hub-dir",
            str(hub_dir),
            "--workspace-root",
            str(tmp_path),
            "--json-output",
        ],
    )
    assert verify_res.exit_code == 0, verify_res.output
    assert json.loads(verify_res.output)["passed"] is True

    finish_res = runner.invoke(
        main,
        ["change", "finish", "CHG-006", "--spec-hub-dir", str(hub_dir), "--wave", "1"],
    )
    assert finish_res.exit_code == 0, finish_res.output
    assert json.loads(finish_res.output)["wave_status"] == "FROZEN"


@pytest.mark.spec("REQ-LC-02")
def test_finish_change_wave_blocks_final_consolidation_on_contract_drift_when_workspace_present(
    tmp_path: Path,
) -> None:
    """Business Rule: finish_change_wave deve bloquear consolidação final quando spoke local apresenta CONTRACT_DRIFT e permitir quando corrigido por emenda AST."""
    hub_dir, spoke_dir, change_path = setup_sample_hub_and_spoke(tmp_path)
    app_file = spoke_dir / "src" / "pkg" / "app.py"
    app_file.write_text(
        "def greet(name: str, excited: bool = False) -> str:\n"
        "    return f'hi {name}'\n",
        encoding="utf-8",
    )

    w1_outcome = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=1,
        workspace_root=tmp_path,
    )
    assert w1_outcome["consolidated"] is False

    with pytest.raises(ValueError, match="verify-contracts|CONTRACT_DRIFT"):
        finish_change_wave(
            change_path=change_path,
            spec_hub_dir=hub_dir,
            wave_number=2,
            workspace_root=tmp_path,
        )
    assert change_path.is_file()

    # Quando o Change Proposal inclui emenda AST corrigindo a assinatura, consolida.
    existing = change_path.read_text(encoding="utf-8").rstrip()
    change_path.write_text(
        f"{existing}\n\n"
        "## Emenda AST (Code → Spec)\n\n"
        "```yaml\n"
        "contracts:\n"
        "- kind: CONTRACT_DRIFT\n"
        "  capability_id: core\n"
        "  symbol: demo-spoke:src/pkg/app.py::greet\n"
        "  old_signature: '(name: str) -> str'\n"
        "  new_signature: '(name: str, excited: bool = False) -> str'\n"
        "  file_path: src/pkg/app.py\n"
        "```\n",
        encoding="utf-8",
    )
    outcome = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=2,
        workspace_root=tmp_path,
    )
    assert outcome["consolidated"] is True
    assert not change_path.exists()

