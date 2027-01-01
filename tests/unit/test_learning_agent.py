"""Testes unitários para o agente cognitivo LEARNER e failover LLM (REQ-AR-02, REQ-BL-02)."""

from unittest.mock import MagicMock

import pytest

from harness_state.learning.agent import (
    LEARNER_SYSTEM_PROMPT,
    LearnerVerdict,
    build_learner_context,
    run_learner,
    verdict_to_record,
)
from harness_state.models import EscapeStage, LearningStatus
from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    LLMTiersExhaustedError,
    LLMTierSpec,
    run_typed_agent_with_failover,
)
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    ROLE_TOKEN_BUDGETS,
    AgentRole,
    RolePermission,
)


def make_tier(kind: LLMTierKind, model_name: str, base_url: str) -> LLMTierSpec:
    """Cria um `LLMTierSpec` sintético para testes de failover."""
    return LLMTierSpec(
        kind=kind,
        provider_name=kind.value,
        model_name=model_name,
        base_url=base_url,
        api_key="test-key",
    )


def build_fake_tier_model(tier: LLMTierSpec) -> MagicMock:
    """Cria mock de modelo Pydantic AI marcado com o tipo do tier."""
    model = MagicMock(name=f"model-{tier.kind.value}")
    model.tier_kind = tier.kind.value
    return model


class RunTypedAgentStub:
    """Stub invocável para `run_typed_agent` sem funções aninhadas."""

    def __init__(
        self,
        fail_kinds: set[str] | None = None,
        verdict: LearnerVerdict | None = None,
        error_message: str = "tier unavailable",
    ) -> None:
        self.fail_kinds = fail_kinds or set()
        self.verdict = verdict
        self.error_message = error_message
        self.attempted_models: list[str] = []
        self.received_prompts: dict[str, str] = {}

    def __call__(
        self,
        result_type: type[LearnerVerdict],
        system_prompt: str,
        user_prompt: str,
        model: MagicMock,
    ) -> LearnerVerdict:
        """Registra a chamada e falha ou retorna o veredito configurado."""
        tier_kind = str(model.tier_kind)
        self.attempted_models.append(tier_kind)
        self.received_prompts[tier_kind] = user_prompt
        if tier_kind in self.fail_kinds or self.verdict is None:
            raise ConnectionError(self.error_message)
        return self.verdict


class FailoverCaptureStub:
    """Stub invocável para capturar argumentos enviados a `run_typed_agent_with_failover`."""

    def __init__(self, verdict: LearnerVerdict, tier: LLMTierSpec) -> None:
        self.verdict = verdict
        self.tier = tier
        self.captured: dict[str, object] = {}

    def __call__(
        self,
        result_type: type[LearnerVerdict],
        system_prompt: str,
        user_prompt: str,
        tiers: list[LLMTierSpec] | None = None,
        token_budget: int | None = None,
    ) -> tuple[LearnerVerdict, LLMTierSpec]:
        """Armazena os parâmetros e devolve o par `(verdict, tier)` configurado."""
        self.captured["result_type"] = result_type
        self.captured["system_prompt"] = system_prompt
        self.captured["user_prompt"] = user_prompt
        self.captured["token_budget"] = token_budget
        return self.verdict, self.tier


def make_verdict() -> LearnerVerdict:
    """Cria um `LearnerVerdict` válido para asserções determinísticas."""
    return LearnerVerdict(
        title="Validar contrato AST antes do merge",
        signature="  SENSOR_GAP:Missing_AST_Check  ",
        summary="Adicionar verificação determinística de assinatura pública no sensor AST.",
        escape_stage=EscapeStage.SENSOR_GAP,
        affected_components=["harness-state/sensors"],
        confidence=0.92,
        reasoning="Mesmo padrão observado em dois bugs arquivados.",
    )


