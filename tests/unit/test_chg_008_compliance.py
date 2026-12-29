"""Testes de conformidade CHG-008: consolidação de lógica no harness-state e CI."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from harness_state.bug import (
    BugGateBlockedError,
    create_bug_proposal,
    finish_bug_proposal,
    resolve_container_name_for_spoke,
    resolve_flow_containers_for_spoke,
)
from harness_state.capabilities import load_all_products
from harness_state.cli import STANDALONE_FALLBACK_SUBCOMMANDS, main
from harness_state.flywheel import FLYWHEEL_PYPROJECT_TEMPLATE
from harness_state.models import (
    BugClassification,
    ChangeProposal,
    EscapeStage,
)
from harness_state.runtimes.roles import resolve_default_rca_guidelines_path
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)


def build_sample_capability(hub_dir: Path, cap_id: str = "billing") -> None:
    """Cria uma Living Capability mínima e seu REQ para testes."""
    cap_dir = hub_dir / "capabilities" / cap_id
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / f"{cap_id}.md").write_text(
        "---\n"
        f"capability_id: {cap_id}\n"
        "product: demo\n"
        "status: active\n"
        'version: "1.0.0"\n'
        "drift: false\n"
        "capability_hotspot: false\n"
        "depends_on_capabilities: []\n"
        "code_owners: []\n"
        "contracts: []\n"
        "requirements:\n"
        '  - "[[REQ-BL-01]]"\n'
        "---\n\n# Billing\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-BL-01.md").write_text(
        "---\n"
        "req_id: REQ-BL-01\n"
        f"capability: {cap_id}\n"
        "status: verified\n"
        "contracts: []\n"
        "test_refs: []\n"
        "last_change: CHG-001\n"
        "---\n\n# REQ-BL-01\n\n## Cenários Executáveis (Gherkin)\n",
        encoding="utf-8",
    )


def build_spec_test_file(repo_dir: Path, req_id: str = "REQ-BL-01") -> None:
    """Cria um teste unitário anotado com @pytest.mark.spec para Traceability Gate."""
    test_dir = repo_dir / "tests" / "unit"
    test_dir.mkdir(parents=True, exist_ok=True)
    (test_dir / "test_billing.py").write_text(
        "import pytest\n\n\n"
        f'@pytest.mark.spec("{req_id}")\n'
        "def test_billing_rule() -> None:\n"
        '    """Business Rule: Teste de rastreabilidade do requisito."""\n'
        "    assert True\n",
        encoding="utf-8",
    )


@pytest.mark.spec("REQ-BL-01")
def test_change_proposal_supports_bug_metadata_fields() -> None:
    """Business Rule: ChangeProposal tipa issue_ref, origin_spoke, delta e test_refs."""
    proposal = ChangeProposal(
        change_id="BUG-105",
        change_type="bug",
        primary_capability="billing",
        issue_ref="example-org/billing#105",
        origin_spoke="billing",
        delta={"operation": "ADD_REGRESSION_SCENARIO", "target_req": "REQ-BL-01"},
        test_refs=["billing:tests/unit/test_billing.py::test_billing_rule"],
    )
    assert proposal.issue_ref == "example-org/billing#105"
    assert proposal.origin_spoke == "billing"
    assert proposal.delta["target_req"] == "REQ-BL-01"
    assert proposal.test_refs == [
        "billing:tests/unit/test_billing.py::test_billing_rule"
    ]

    default_proposal = ChangeProposal(
        change_id="CHG-001",
        primary_capability="billing",
    )
    assert default_proposal.issue_ref is None
    assert default_proposal.origin_spoke is None
    assert default_proposal.delta == {}
    assert default_proposal.test_refs == []


@pytest.mark.spec("REQ-CR-01")
def test_load_all_products_supports_markdown_and_prefers_md_over_yaml(
    tmp_path: Path,
) -> None:
    """Business Rule: load_all_products carrega products/*.md com prioridade sobre .yaml."""
    products_dir = tmp_path / "products"
    products_dir.mkdir(parents=True)
    (products_dir / "harness.yaml").write_text(
        "version: '1.0'\n"
        "product_id: harness\n"
        "name: Harness Legacy\n"
        "capabilities: [legacy-cap]\n",
        encoding="utf-8",
    )
    (products_dir / "harness.md").write_text(
        "---\n"
        "type: product\n"
        "product_id: harness\n"
        "name: Harness v2\n"
        "repositories:\n"
        "  - eduardosan/harness-state\n"
        "capabilities:\n"
        '  - "[[agent-runtime]]"\n'
        '  - "[[bug-lifecycle]]"\n'
        "---\n\n# Harness\n",
        encoding="utf-8",
    )
    products = load_all_products(tmp_path)
    assert len(products) == 1
    prod, path = products[0]
    assert path.suffix == ".md"
    assert prod.product_id == "harness"
    assert prod.name == "Harness v2"
    assert prod.capabilities == ["agent-runtime", "bug-lifecycle"]


@pytest.mark.spec("REQ-AR-01")
def test_default_rca_guidelines_is_packaged_and_contains_escape_stage() -> None:
    """Business Rule: rca_guidelines.md é empacotado em catalog/prompts com escape_stage."""
    rca_path = resolve_default_rca_guidelines_path()
    assert rca_path is not None
    assert rca_path.is_file()
    assert "catalog" in rca_path.parts
    text = rca_path.read_text(encoding="utf-8")
    for stage in EscapeStage:
        assert stage.value in text


@pytest.mark.spec("REQ-BL-01")
def test_bug_container_resolution_uses_provided_mapping_without_hardcoding() -> None:
    """Business Rule: Resolução de containers de bug não contém serviços hardcoded de clientes."""
    assert (
        resolve_container_name_for_spoke(
            "billing-api", container_map={"billing-api": "prod-billing-api"}
        )
        == "prod-billing-api"
    )
    assert resolve_container_name_for_spoke("unknown-svc") == "unknown-svc"
    assert resolve_flow_containers_for_spoke(
        "billing-api",
        container_map={"billing-api": "prod-billing-api"},
        companion_containers=["gateway-runtime"],
    ) == ["prod-billing-api", "gateway-runtime"]


@pytest.mark.spec("REQ-BL-01")
def test_finish_bug_proposal_protects_intermediate_wave_and_promotes_on_final_wave(
    tmp_path: Path,
) -> None:
    """Business Rule: Ondas intermediárias gravam FROZEN sem arquivar; onda final consolida e promove prompts."""
    hub_dir = tmp_path / "hub"
    repo_dir = tmp_path / "spoke"
    build_sample_capability(hub_dir)
    build_spec_test_file(repo_dir)

    bug_path = create_bug_proposal(
        title="Multi-wave bug",
        primary_capability="billing",
        classification=BugClassification.TYPE_A_VIOLATION,
        spec_hub_dir=hub_dir,
        req_ids=["REQ-BL-01"],
    )
    frontmatter, body = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    frontmatter["prompts"] = ["billing/system"]
    frontmatter["execution_waves"] = [
        {
            "wave": 1,
            "capability": "billing",
            "repo": "example-org/sdk",
            "requirements": ["REQ-BL-01"],
            "depends_on": [],
            "release_gate": True,
            "status": "PENDING",
        },
        {
            "wave": 2,
            "capability": "billing",
            "repo": "example-org/app",
            "requirements": ["REQ-BL-01"],
            "depends_on": [1],
            "release_gate": False,
            "status": "BLOCKED",
        },
    ]
    bug_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8"
    )

    mid_result = finish_bug_proposal(
        bug_path=bug_path,
        spec_hub_dir=hub_dir,
        repo_dir=repo_dir,
        escape_stage=EscapeStage.TEST_GAP,
        ishikawa_axis="Método",
        root_cause_category="missing_edge_case",
        proposed_prevention="Adicionar teste de borda.",
        wave_number=1,
        emit_es_telemetry=False,
    )
    assert mid_result["consolidated"] is False
    assert mid_result["should_close_origin_issue"] is False
    assert mid_result["wave_status"] == "FROZEN"
    assert mid_result["lifecycle_event"] == "WAVE_MERGED"
    assert bug_path.is_file()

    captured_events: list[dict[str, Any]] = []
    fake_outcome = type("Outcome", (), {"promoted": ["billing/system"], "errors": [], "blocked": False})()
    with (
        patch(
            "harness_state.prompt_promotion.promote_prompts_to_production",
            return_value=fake_outcome,
        ) as promote_mock,
        patch(
            "harness_state.bug.send_bug_telemetry_to_es",
            return_value=True,
        ) as es_mock,
    ):
        final_result = finish_bug_proposal(
            bug_path=bug_path,
            spec_hub_dir=hub_dir,
            repo_dir=repo_dir,
            escape_stage=EscapeStage.TEST_GAP,
            ishikawa_axis="Método",
            root_cause_category="missing_edge_case",
            proposed_prevention="Adicionar teste de borda.",
            wave_number=2,
            pr_number=99,
            telemetry_sink=captured_events.append,
        )

    assert final_result["consolidated"] is True
    assert final_result["should_close_origin_issue"] is True
    assert not bug_path.exists()
    assert Path(final_result["archived_path"]).is_file()
    promote_mock.assert_called_once_with(["billing/system"])
    es_mock.assert_called_once()
    assert len(captured_events) == 1


@pytest.mark.spec("REQ-BL-01")
def test_finish_bug_proposal_blocks_when_prompt_promotion_fails(
    tmp_path: Path,
) -> None:
    """Business Rule: Falha na promoção atômica do Langfuse bloqueia fechamento do bug."""
    hub_dir = tmp_path / "hub"
    repo_dir = tmp_path / "spoke"
    build_sample_capability(hub_dir)
    build_spec_test_file(repo_dir)
    bug_path = create_bug_proposal(
        title="Prompt promo bug",
        primary_capability="billing",
        classification=BugClassification.TYPE_A_VIOLATION,
        spec_hub_dir=hub_dir,
        req_ids=["REQ-BL-01"],
    )
    frontmatter, body = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    frontmatter["prompts"] = ["billing/system"]
    bug_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8"
    )

    blocked_outcome = type(
        "Outcome",
        (),
        {"promoted": [], "errors": ["langfuse unavailable"], "blocked": True},
    )()
    with (
        patch(
            "harness_state.prompt_promotion.promote_prompts_to_production",
            return_value=blocked_outcome,
        ),
        pytest.raises(BugGateBlockedError, match="Langfuse"),
    ):
        finish_bug_proposal(
            bug_path=bug_path,
            spec_hub_dir=hub_dir,
            repo_dir=repo_dir,
            escape_stage=EscapeStage.TEST_GAP,
            ishikawa_axis="Método",
            root_cause_category="regression",
            proposed_prevention="Reforçar teste.",
            emit_es_telemetry=False,
        )
    assert bug_path.is_file()


@pytest.mark.spec("REQ-AR-01")
@pytest.mark.spec("REQ-BL-01")
def test_cli_owns_full_bug_and_setup_surface_without_flywheel_plugin() -> None:
    """Business Rule: harness-state expõe CLI completa sem permitir override do flywheel."""
    assert STANDALONE_FALLBACK_SUBCOMMANDS == {}
    assert "agentic-flywheel" not in FLYWHEEL_PYPROJECT_TEMPLATE
    assert "harness-state==" in FLYWHEEL_PYPROJECT_TEMPLATE

    runner = CliRunner()
    for args in (
        ["setup", "--help"],
        ["config", "--help"],
        ["install", "--help"],
        ["bug", "logs", "--help"],
        ["bug", "ready", "--help"],
        ["bug", "verify-repro", "--help"],
        ["bug", "rca", "--help"],
        ["bug", "run", "--help"],
        ["bug", "finish", "--help"],
    ):
        result = runner.invoke(main, args)
        assert result.exit_code == 0, f"{args}: {result.output}"

    assert "--ci" in runner.invoke(main, ["install", "--help"]).output
    finish_help = runner.invoke(main, ["bug", "finish", "--help"]).output
    for flag in (
        "--pr",
        "--spoke",
        "--repo",
        "--wave",
        "--bug-change",
        "--prompt",
        "--escape-stage",
        "--ishikawa-axis",
        "--root-cause",
        "--prevention",
        "--scenario",
    ):
        assert flag in finish_help, flag

    dry_logs = runner.invoke(
        main,
        [
            "bug",
            "logs",
            "--container",
            "billing-api",
            "--project-id",
            "example-proj",
            "--cluster",
            "example-cluster",
            "--namespace",
            "prod",
            "--dry-run",
        ],
    )
    assert dry_logs.exit_code == 0, dry_logs.output
    assert "gcloud logging read" in dry_logs.output
    assert "billing-api" in dry_logs.output


@pytest.mark.spec("REQ-QG-04")
@pytest.mark.spec("REQ-BL-02")
def test_reusable_workflows_and_templates_fix_ci_bugs() -> None:
    """Business Rule: Workflows reusáveis e templates corrigem bugs de persistência, gate e índice ES."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_dir = repo_root / ".github" / "workflows"
    tpl_dir = repo_root / "src" / "harness_state" / "catalog" / "pipeline"

    bug_post_merge = (wf_dir / "reusable-bug-post-merge.yml").read_text(
        encoding="utf-8"
    )
    assert "PYTHONPATH: src" not in bug_post_merge
    assert "git -C spec-hub commit" in bug_post_merge
    assert "git -C spec-hub push" in bug_post_merge
    assert "should_close_origin_issue" in bug_post_merge

    cross_gate = (wf_dir / "reusable-cross-repo-gate.yml").read_text(encoding="utf-8")
    assert "PYTHONPATH: src" not in cross_gate
    assert "gate_artifacts/spokes" in cross_gate
    assert "--repo-dir ." not in cross_gate

    dispatch = (wf_dir / "reusable-spec-dispatch.yml").read_text(encoding="utf-8")
    assert '"BLOCKED"' in dispatch

    for rel_wf in ("reusable-release.yml", "reusable-flywheel-release.yml"):
        raw = (wf_dir / rel_wf).read_text(encoding="utf-8")
        assert "github.event_name == 'workflow_dispatch'" in raw, rel_wf

    bug_tpl = (tpl_dir / "flywheel" / "bug-post-merge.yml").read_text(encoding="utf-8")
    assert "harness-sensor-telemetry" in bug_tpl
    assert "harness-bug-telemetry" not in bug_tpl

    learner_tpl = (tpl_dir / "flywheel" / "flywheel-learner.yml").read_text(
        encoding="utf-8"
    )
    assert "target_guide" not in learner_tpl

    hub_dispatch = yaml.safe_load(
        (tpl_dir / "hub" / "spec-dispatch.yml").read_text(encoding="utf-8")
    )
    dispatch_on = hub_dispatch.get("on") or hub_dispatch.get(True)
    assert "capabilities/**" in dispatch_on["push"]["paths"]

    hub_lint = yaml.safe_load(
        (tpl_dir / "hub" / "spec-lint.yml").read_text(encoding="utf-8")
    )
    lint_on = hub_lint.get("on") or hub_lint.get(True)
    assert "changes/**" in lint_on["pull_request"]["paths"]
