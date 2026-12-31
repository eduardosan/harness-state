"""Testes unitários para limites de requisições do Pydantic AI Coder (CHG-020)."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    LLMTierSpec,
    run_agent_sync_safe,
)
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderConfig,
    PydanticCoderRunner,
    resolve_pydantic_coder_settings,
)
from harness_state.runtimes.roles import AgentRole


class RecordingSyncAgent:
    """Stub determinístico que registra argumentos recebidos por `run_sync`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, UsageLimits | None]] = []

    def run_sync(
        self,
        user_prompt: str,
        *,
        usage_limits: UsageLimits | None = None,
    ) -> SimpleNamespace:
        """Registra prompt e limites recebidos retornando resultado mínimo."""
        self.calls.append((user_prompt, usage_limits))
        return SimpleNamespace(output="ok")


class PromptOnlySyncAgent:
    """Stub legado cujo `run_sync` aceita apenas o argumento posicional do prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def run_sync(self, user_prompt: str) -> SimpleNamespace:
        """Registra o prompt recebido retornando resultado mínimo."""
        self.prompts.append(user_prompt)
        return SimpleNamespace(output="legacy-ok")


class StaticFunctionModelResponder:
    """Responder determinístico para `FunctionModel` sem funções aninhadas."""

    def __call__(
        self,
        _messages: Sequence[ModelMessage],
        _info: AgentInfo,
    ) -> ModelResponse:
        """Retorna resposta textual fixa para execução local de teste."""
        return ModelResponse(parts=[TextPart(content="model-ok")])


async def invoke_sync_safe_in_loop(
    agent: RecordingSyncAgent,
    user_prompt: str,
    usage_limits: UsageLimits,
) -> SimpleNamespace:
    """Executa `run_agent_sync_safe` dentro de um event loop asyncio ativo."""
    typed_agent = cast(Agent[Any, Any], agent)
    return run_agent_sync_safe(typed_agent, user_prompt, usage_limits=usage_limits)


@pytest.mark.spec("REQ-AR-020-01")
def test_resolve_pydantic_coder_settings_reads_positive_max_requests() -> None:
    """Business Rule: HARNESS_CODER_MAX_REQUESTS inteiro positivo configura max_request_limit."""
    settings = resolve_pydantic_coder_settings(
        environ={"HARNESS_CODER_MAX_REQUESTS": "75"}
    )
    assert settings.max_request_limit == 75


@pytest.mark.spec("REQ-AR-020-01")
@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"HARNESS_CODER_MAX_REQUESTS": ""},
        {"HARNESS_CODER_MAX_REQUESTS": "   "},
        {"HARNESS_CODER_MAX_REQUESTS": "0"},
        {"HARNESS_CODER_MAX_REQUESTS": "-10"},
        {"HARNESS_CODER_MAX_REQUESTS": "abc"},
        {"HARNESS_CODER_MAX_REQUESTS": "12.5"},
    ],
)
def test_resolve_pydantic_coder_settings_keeps_default_for_invalid_max_requests(
    environ: dict[str, str],
) -> None:
    """Business Rule: Valores ausentes, vazios, não positivos ou não inteiros mantêm default 30."""
    settings = resolve_pydantic_coder_settings(environ=environ)
    assert settings.max_request_limit == 30


@pytest.mark.spec("REQ-AR-020-01")
def test_run_agent_sync_safe_forwards_usage_limits_without_event_loop() -> None:
    """Business Rule: run_agent_sync_safe repassa usage_limits a agent.run_sync fora de event loop."""
    agent = RecordingSyncAgent()
    limits = UsageLimits(request_limit=42)

    result = run_agent_sync_safe(
        cast(Agent[Any, Any], agent),
        "hello",
        usage_limits=limits,
    )

    assert result.output == "ok"
    assert agent.calls == [("hello", limits)]


@pytest.mark.spec("REQ-AR-020-01")
def test_run_agent_sync_safe_forwards_usage_limits_inside_running_event_loop() -> None:
    """Business Rule: run_agent_sync_safe repassa usage_limits a agent.run_sync dentro de asyncio.run."""
    agent = RecordingSyncAgent()
    limits = UsageLimits(request_limit=55)

    result = asyncio.run(invoke_sync_safe_in_loop(agent, "hello", limits))

    assert result.output == "ok"
    assert agent.calls == [("hello", limits)]


@pytest.mark.spec("REQ-AR-020-01")
def test_run_agent_sync_safe_without_usage_limits_remains_backwards_compatible() -> None:
    """Business Rule: Chamadas a run_agent_sync_safe sem usage_limits preservam compatibilidade legada."""
    agent = PromptOnlySyncAgent()

    result = run_agent_sync_safe(cast(Agent[Any, Any], agent), "hello")

    assert result.output == "legacy-ok"
    assert agent.prompts == ["hello"]


@pytest.mark.spec("REQ-AR-020-01")
def test_run_pydantic_ai_role_passes_usage_limits_in_model_override_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: _run_pydantic_ai_role repassa UsageLimits(request_limit) no branch model_override."""
    runner = PydanticCoderRunner(
        config=PydanticCoderConfig(max_request_limit=75),
        model_override=FunctionModel(StaticFunctionModelResponder()),
        live_execution=True,
    )

    with patch(
        "harness_state.runtimes.pydantic_coder.run_agent_sync_safe",
        return_value=SimpleNamespace(output="override-ok"),
    ) as mock_run:
        output = runner._run_pydantic_ai_role(AgentRole.CODER, "brief", tmp_path)

    assert output == "override-ok"
    mock_run.assert_called_once()
    assert mock_run.call_args.kwargs["usage_limits"] == UsageLimits(request_limit=75)


@pytest.mark.spec("REQ-AR-020-01")
def test_run_pydantic_ai_role_passes_usage_limits_in_multi_tier_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: _run_pydantic_ai_role repassa UsageLimits(request_limit) no loop multi-tier."""
    runner = PydanticCoderRunner(
        config=PydanticCoderConfig(max_request_limit=42),
        live_execution=True,
    )
    fake_tier = LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode-go",
        model_name="fake-model",
        base_url="http://mock.local/v1",
        api_key="mock-key",
    )

    with (
        patch(
            "harness_state.runtimes.pydantic_coder.resolve_llm_tier_chain",
            return_value=[fake_tier],
        ),
        patch(
            "harness_state.runtimes.pydantic_coder.build_tier_pydantic_model",
            return_value=FunctionModel(StaticFunctionModelResponder()),
        ),
        patch(
            "harness_state.runtimes.pydantic_coder.run_agent_sync_safe",
            return_value=SimpleNamespace(output="tier-ok"),
        ) as mock_run,
    ):
        output = runner._run_pydantic_ai_role(AgentRole.CODER, "brief", tmp_path)

    assert output == "tier-ok"
    mock_run.assert_called_once()
    assert mock_run.call_args.kwargs["usage_limits"] == UsageLimits(request_limit=42)