@pytest.mark.spec("REQ-AR-02")
def test_agent_role_learner_permissions_and_budget() -> None:
    """Business Rule: AgentRole.LEARNER deve ter valor 'learner', permissão WRITE_SPECS e token budget positivo."""
    assert AgentRole.LEARNER.value == "learner"
    assert ROLE_PERMISSIONS[AgentRole.LEARNER] == RolePermission.WRITE_SPECS
    assert ROLE_TOKEN_BUDGETS[AgentRole.LEARNER] > 0


@pytest.mark.spec("REQ-AR-02")
def test_run_typed_agent_with_failover_falls_back_to_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: Falha no tier opencode deve acionar failover automático para openrouter retornando (verdict, tier_2)."""
    tier_opencode = make_tier(
        LLMTierKind.OPENCODE,
        "deepseek-v4.1-flash",
        "https://opencode.example/v1",
    )
    tier_openrouter = make_tier(
        LLMTierKind.OPENROUTER,
        "openrouter/free",
        "https://openrouter.example/v1",
    )
    expected_verdict = make_verdict()
    agent_stub = RunTypedAgentStub(
        fail_kinds={LLMTierKind.OPENCODE.value},
        verdict=expected_verdict,
        error_message="opencode unavailable",
    )

    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.build_tier_pydantic_model",
        build_fake_tier_model,
    )
    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.run_typed_agent",
        agent_stub,
    )

    verdict, used_tier = run_typed_agent_with_failover(
        result_type=LearnerVerdict,
        system_prompt=LEARNER_SYSTEM_PROMPT,
        user_prompt="contexto curto",
        tiers=[tier_opencode, tier_openrouter],
        token_budget=ROLE_TOKEN_BUDGETS[AgentRole.LEARNER],
    )

    assert verdict == expected_verdict
    assert used_tier == tier_openrouter
    assert agent_stub.attempted_models == ["opencode", "openrouter"]


@pytest.mark.spec("REQ-AR-02")
def test_run_typed_agent_with_failover_raises_when_all_tiers_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: Quando todos os tiers da cadeia falham, run_typed_agent_with_failover deve levantar LLMTiersExhaustedError."""
    tiers = [
        make_tier(LLMTierKind.OPENCODE, "deepseek-v4.1-flash", "https://oc.example/v1"),
        make_tier(LLMTierKind.OPENROUTER, "openrouter/free", "https://or.example/v1"),
        make_tier(LLMTierKind.OLLAMA, "agentic-qwen", "http://127.0.0.1:11434/v1"),
    ]

    agent_stub = RunTypedAgentStub(
        fail_kinds={
            LLMTierKind.OPENCODE.value,
            LLMTierKind.OPENROUTER.value,
            LLMTierKind.OLLAMA.value,
        },
        error_message="tier down",
    )

    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.build_tier_pydantic_model",
        build_fake_tier_model,
    )
    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.run_typed_agent",
        agent_stub,
    )

    with pytest.raises(LLMTiersExhaustedError):
        run_typed_agent_with_failover(
            result_type=LearnerVerdict,
            system_prompt=LEARNER_SYSTEM_PROMPT,
            user_prompt="contexto",
            tiers=tiers,
            token_budget=ROLE_TOKEN_BUDGETS[AgentRole.LEARNER],
        )


