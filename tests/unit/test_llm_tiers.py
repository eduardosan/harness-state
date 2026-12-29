"""Testes unitários da heurística LLM `opencode -> openrouter -> ollama` e multi-agente."""

from pathlib import Path

import pytest

from harness_state.bug import BugPlan, generate_test_file_from_plan
from harness_state.installer import install_agent_guidelines, install_claude_agents
from harness_state.judge import (
    MAX_FUNC_STAGE_SPEC_CHARS,
    compact_diff_for_functional_stage,
    compact_spec_for_functional_stage,
)
from harness_state.labels import BUG_STATUS_LABELS, normalize_bug_label
from harness_state.models import AffectedCapability, ChangeProposal
from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    is_ollama_provider_name,
    resolve_llm_tier_chain,
)
from harness_state.runtimes.roles import AgentRole, RoleBriefBuilder


@pytest.mark.spec("REQ-AR-02")
def test_resolve_llm_tier_chain_orders_opencode_openrouter_ollama() -> None:
    """Business Rule: A cadeia LLM deve seguir estritamente opencode -> openrouter -> ollama."""
    tiers = resolve_llm_tier_chain(
        environ={
            "OPENCODE_API_KEY": "oc-test-key",
            "OPENROUTER_API_KEY": "or-test-key",
            "OLLAMA_API_KEY": "ollama",
            "OLLAMA_PROXY_URL": "http://127.0.0.1:11434/v1",
        }
    )
    assert [tier.kind for tier in tiers] == [
        LLMTierKind.OPENCODE,
        LLMTierKind.OPENROUTER,
        LLMTierKind.OLLAMA,
    ]
    assert tiers[0].token_budget_enabled is False
    assert tiers[1].token_budget_enabled is False
    assert tiers[2].token_budget_enabled is True
    assert tiers[0].is_ollama_fallback is False
    assert tiers[1].is_ollama_fallback is False
    assert tiers[2].is_ollama_fallback is True


@pytest.mark.spec("REQ-AR-02")
def test_resolve_llm_tier_chain_for_judge_uses_same_three_tier_heuristic() -> None:
    """Business Rule: O Judge deve usar a mesma heurística opencode -> openrouter -> ollama."""
    tiers = resolve_llm_tier_chain(
        environ={
            "OPENCODE_API_KEY": "oc-key",
            "OPEN_ROUTER_API_KEY": "or-key",
            "LLM_JUDGE_FALLBACK_MODEL": "agentic-qwen",
        },
        for_judge=True,
    )
    assert [tier.kind for tier in tiers] == [
        LLMTierKind.OPENCODE,
        LLMTierKind.OPENROUTER,
        LLMTierKind.OLLAMA,
    ]
    assert tiers[2].model_name == "agentic-qwen"


@pytest.mark.spec("REQ-AR-02")
def test_role_brief_token_budget_only_enabled_on_ollama_fallback() -> None:
    """Business Rule: ROLE_TOKEN_BUDGETS só é imposto no fallback ollama; demais modelos são ilimitados."""
    change = ChangeProposal(
        change_id="CHG-100",
        change_type="feature",
        status="IN_PROGRESS",
        primary_capability="agent-runtime",
        affected_capabilities=[
            AffectedCapability(
                capability="agent-runtime",
                role="upstream-contract",
                requirements=["REQ-AR-02"],
            )
        ],
    )
    builder = RoleBriefBuilder(language="python")

    for provider in (None, "opencode", "openrouter", "claude", "gemini"):
        brief = builder.build(
            AgentRole.CODER,
            change,
            [Path("src/app.py")],
            active_provider=provider,
        )
        assert "Token Budget: unlimited" in brief

    ollama_brief = builder.build(
        AgentRole.CODER,
        change,
        [Path("src/app.py")],
        active_provider="ollama",
    )
    assert "Token Budget: 3500" in ollama_brief
    assert is_ollama_provider_name("Ollama") is True
    assert is_ollama_provider_name("openrouter") is False


@pytest.mark.spec("REQ-AR-03")
def test_judge_compaction_only_applies_when_token_budget_enabled() -> None:
    """Business Rule: Spec e diff do Judge não são truncados fora do fallback ollama."""
    long_spec = "REQ-TEST: " + ("x" * (MAX_FUNC_STAGE_SPEC_CHARS + 500))
    assert compact_spec_for_functional_stage(long_spec, apply_token_budget=False) == long_spec
    compacted_spec = compact_spec_for_functional_stage(long_spec, apply_token_budget=True)
    assert "spec elidida" in compacted_spec

    long_diff = (
        "diff --git a/src/mod.py b/src/mod.py\n"
        "--- a/src/mod.py\n"
        "+++ b/src/mod.py\n"
        "@@ -1,1 +1,200 @@\n"
        + "\n".join(f"+line_{idx} = {idx}" for idx in range(600))
    )
    assert (
        compact_diff_for_functional_stage(long_diff, apply_token_budget=False)
        == long_diff
    )
    compacted_diff = compact_diff_for_functional_stage(
        long_diff, apply_token_budget=True
    )
    assert len(compacted_diff) < len(long_diff)


