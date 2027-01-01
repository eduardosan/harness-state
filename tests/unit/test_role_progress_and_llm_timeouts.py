"""Testes unitários para progresso intra-papel, heartbeat e timeouts LLM."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self, cast

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from harness_state.runtimes.llm_tiers import (
    DEFAULT_LLM_MAX_RETRIES,
    LLMTierKind,
    LLMTierSpec,
    build_tier_pydantic_model,
    is_failover_eligible_llm_error,
    resolve_llm_max_retries,
    resolve_role_timeout_seconds,
    run_agent_sync_safe,
)
from harness_state.runtimes.pydantic_coder import (
    DEFAULT_ROLE_HEARTBEAT_SECONDS,
    PydanticCoderRunner,
    RoleActivityTracker,
    RoleHeartbeatEmitter,
    WorkspaceToolAdapter,
    resolve_role_heartbeat_seconds,
)
from harness_state.runtimes.roles import AgentRole, RolePermission


class SlowSyncStubAgent:
    """Stub síncrono que bloqueia além do timeout configurado."""

    def __init__(self, delay_seconds: float) -> None:
        """Configura o tempo de espera simulado."""
        self.delay_seconds = delay_seconds

    def run_sync(self, _user_prompt: str) -> str:
        """Simula execução síncrona lenta."""
        time.sleep(self.delay_seconds)
        return "late"


class SlowAsyncContextAgent:
    """Stub assíncrono que registra entrada e saída do contexto ao estourar timeout."""

    def __init__(self, delay_seconds: float) -> None:
        """Inicializa o stub com atraso controlado."""
        self.delay_seconds = delay_seconds
        self.entered = False
        self.exited = False

    async def __aenter__(self) -> Self:
        """Marca abertura do contexto assíncrono."""
        self.entered = True
        return self

    async def __aexit__(
        self,
        _exc_type: object,
        _exc: object,
        _tb: object,
    ) -> None:
        """Marca fechamento limpo do contexto assíncrono."""
        self.exited = True

    async def run(self, _user_prompt: str) -> str:
        """Simula chamada de rede que excede o timeout opt-in do papel."""
        await asyncio.sleep(self.delay_seconds)
        return "late"


class StaticRoleResponder:
    """Responder determinístico para testes do `FunctionModel`."""

    def __call__(
        self,
        _messages: Sequence[ModelMessage],
        _info: AgentInfo,
    ) -> ModelResponse:
        """Retorna resposta textual fixa."""
        return ModelResponse(parts=[TextPart(content="fallback-ok")])


class FakeMCPServer:
    """Stub mínimo de servidor MCP para teste de progresso em tool calls."""

    def __init__(self) -> None:
        """Inicializa catálogo vazio de tools."""
        self.tools: dict[str, Any] = {}

    def call_tool(self, tool_name: str, _args: dict[str, Any]) -> dict[str, Any]:
        """Retorna payload simples identificando a tool acionada."""
        return {"tool": tool_name, "ok": True}


class FailOnceRoleExecutor:
    """Callable que simula ReadTimeout no primeiro tier e sucesso no segundo."""

    def __init__(self) -> None:
        """Inicializa contador de chamadas."""
        self.calls = 0

    def __call__(
        self,
        _model: object,
        _system_prompt: str,
        _role: AgentRole,
        _spoke_dir: Path,
        _usage_limits: object,
    ) -> str:
        """Levanta `httpx2.ReadTimeout` na primeira chamada e retorna sucesso na segunda."""
        self.calls += 1
        if self.calls == 1:
            request = httpx2.Request(
                "POST", "https://example.invalid/v1/chat/completions"
            )
            raise httpx2.ReadTimeout("timed out", request=request)
        return "openrouter-ok"


@pytest.mark.spec("REQ-AR-02")
def test_resolve_llm_max_retries_defaults_to_zero_and_validates_env() -> None:
    """Business Rule: HARNESS_LLM_MAX_RETRIES tem default 0 e aceita apenas inteiros não negativos."""
    assert DEFAULT_LLM_MAX_RETRIES == 0
    assert resolve_llm_max_retries({}) == 0
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "0"}) == 0
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "1"}) == 1
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "2"}) == 2
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "-1"}) == 0
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "abc"}) == 0
    assert resolve_llm_max_retries({"HARNESS_LLM_MAX_RETRIES": "  "}) == 0


@pytest.mark.spec("REQ-AR-02")
def test_resolve_role_timeout_seconds_is_opt_in_by_default() -> None:
    """Business Rule: HARNESS_ROLE_TIMEOUT_SECONDS é opt-in (default None) para não interromper execuções longas saudáveis."""
    assert resolve_role_timeout_seconds({}) is None
    assert resolve_role_timeout_seconds({"HARNESS_ROLE_TIMEOUT_SECONDS": "0"}) is None
    assert (
        resolve_role_timeout_seconds({"HARNESS_ROLE_TIMEOUT_SECONDS": "0.0"}) is None
    )
    assert resolve_role_timeout_seconds({"HARNESS_ROLE_TIMEOUT_SECONDS": "-5"}) is None
    assert resolve_role_timeout_seconds({"HARNESS_ROLE_TIMEOUT_SECONDS": "bad"}) is None
    assert (
        resolve_role_timeout_seconds({"HARNESS_ROLE_TIMEOUT_SECONDS": "1800"}) == 1800.0
    )


@pytest.mark.spec("REQ-AR-02")
def test_resolve_role_heartbeat_seconds_allows_zero_to_disable() -> None:
    """Business Rule: HARNESS_ROLE_HEARTBEAT_SECONDS tem default 45s e permite 0 para desabilitar."""
    assert DEFAULT_ROLE_HEARTBEAT_SECONDS == 45.0
    assert resolve_role_heartbeat_seconds({}) == 45.0
    assert resolve_role_heartbeat_seconds({"HARNESS_ROLE_HEARTBEAT_SECONDS": "0"}) == 0.0
    assert (
        resolve_role_heartbeat_seconds({"HARNESS_ROLE_HEARTBEAT_SECONDS": "0.0"}) == 0.0
    )
    assert (
        resolve_role_heartbeat_seconds({"HARNESS_ROLE_HEARTBEAT_SECONDS": "15"}) == 15.0
    )
    assert (
        resolve_role_heartbeat_seconds({"HARNESS_ROLE_HEARTBEAT_SECONDS": "-2"}) == 45.0
    )
    assert (
        resolve_role_heartbeat_seconds({"HARNESS_ROLE_HEARTBEAT_SECONDS": "nan"})
        == 45.0
    )


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    ("kind", "base_url", "expected_provider_name"),
    [
        (LLMTierKind.OPENCODE, "https://example.invalid/opencode/v1", "OpenAIProvider"),
        (
            LLMTierKind.OPENROUTER,
            "https://openrouter.ai/api/v1",
            "OpenRouterProvider",
        ),
        (
            LLMTierKind.OPENROUTER,
            "https://example.invalid/openrouter/v1",
            "OpenAIProvider",
        ),
        (LLMTierKind.OLLAMA, "http://127.0.0.1:11434/v1", "OllamaProvider"),
    ],
)
def test_build_tier_pydantic_model_applies_managed_timeout_and_zero_retries_to_all_tiers(
    monkeypatch: pytest.MonkeyPatch,
    kind: LLMTierKind,
    base_url: str,
    expected_provider_name: str,
) -> None:
    """Business Rule: Todos os 3 tiers devem usar cliente httpx2 gerenciado com timeout configurado e max_retries=0 por padrão."""
    monkeypatch.setenv("HARNESS_LLM_TIMEOUT_SECONDS", "180")
    monkeypatch.delenv("HARNESS_LLM_MAX_RETRIES", raising=False)
    model_name = (
        "openai/test-model"
        if expected_provider_name == "OpenRouterProvider"
        else "test-model"
    )
    tier = LLMTierSpec(
        kind=kind,
        provider_name=kind.value,
        model_name=model_name,
        base_url=base_url,
        api_key="test-key",
    )

    model = build_tier_pydantic_model(tier)
    provider: Any = model.provider
    if kind != LLMTierKind.OPENCODE:
        assert type(provider).__name__ == expected_provider_name
    assert provider.client.max_retries == 0
    assert provider.client.timeout == 180.0
    assert isinstance(provider._own_http_client, httpx2.AsyncClient)
    assert callable(provider._http_client_factory)


@pytest.mark.spec("REQ-AR-02")
def test_is_failover_eligible_llm_error_accepts_httpx2_timeouts() -> None:
    """Business Rule: Timeouts httpx2 diretos ou encadeados via __cause__ devem disparar failover LLM."""
    request = httpx2.Request("POST", "https://example.invalid/v1/chat/completions")
    read_timeout = httpx2.ReadTimeout("read timeout", request=request)
    connect_timeout = httpx2.ConnectTimeout("connect timeout", request=request)
    wrapped = RuntimeError("upstream failed")
    wrapped.__cause__ = read_timeout

    assert is_failover_eligible_llm_error(read_timeout) is True
    assert is_failover_eligible_llm_error(connect_timeout) is True
    assert is_failover_eligible_llm_error(wrapped) is True


@pytest.mark.spec("REQ-AR-02")
def test_run_agent_sync_safe_times_out_async_agent_and_closes_context() -> None:
    """Business Rule: Com timeout_seconds opt-in, run_agent_sync_safe levanta TimeoutError e fecha async with agent."""
    agent = SlowAsyncContextAgent(delay_seconds=1.0)

    with pytest.raises(TimeoutError):
        run_agent_sync_safe(
            cast(Agent[Any, Any], agent),
            "ping",
            timeout_seconds=0.05,
        )

    assert agent.entered is True
    assert agent.exited is True


@pytest.mark.spec("REQ-AR-02")
def test_run_agent_sync_safe_times_out_sync_stub_without_hanging() -> None:
    """Business Rule: Com timeout_seconds opt-in, run_agent_sync_safe levanta TimeoutError para stub síncrono travado."""
    agent = SlowSyncStubAgent(delay_seconds=2.0)
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        run_agent_sync_safe(
            cast(Agent[Any, Any], agent),
            "ping",
            timeout_seconds=0.05,
        )

    elapsed = time.monotonic() - started
    assert elapsed < 1.0


@pytest.mark.spec("REQ-AR-02")
def test_run_pydantic_ai_role_fails_over_on_httpx2_read_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: _run_pydantic_ai_role deve fazer failover para OpenRouter quando OpenCode sofre ReadTimeout."""
    executor = FailOnceRoleExecutor()
    tier_1 = LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode-go",
        model_name="m1",
        base_url="https://example.invalid/1",
        api_key="k1",
    )
    tier_2 = LLMTierSpec(
        kind=LLMTierKind.OPENROUTER,
        provider_name="openrouter",
        model_name="m2",
        base_url="https://example.invalid/2",
        api_key="k2",
    )
    runner = PydanticCoderRunner(live_execution=True)

    monkeypatch.setattr(
        "harness_state.runtimes.pydantic_coder.resolve_llm_tier_chain",
        lambda **_kwargs: [tier_1, tier_2],
    )
    monkeypatch.setattr(
        "harness_state.runtimes.pydantic_coder.build_tier_pydantic_model",
        lambda _tier: FunctionModel(StaticRoleResponder()),
    )
    monkeypatch.setattr(runner, "_execute_role_agent", executor)

    output = runner._run_pydantic_ai_role(AgentRole.TEST_ENGINEER, "brief", tmp_path)

    assert output == "openrouter-ok"
    assert executor.calls == 2


