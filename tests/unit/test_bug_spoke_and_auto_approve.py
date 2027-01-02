"""Testes unitários para `--spoke` e `--auto-approve` em `harness bug plan` (REQ-BL-03)."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from harness_state.bug import validate_bug_proposal_gate
from harness_state.bug_classification import plan_unified_bug_proposal
from harness_state.bug_parser import BugPlan
from harness_state.capabilities import load_all_capability_nodes
from harness_state.cli_bug import bug_group
from harness_state.models import BugClassification, DriftReport
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    load_change_proposal,
)


def create_minimal_spec_hub(tmp_path: Path) -> Path:
    """Cria um spec-hub mínimo com manifesto e uma capability dona do slackbot."""
    hub_dir = tmp_path / "spec-hub"
    (hub_dir / "changes" / "active").mkdir(parents=True)
    (hub_dir / "changes" / "archive").mkdir(parents=True)
    (hub_dir / "specs").mkdir(parents=True)
    (hub_dir / "products").mkdir(parents=True)
    cap_dir = hub_dir / "capabilities" / "conversational-interface"
    cap_dir.mkdir(parents=True)
    (hub_dir / "manifest.yaml").write_text(
        """version: "1.0"
project: harness
ecosystem: harness
repositories:
  - name: harness-spec-hub
    repo: eduardosan/harness-spec-hub
    role: hub
    language: yaml
    depends_on: []
  - name: agentic-flywheel
    repo: eduardosan/agentic-flywheel
    role: platform
    language: python
    depends_on: ["harness-spec-hub"]
  - name: harness-slack-bot
    repo: eduardosan/harness-slack-bot
    role: service
    language: python
    depends_on: ["agentic-flywheel"]
""",
        encoding="utf-8",
    )
    (cap_dir / "conversational-interface.md").write_text(
        """---
type: capability
capability_id: conversational-interface
product: harness
status: active
version: 0.1.0
phase: 4
depends_on_capabilities: []
code_owners:
- repo: eduardosan/harness-slack-bot
  path: src/slackbot/app.py
  symbols:
  - FlywheelSlackApp
contracts: []
requirements:
- '[[REQ-CI-01]]'
tags:
- capability
---

# Conversational Interface
""",
        encoding="utf-8",
    )
    (cap_dir / "REQ-CI-01.md").write_text(
        """---
type: requirement
req_id: REQ-CI-01
capability: '[[conversational-interface]]'
phase: 4
status: active
contracts: []
test_refs: []
---