@pytest.mark.spec("REQ-BL-01")
def test_generate_test_file_from_plan_emits_spec_and_bug_markers(
    tmp_path: Path,
) -> None:
    """Business Rule: Testes gerados para bugs devem declarar @pytest.mark.spec e @pytest.mark.bug."""
    plan = BugPlan(
        title="Erro no cancelamento",
        summary="Falha ao processar REQ-SCHED-03 no webhook",
        observed_behavior="Permanece CONFIRMED",
        expected_behavior="Deve ir para CANCELLED",
        affected_spoke="evo-crm",
        affected_capability="scheduling",
        runtime_contract="cancel()",
        test_file_path="tests/unit/test_issue_105.py",
        test_function_name="test_cancellation_sync",
        business_rule="Cancelamento deve atualizar status para CANCELLED.",
        issue_id=105,
        req_id="REQ-SCHED-03",
    )
    generated = generate_test_file_from_plan(plan, tmp_path)
    content = generated.read_text(encoding="utf-8")
    assert '@pytest.mark.spec("REQ-SCHED-03")' in content
    assert '@pytest.mark.bug("ISSUE-105")' in content
    assert '"""Business Rule: Cancelamento deve atualizar status para CANCELLED."""' in content


@pytest.mark.spec("REQ-BL-01")
def test_normalize_bug_label_uses_canonical_bug_prefix() -> None:
    """Business Rule: Labels de status de bug seguem estritamente o prefixo bug:*."""
    assert "bug:planned" in BUG_STATUS_LABELS
    assert "bug:wave-merged" in BUG_STATUS_LABELS
    assert "bug:frozen" in BUG_STATUS_LABELS
    assert normalize_bug_label("fixing") == "bug:fixing"
    assert normalize_bug_label("status:bug/reproduced") == "bug:reproduced"
    assert normalize_bug_label("bug:ready") == "bug:ready"


@pytest.mark.spec("REQ-AR-02")
def test_install_claude_agents_and_guidelines_cover_claude_and_gemini(
    tmp_path: Path,
) -> None:
    """Business Rule: O instalador deve provisionar subagentes Claude e diretrizes em AGENTS, CLAUDE e GEMINI."""
    installed_agents = install_claude_agents(tmp_path)
    expected = {
        ".claude/agents/harness-navigator.md",
        ".claude/agents/harness-spec-architect.md",
        ".claude/agents/harness-test-engineer.md",
        ".claude/agents/harness-rca-investigator.md",
        ".claude/agents/harness-coder.md",
        ".claude/agents/harness-idiom-reviewer.md",
        ".claude/agents/harness-verifier.md",
    }
    assert expected.issubset(set(installed_agents))

    updated_docs = install_agent_guidelines(tmp_path)
    assert set(updated_docs) == {"AGENTS.md", "CLAUDE.md", "GEMINI.md"}
    for filename in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        text = (tmp_path / filename).read_text(encoding="utf-8")
        assert "opencode -> openrouter -> ollama" in text
        assert "invoke_subagent" in text
        assert ".claude/agents/harness-*.md" in text


@pytest.mark.spec("REQ-AR-03")
def test_build_judge_evaluation_stages_default_three_tier_chain_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: No modo padrão, Judge tenta opencode -> openrouter -> ollama e aplica budget só no ollama."""
    from unittest.mock import MagicMock, patch

    from harness_state.judge import build_judge_evaluation_stages

    monkeypatch.setenv("OPENCODE_API_KEY", "oc-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OLLAMA_API_KEY", "ollama")
    monkeypatch.setenv("LLM_JUDGE_FALLBACK_MODEL", "agentic-qwen")

    with (
        patch(
            "harness_state.runtimes.llm_tiers.build_tier_pydantic_model",
            return_value=MagicMock(name="cloud-model"),
        ),
        patch(
            "harness_state.judge.build_judge_model",
            return_value=MagicMock(name="ollama-model"),
        ),
    ):
        stages = build_judge_evaluation_stages(
            base_url="",
            api_key="",
            model="",
            fallback_model="",
        )

    assert len(stages) == 3
    assert stages[0][2] is False
    assert stages[1][2] is False
    assert stages[2][2] is True
    assert stages[2][0] == "agentic-qwen"
