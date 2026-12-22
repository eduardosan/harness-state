"""Testes unitários para papéis multi-agente isolados e Language Packs (REQ-AR-02)."""

from pathlib import Path

import pytest

from harness_state.models import (
    AffectedCapability,
    BugClassification,
    ChangeProposal,
    EscapeStage,
)
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    RolePermission,
    evaluate_idiom_review_trigger,
    load_language_pack,
)


def make_sample_change(change_type: str = "feature") -> ChangeProposal:
    """Cria um ChangeProposal mínimo para testes de RoleBriefBuilder."""
    return ChangeProposal(
        change_id="BUG-001" if change_type == "bug" else "CHG-010",
        change_type=change_type,
        status="APPROVED",
        primary_capability="agent-runtime",
        affected_capabilities=[
            AffectedCapability(
                capability="agent-runtime",
                role="upstream-contract",
                requirements=["REQ-AR-02"],
            )
        ],
        bug_classification=(
            BugClassification.TYPE_A_VIOLATION if change_type == "bug" else None
        ),
    )


@pytest.mark.spec("REQ-AR-02")
def test_load_language_pack_python_three_layers() -> None:
    """Business Rule: load_language_pack('python') deve expor core rules, SPEC-PY-01..13, sensores AST e grupos A-E."""
    pack = load_language_pack("python")

    assert pack.language == "python"
    assert pack.max_idiom_review_rounds == 2
    assert set(pack.idiom_reviewer_groups) == {"A", "B", "C", "D", "E"}
    assert "complexipy" in pack.ast_sensors
    assert any("PYF001" in s for s in pack.ast_sensors)

    core_rules = pack.load_core_rules()
    assert any("fluent-python" in key for key in core_rules)
    assert any("python-style" in key for key in core_rules)

    assert pack.deep_specs_dir.is_dir()
    for idx in range(1, 14):
        assert list(pack.deep_specs_dir.glob(f"SPEC-PY-{idx:02d}*.md"))


@pytest.mark.spec("REQ-AR-02")
def test_coder_loads_core_rules_and_routed_specs_only(tmp_path: Path) -> None:
    """Business Rule: Coder deve receber core rules + SPEC-PY roteadas (async -> SPEC-PY-12), sem outras SPEC-PY e sem RCA."""
    target_file = tmp_path / "service.py"
    target_file.write_text(
        "async def fetch_items() -> list[str]:\n    return []\n",
        encoding="utf-8",
    )
    diff = (
        "diff --git a/service.py b/service.py\n"
        "+++ b/service.py\n"
        "@@ -1,1 +1,2 @@\n"
        "+async def fetch_items() -> list[str]:\n"
        "+    return []\n"
    )
    builder = RoleBriefBuilder(language="python")
    brief = builder.build(
        role=AgentRole.CODER,
        change=make_sample_change("feature"),
        target_files=[target_file],
        diff=diff,
    )

    assert "fluent-python/SKILL.md" in brief
    assert "python-style/SKILL.md" in brief
    assert "### SPEC-PY-12" in brief
    routed_section = brief.split("## Deep Specs Roteadas", 1)[1]
    assert "### SPEC-PY-01" not in routed_section
    assert "### SPEC-PY-10" not in routed_section
    assert "### SPEC-PY-13" not in routed_section
    assert list(load_language_pack("python").load_routed_specs(diff=diff).keys()) == [
        "SPEC-PY-12"
    ]
    assert "rca_guidelines.md" not in brief
    assert ROLE_PERMISSIONS[AgentRole.CODER] == RolePermission.WRITE_CODE


@pytest.mark.spec("REQ-AR-02")
def test_rca_guidelines_isolated_to_rca_investigator(tmp_path: Path) -> None:
    """Business Rule: RCA Investigator deve ser read-only e concentrar rca_guidelines.md e taxonomia escape_stage."""
    rca_file = tmp_path / "rca_guidelines.md"
    rca_file.write_text("# RCA Guidelines\n\nAplicar 5 Porquês e Ishikawa.\n", encoding="utf-8")

    builder = RoleBriefBuilder(language="python", rca_guidelines_path=rca_file)
    brief = builder.build(
        role=AgentRole.RCA_INVESTIGATOR,
        change=make_sample_change("bug"),
        target_files=[],
        diff="",
    )

    assert ROLE_PERMISSIONS[AgentRole.RCA_INVESTIGATOR] == RolePermission.READ_ONLY
    assert "Permission: read_only" in brief
    assert "rca_guidelines.md" in brief
    assert "Aplicar 5 Porquês e Ishikawa." in brief
    for stage in EscapeStage:
        assert stage.value in brief
    assert "SPEC-PY-12" not in brief


@pytest.mark.spec("REQ-AR-02")
def test_idiom_reviewer_skipped_without_spec_router_signals() -> None:
    """Business Rule: Idiom Reviewer deve ser omitido sem sinais A-E e ativado read-only (max 2 voltas) com sinais."""
    plain_diff = (
        "diff --git a/utils.py b/utils.py\n"
        "+++ b/utils.py\n"
        "@@ -1,1 +1,2 @@\n"
        "+def add(a: int, b: int) -> int:\n"
        "+    return a + b\n"
    )
    skip_decision = evaluate_idiom_review_trigger(plain_diff, language="python")
    assert skip_decision.should_invoke is False
    assert skip_decision.triggered_groups == []
    assert skip_decision.permission == RolePermission.READ_ONLY
    assert skip_decision.max_rounds == 2

    async_diff = (
        "diff --git a/service.py b/service.py\n"
        "+++ b/service.py\n"
        "@@ -1,1 +1,2 @@\n"
        "+async def run_job() -> None:\n"
        "+    return None\n"
    )
    invoke_decision = evaluate_idiom_review_trigger(async_diff, language="python")
    assert invoke_decision.should_invoke is True
    assert "PY-12" in invoke_decision.triggered_specs
    assert invoke_decision.permission == RolePermission.READ_ONLY
    assert invoke_decision.max_rounds == 2
