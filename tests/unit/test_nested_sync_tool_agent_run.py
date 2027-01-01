"""Testes unitários de execução aninhada de `run_agent_sync_safe` em tool síncrona (`REQ-AR-02`)."""

from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from harness_state.models import ChangeProposal
from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    LLMTierSpec,
    run_agent_sync_safe,
    run_typed_agent_with_failover,
)
from harness_state.runtimes.pydantic_validator import (
    PydanticValidatorConfig,
    PydanticValidatorRunner,
    ValidationVerdict,
)


def respond_inner_ok(
    messages: list[ModelMessage],
    info: AgentInfo,
) -> ModelResponse:
    """Resposta determinística do agente interno para validação de aninhamento."""
    del messages, info
    return ModelResponse(parts=[TextPart("inner-ok")])


class OuterModelResponder:
    """Modelo determinístico que aciona `call_inner` e devolve o retorno da tool."""

    def __init__(self) -> None:
        """Inicializa contador de chamadas do modelo externo."""
        self.calls: int = 0

    def __call__(
        self,
        messages: list[ModelMessage],
        info: AgentInfo,
    ) -> ModelResponse:
        """Emite ToolCallPart na primeira rodada e ecoa o ToolReturnPart na segunda."""
        del info
        self.calls += 1
        for message in reversed(messages):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    return ModelResponse(parts=[TextPart(str(part.content))])
        return ModelResponse(
            parts=[ToolCallPart(tool_name="call_inner", args={})]
        )


class InnerToolRunner:
    """Adaptador de tool síncrona que delega ao agente interno via `run_agent_sync_safe`."""

    def __init__(
        self,
        inner_agent: Agent[None, str],
        usage_limits: UsageLimits | None = None,
    ) -> None:
        """Armazena agente interno e limites opcionais de uso."""
        self.inner_agent = inner_agent
        self.usage_limits = usage_limits

    def call_inner(self) -> str:
        """Executa o agente interno de forma síncrona dentro de uma tool `tool_plain`."""
        result = run_agent_sync_safe(
            self.inner_agent,
            "hi",
            usage_limits=self.usage_limits,
        )
        return str(result.output)


class UserErrorVerdictRecorder:
    """Executor stub que registra tentativas de tier e levanta `UserError`."""

    def __init__(self) -> None:
        """Inicializa lista de modelos acionados."""
        self.calls: list[str] = []

    def __call__(self, model_name: str, prompt: str) -> ValidationVerdict:
        """Registra a chamada e simula erro de uso inválido do Pydantic AI."""
        del prompt
        self.calls.append(model_name)
        raise UserError("invalid usage")


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    "usage_limits",
    [None, UsageLimits(request_limit=5)],
    ids=["no-limits", "with-usage-limits"],
)
def test_run_agent_sync_safe_works_inside_pydantic_ai_sync_tool(
    usage_limits: UsageLimits | None,
) -> None:
    """Business Rule: run_agent_sync_safe deve executar agente interno dentro de tool síncrona do Pydantic AI sem UserError."""
    inner_agent: Agent[None, str] = Agent(model=FunctionModel(respond_inner_ok))
    outer_agent: Agent[None, str] = Agent(model=FunctionModel(OuterModelResponder()))
    tool_runner = InnerToolRunner(inner_agent, usage_limits=usage_limits)
    outer_agent.tool_plain(tool_runner.call_inner)

    result = outer_agent.run_sync("delegate")

    assert result.output == "inner-ok"


@pytest.mark.spec("REQ-AR-02")
def test_validator_run_with_fallback_reraises_user_error_without_failover(
    tmp_path: Path,
) -> None:
    """Business Rule: UserError no executor do validador deve ser relançado imediatamente sem failover para outros tiers."""
    recorder = UserErrorVerdictRecorder()
    runner = PydanticValidatorRunner(
        config=PydanticValidatorConfig(
            primary_model="primary-m",
            fallback_model="fallback-m",
            base_url="http://mock/v1",
            api_key="k",
        ),
        verdict_executor=recorder,
    )
    change = ChangeProposal(
        change_id="CHG-999",
        primary_capability="agent-runtime",
    )
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir()

    with pytest.raises(UserError, match="invalid usage"):
        runner.verify_change(
            change=change,
            brief="Verificar diff.",
            spoke_dir=spoke_dir,
            diff="+def example():\n+    return 1\n",
        )

    assert len(recorder.calls) == 1
    assert recorder.calls == ["primary-m"]


class SimpleVerdict(BaseModel):
    """Schema mínimo usado no teste de propagação de erro em failover tipado."""

    ok: bool


class FailingTypedAgentStub:
    """Stub que registra invocações de `run_typed_agent` e levanta erro configurado."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls: list[str] = []

    def __call__(self, **_kwargs: object) -> SimpleVerdict:
        self.calls.append("called")
        raise self.exc


def return_dummy_model(tier: LLMTierSpec) -> object:
    """Retorna placeholder de modelo para testes de failover com stub."""
    return tier.model_name


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    "error",
    [
        UserError("invalid usage"),
        ValueError("local contract bug"),
    ],
    ids=["user-error", "value-error"],
)
def test_run_typed_agent_with_failover_reraises_non_llm_errors(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """Business Rule: Erros não-LLM em run_typed_agent_with_failover propagam sem failover."""
    stub = FailingTypedAgentStub(error)
    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.build_tier_pydantic_model",
        return_dummy_model,
    )
    monkeypatch.setattr(
        "harness_state.runtimes.llm_tiers.run_typed_agent",
        stub,
    )
    tiers = [
        LLMTierSpec(
            kind=LLMTierKind.OPENCODE,
            provider_name="opencode-go",
            model_name="m1",
            base_url="http://mock/v1",
            api_key="k1",
        ),
        LLMTierSpec(
            kind=LLMTierKind.OPENROUTER,
            provider_name="openrouter",
            model_name="m2",
            base_url="http://mock/v1",
            api_key="k2",
        ),
    ]

    with pytest.raises(type(error)):
        run_typed_agent_with_failover(
            result_type=SimpleVerdict,
            system_prompt="sys",
            user_prompt="usr",
            tiers=tiers,
        )

    assert len(stub.calls) == 1