@pytest.mark.spec("REQ-AR-02")
def test_workspace_tool_adapter_emits_live_progress_and_updates_tracker(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: WorkspaceToolAdapter deve emitir progresso numerado em stderr e atualizar o RoleActivityTracker."""
    sample = tmp_path / "tests" / "test_sample.py"
    sample.parent.mkdir(parents=True)
    sample.write_text("x = 1\n", encoding="utf-8")
    tracker = RoleActivityTracker()
    adapter = WorkspaceToolAdapter(
        tmp_path,
        RolePermission.WRITE_TESTS,
        mcp_server=FakeMCPServer(),
        role_label="test_engineer",
        live_execution=True,
        activity_tracker=tracker,
    )

    adapter.list_workspace_files("tests")
    adapter.read_workspace_file("tests/test_sample.py")
    adapter.write_workspace_file("tests/test_new.py", "y = 2\n")
    adapter.call_harness_mcp("run_sensors", "{}")

    stderr = capsys.readouterr().err
    assert "↳ test_engineer [tool #1]: list_workspace_files(tests)" in stderr
    assert "↳ test_engineer [tool #2]: read_workspace_file(tests/test_sample.py)" in stderr
    assert "↳ test_engineer [tool #3]: write_workspace_file(tests/test_new.py)" in stderr
    assert "↳ test_engineer [tool #4]: call_harness_mcp(run_sensors)" in stderr
    tool_calls, last_action, idle_seconds = tracker.snapshot()
    assert tool_calls == 4
    assert "call_harness_mcp(run_sensors)" in last_action
    assert idle_seconds >= 0.0


@pytest.mark.spec("REQ-AR-02")
def test_role_heartbeat_emitter_reports_waiting_and_tool_activity_and_stops(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: RoleHeartbeatEmitter reporta espera inicial ou atividade de tools e para imediatamente no stop."""
    tracker = RoleActivityTracker()
    emitter = RoleHeartbeatEmitter(
        role_label="test_engineer",
        enabled=True,
        interval_seconds=0.05,
        tracker=tracker,
    )
    emitter.start()
    time.sleep(0.08)
    waiting_err = capsys.readouterr().err
    assert "⏳ test_engineer em execução (" in waiting_err
    assert "aguardando resposta LLM" in waiting_err

    tracker.record("read_workspace_file", "tests/test_bug.py")
    time.sleep(0.08)
    emitter.stop()

    active_err = capsys.readouterr().err
    assert "1 tool(s), última: read_workspace_file(tests/test_bug.py)" in active_err

    time.sleep(0.12)
    after_stop_err = capsys.readouterr().err
    assert after_stop_err == ""