@pytest.mark.spec("REQ-AR-02")
def test_run_typed_agent_with_failover_truncates_prompt_only_on_ollama(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: O truncamento de user_prompt por token_budget ocorre exclusivamente quando tier.is_ollama_fallback é True."""
    budget = ROLE_TOKEN_BUDGETS[AgentRole.LEARNER]
    huge_prompt = "EVENTO " * (budget * 4)

    tier_opencode = make_tier(
        LLMTierKind.OPENCODE,
        "deepseek-v4.1-flash",
        "https://oc.example/v1",
    )
    tier_openrouter = make_tier(
        LLMTierKind.OPENROUTER,
        "openrouter/free",
        "https://or.example/v1",
    )
    tier_ollama = make_tier(
        LLMTierKind.OLLAMA,
        "agentic-qwen",
        "http://127.0.0.1:11434/v1",
    )
    agent_stub = RunTypedAgentStub(
        fail_kinds={LLMTierKind.OPENCODE.value, LLMTierKind.OPENROUTER.value},
        verdict=make_verdict(),
        error_message="cloud unavailable",
    )

    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.build_tier_pydantic_model",
        build_fake_tier_model,
    )
    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.run_typed_agent",
        agent_stub,
    )

    verdict, used_tier = run_typed_agent_with_failover(
        result_type=LearnerVerdict,
        system_prompt=LEARNER_SYSTEM_PROMPT,
        user_prompt=huge_prompt,
        tiers=[tier_opencode, tier_openrouter, tier_ollama],
        token_budget=budget,
    )

    assert verdict is not None
    assert used_tier == tier_ollama
    assert agent_stub.received_prompts["opencode"] == huge_prompt
    assert agent_stub.received_prompts["openrouter"] == huge_prompt
    assert len(agent_stub.received_prompts["ollama"]) < len(huge_prompt)
    assert len(agent_stub.received_prompts["ollama"]) <= budget * 4


@pytest.mark.spec("REQ-BL-02")
def test_build_learner_context_includes_events_and_existing_learnings() -> None:
    """Business Rule: build_learner_context deve consolidar eventos de sensores, bugs e aprendizados existentes."""
    context = build_learner_context(
        sensor_events=[{"violation_type": "PYF007", "count": 3}],
        bug_events=[{"change_id": "BUG-010", "primary_capability": "quality-gates"}],
        existing_learnings=[],
    )
    assert "PYF007" in context
    assert "BUG-010" in context
    assert "quality-gates" in context


@pytest.mark.spec("REQ-BL-02")
def test_verdict_to_record_populates_provenance_signature_and_proposed_status() -> None:
    """Business Rule: verdict_to_record deve gravar model_provenance, source_events, signature normalizada e status PROPOSED."""
    tier = make_tier(
        LLMTierKind.OPENROUTER,
        "openrouter/free",
        "https://openrouter.example/v1",
    )
    verdict = make_verdict()

    record = verdict_to_record(
        verdict=verdict,
        learning_id="LRN-007",
        tier=tier,
        source_events=["BUG-001", "BUG-002"],
    )

    assert record.learning_id == "LRN-007"
    assert record.model_provenance == f"{tier.kind.value}/{tier.model_name}"
    assert record.source_events == ["BUG-001", "BUG-002"]
    assert record.signature == "sensor_gap:missing_ast_check"
    assert record.status == LearningStatus.PROPOSED
    assert record.escape_stage == EscapeStage.SENSOR_GAP


@pytest.mark.spec("REQ-AR-02")
def test_run_learner_returns_verdict_and_active_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: run_learner deve delegar para run_typed_agent_with_failover usando LEARNER_SYSTEM_PROMPT e budget do LEARNER."""
    tier = make_tier(
        LLMTierKind.OPENCODE,
        "deepseek-v4.1-flash",
        "https://oc.example/v1",
    )
    expected = make_verdict()
    capture_stub = FailoverCaptureStub(verdict=expected, tier=tier)

    monkeypatch.setattr(
        "harness_state.learning.agent.run_typed_agent_with_failover",
        capture_stub,
    )

    verdict, used_tier = run_learner("contexto de bugs")

    assert verdict == expected
    assert used_tier == tier
    assert capture_stub.captured["result_type"] is LearnerVerdict
    assert capture_stub.captured["system_prompt"] == LEARNER_SYSTEM_PROMPT
    assert capture_stub.captured["user_prompt"] == "contexto de bugs"
    assert capture_stub.captured["token_budget"] == ROLE_TOKEN_BUDGETS[AgentRole.LEARNER]
