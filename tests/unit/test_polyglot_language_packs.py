"""Testes unitários dos Language Packs poliglotas (`go`, `typescript`) e AGENTS.md enxuto."""

from pathlib import Path

import pytest

from harness_state.models import AffectedCapability, ChangeProposal
from harness_state.runtimes.roles import (
    AgentRole,
    RoleBriefBuilder,
    evaluate_idiom_review_trigger,
    list_available_language_packs,
    load_language_pack,
)
from harness_state.spec_router import route_diff_for_language


def build_sample_change() -> ChangeProposal:
    """Constrói `ChangeProposal` mínimo para geração de briefs."""
    return ChangeProposal(
        change_id="CHG-007",
        change_type="feature",
        status="APPROVED",
        primary_capability="agent-runtime",
        affected_capabilities=[
            AffectedCapability(
                capability="agent-runtime",
                role="upstream-contract",
                requirements=["REQ-AR-02"],
            )
        ],
    )


@pytest.mark.spec("REQ-AR-02")
def test_polyglot_language_packs_load_and_aliases() -> None:
    """Business Rule: Language Packs python, go e typescript devem estar disponíveis com aliases."""
    packs = list_available_language_packs()
    assert packs == ["go", "python", "typescript"]

    go_pack = load_language_pack("golang")
    assert go_pack.language == "go"
    assert "go-idioms/SKILL.md" in go_pack.load_core_rules()
    assert "go-test-race" in go_pack.ast_sensors

    ts_pack = load_language_pack("ts")
    assert ts_pack.language == "typescript"
    assert "ts-react/SKILL.md" in ts_pack.load_core_rules()
    assert "tsc-noEmit" in ts_pack.ast_sensors


@pytest.mark.spec("REQ-AR-02")
def test_go_router_and_role_brief_routing() -> None:
    """Business Rule: Diff Go ativa SPEC-GO-01..03 e aciona IDIOM_REVIEWER com specs roteadas."""
    go_diff = (
        "diff --git a/pkg/service.go b/pkg/service.go\n"
        "+++ b/pkg/service.go\n"
        "+func fetch(ctx context.Context) error {\n"
        "+    if err != nil { return fmt.Errorf(\"fetch: %w\", err) }\n"
        "+    t.Run(\"ok\", func(t *testing.T) {})\n"
        "+    return nil\n"
        "+}\n"
    )
    routing = route_diff_for_language(go_diff, language="go")
    assert routing.groups == {"A", "B", "C"}
    assert routing.specs == {"GO-01", "GO-02", "GO-03"}

    decision = evaluate_idiom_review_trigger(go_diff, language="go")
    assert decision.should_invoke is True
    assert decision.triggered_groups == ["A", "B", "C"]

    builder = RoleBriefBuilder(language="go")
    coder_brief = builder.build(
        AgentRole.CODER, build_sample_change(), [Path("pkg/service.go")], diff=go_diff
    )
    assert "SPEC-GO-01" in coder_brief
    assert "SPEC-GO-02" in coder_brief
    assert "SPEC-GO-03" in coder_brief

    reviewer_brief = builder.build(
        AgentRole.IDIOM_REVIEWER,
        build_sample_change(),
        [Path("pkg/service.go")],
        diff=go_diff,
    )
    assert "SPEC-GO-01" in reviewer_brief
    assert "must" in reviewer_brief


@pytest.mark.spec("REQ-AR-02")
def test_typescript_router_and_role_brief_routing() -> None:
    """Business Rule: Diff TypeScript/TSX ativa SPEC-TS-01..03 e aciona IDIOM_REVIEWER."""
    ts_diff = (
        "diff --git a/src/Widget.tsx b/src/Widget.tsx\n"
        "+++ b/src/Widget.tsx\n"
        "+export function Widget(data: unknown): Promise<void> {\n"
        "+  useEffect(() => { return () => {}; }, []);\n"
        "+  try { return Promise.resolve(); } catch (err: unknown) { if (err instanceof Error) {} }\n"
        "+}\n"
    )
    routing = route_diff_for_language(ts_diff, language="typescript")
    assert routing.groups == {"A", "B", "C"}
    assert routing.specs == {"TS-01", "TS-02", "TS-03"}

    decision = evaluate_idiom_review_trigger(ts_diff, language="ts")
    assert decision.should_invoke is True

    builder = RoleBriefBuilder(language="typescript")
    coder_brief = builder.build(
        AgentRole.CODER, build_sample_change(), [Path("src/Widget.tsx")], diff=ts_diff
    )
    assert "SPEC-TS-01" in coder_brief
    assert "SPEC-TS-02" in coder_brief
    assert "SPEC-TS-03" in coder_brief


@pytest.mark.spec("REQ-AR-01")
def test_harness_state_agents_and_claude_md_are_slim() -> None:
    """Business Rule: AGENTS.md e CLAUDE.md permanecem enxutos (<= 25 linhas) com harness-mcp."""
    repo_root = Path(__file__).resolve().parents[2]
    for filename in ("AGENTS.md", "CLAUDE.md"):
        doc_path = repo_root / filename
        text = doc_path.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert len(lines) <= 25, f"{filename} excedeu 25 linhas ({len(lines)})"
        assert "SUPERPOWERS-HARNESS:START" in text
        assert "harness-mcp" in text