# REQ-CI-01
""",
        encoding="utf-8",
    )
    return hub_dir


@pytest.mark.spec("REQ-BL-03")
def test_bug_plan_spoke_pins_wave_and_avoids_unrelated_reqs_for_unowned_spoke(
    tmp_path: Path,
) -> None:
    """Business Rule: --spoke sem capability dona não deve herdar REQ-IDs alheios e --auto-approve força Tipo A/IN_PROGRESS."""
    hub_dir = create_minimal_spec_hub(tmp_path)
    plan = BugPlan(
        title="Dependabot #12: urllib3 breaking advisory",
        summary="Upgrade blocked by breaking change in transitive dependency",
        observed_behavior="CVE-2026-1234 breaking advisory in urllib3",
        expected_behavior="Bump urllib3 to patched version",
        affected_spoke="agentic-flywheel",
        affected_capability="",
        runtime_contract="",
        intake_prompt="Dependabot #12 breaking change",
    )

    bug_path, classification, req_ids = plan_unified_bug_proposal(
        plan=plan,
        spec_hub_dir=hub_dir,
        stack_or_log="breaking change detected",
        auto_approve=True,
    )

    proposal = load_change_proposal(bug_path)
    assert classification == BugClassification.TYPE_A_VIOLATION
    assert req_ids == []
    assert proposal.primary_capability == "unassigned"
    assert proposal.status == "IN_PROGRESS"
    frontmatter, _ = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    assert proposal.bug_classification == BugClassification.TYPE_A_VIOLATION
    assert frontmatter.get("gate2_required") is False
    assert len(proposal.execution_waves) == 1
    assert proposal.execution_waves[0].repo == "eduardosan/agentic-flywheel"
    assert proposal.execution_waves[0].requirements == []


@pytest.mark.spec("REQ-BL-03")
def test_bug_plan_spoke_selects_owning_capability_for_owned_spoke(
    tmp_path: Path,
) -> None:
    """Business Rule: --spoke pertencente a uma capability deve selecioná-la e fixar a onda no repositório do spoke."""
    hub_dir = create_minimal_spec_hub(tmp_path)
    plan = BugPlan(
        title="Dependabot #7: aiohttp",
        summary="Security advisory in aiohttp",
        observed_behavior="Security vulnerability in aiohttp",
        expected_behavior="Update aiohttp",
        affected_spoke="harness-slack-bot",
        affected_capability="",
        runtime_contract="",
        intake_prompt="Dependabot #7 aiohttp",
    )

    bug_path, classification, req_ids = plan_unified_bug_proposal(
        plan=plan,
        spec_hub_dir=hub_dir,
        auto_approve=True,
    )

    proposal = load_change_proposal(bug_path)
    assert classification == BugClassification.TYPE_A_VIOLATION
    assert req_ids == []
    assert proposal.primary_capability == "conversational-interface"
    assert proposal.status == "IN_PROGRESS"
    assert len(proposal.execution_waves) == 1
    assert proposal.execution_waves[0].repo == "eduardosan/harness-slack-bot"


@pytest.mark.spec("REQ-BL-03")
def test_auto_approved_bug_still_enforces_public_contract_anti_drift(
    tmp_path: Path,
) -> None:
    """Business Rule: Bug criado com --auto-approve deve continuar bloqueado se alterar contrato público (anti-drift)."""
    hub_dir = create_minimal_spec_hub(tmp_path)
    plan = BugPlan(
        title="Dependabot #9: certifi",
        summary="Security fix",
        observed_behavior="breaking change in certifi",
        expected_behavior="Safe upgrade",
        affected_spoke="harness-slack-bot",
        affected_capability="",
        runtime_contract="",
    )
    bug_path, _, _ = plan_unified_bug_proposal(
        plan=plan,
        spec_hub_dir=hub_dir,
        auto_approve=True,
    )
    capabilities = [cap for cap, _ in load_all_capability_nodes(hub_dir)]

    clean_report = DriftReport(
        has_drift=False, contract_drifts=[], unowned_symbols=[]
    )
    with patch(
        "harness_state.bug.check_spec_code_drift", return_value=clean_report
    ):
        allowed_clean, reason_clean = validate_bug_proposal_gate(
            bug_path, tmp_path, capabilities
        )
    assert allowed_clean is True
    assert reason_clean == "OK"

    drift_report = DriftReport(
        has_drift=True,
        contract_drifts=["signature changed: foo() -> int"],
        unowned_symbols=[],
    )
    with patch(
        "harness_state.bug.check_spec_code_drift", return_value=drift_report
    ):
        allowed_drift, reason_drift = validate_bug_proposal_gate(
            bug_path, tmp_path, capabilities
        )
    assert allowed_drift is False
    assert "anti-drift" in reason_drift.lower()


@pytest.mark.spec("REQ-BL-03")
def test_cli_bug_plan_auto_approve_and_spoke_json_output(tmp_path: Path) -> None:
    """Business Rule: CLI `harness bug plan --spoke --auto-approve` deve expor spoke/auto_approve no JSON e criar BUG em IN_PROGRESS."""
    hub_dir = create_minimal_spec_hub(tmp_path)
    runner = CliRunner()
    with patch(
        "harness_state.cli_bug.run_bug_plan_learner_check",
        return_value=([], "checked"),
    ):
        result = runner.invoke(
            bug_group,
            [
                "plan",
                "Dependabot #42 urllib3 breaking change",
                "--spec-hub-dir",
                str(hub_dir),
                "--spoke",
                "agentic-flywheel",
                "--auto-approve",
                "--no-create-issue",
            ],
        )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["spoke"] == "agentic-flywheel"
    assert payload["auto_approve"] is True
    assert payload["classification"] == "type_a_violation"
    assert payload["capability"] == "unassigned"
    assert payload["req_ids"] == []
    proposal = load_change_proposal(Path(payload["bug_path"]))
    assert proposal.status == "IN_PROGRESS"
    assert proposal.execution_waves[0].repo == "eduardosan/agentic-flywheel"
