"""Testes unitários de ciclo de vida de event loop e fechamento de clientes HTTP/Redis."""

import asyncio
import gc
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self
from unittest.mock import patch

import httpx2
import pytest
from openai._base_client import AsyncHttpxClientWrapper
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel

from harness_state.change_orchestrator import (
    finish_change_wave,
    run_change_wave,
    sync_change_state_to_store,
)
from harness_state.models import (
    AffectedCapability,
    ChangeProposal,
    ExecutionWave,
)
from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    LLMTierSpec,
    build_tier_pydantic_model,
    run_agent_sync_safe,
    run_coroutine_sync_safe,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner


class StaticTextResponder:
    """Responder determinístico para `FunctionModel`."""

    def __call__(
        self,
        _messages: Sequence[ModelMessage],
        _info: AgentInfo,
    ) -> ModelResponse:
        """Retorna resposta textual estática."""
        return ModelResponse(parts=[TextPart(content="ok")])


class TrackingAsyncHttpClient(httpx2.AsyncClient):
    """Subclasse de `httpx2.AsyncClient` que registra chamadas de `aclose`."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.aclose_calls = 0

    async def aclose(self) -> None:
        """Registra o fechamento e delega para `httpx2.AsyncClient.aclose`."""
        self.aclose_calls += 1
        await super().aclose()


class TrackingClientFactory:
    """Fábrica que rastreia todos os clientes HTTP criados para um provider."""

    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self.transport = transport
        self.created: list[TrackingAsyncHttpClient] = []

    def __call__(self) -> TrackingAsyncHttpClient:
        """Cria e registra um novo `TrackingAsyncHttpClient`."""
        client = (
            TrackingAsyncHttpClient(transport=self.transport)
            if self.transport is not None
            else TrackingAsyncHttpClient()
        )
        self.created.append(client)
        return client


class LoopExceptionRecorder:
    """Handler de exceções de event loop que acumula erros capturados."""

    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []

    def __call__(
        self, _loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> None:
        """Registra o contexto de exceção reportado pelo loop."""
        self.errors.append(context)


def build_chat_completion_response(_request: httpx2.Request) -> httpx2.Response:
    """Retorna resposta mockada no formato OpenAI Chat Completions."""
    return httpx2.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "deepseek-v4.1-flash",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
            },
        },
    )


class RecordingStateStore:
    """Store assíncrono fake que registra ciclo de vida `__aenter__`/`__aexit__`."""

    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0
        self.saved_changes: list[str] = []
        self.updated_waves: list[tuple[str, int, str]] = []

    async def __aenter__(self) -> Self:
        """Registra entrada no contexto assíncrono."""
        self.entered += 1
        return self

    async def __aexit__(self, *_args: object) -> None:
        """Registra saída do contexto assíncrono."""
        self.exited += 1

    async def aclose(self) -> None:
        """Compatibilidade de fechamento explícito."""
        self.exited += 1

    async def save_change(
        self,
        proposal: ChangeProposal,
        *,
        ecosystem: str = "",
        spec_hub_sha: str = "",
    ) -> None:
        """Registra persistência da proposta."""
        self.saved_changes.append(f"{ecosystem}:{proposal.change_id}:{spec_hub_sha}")

    async def update_change_wave(
        self,
        change_id: str,
        wave: int,
        status: str,
        *,
        ecosystem: str = "",
    ) -> None:
        """Registra atualização do status de uma onda."""
        self.updated_waves.append((f"{ecosystem}:{change_id}", wave, status))


async def sample_async_value(value: int) -> int:
    """Corrotina simples para validação de `run_coroutine_sync_safe`."""
    await asyncio.sleep(0)
    return value * 2


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.bug("BUG-001")
def test_opencode_tier_uses_managed_provider_with_own_httpx2_client_and_factory() -> (
    None
):
    """Business Rule: Tier OpenCode deve usar httpx2.AsyncClient gerenciado pelo provider (sem AsyncHttpxClientWrapper.__del__)."""
    tier = LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode-go",
        model_name="deepseek-v4.1-flash",
        base_url="https://example.invalid/v1",
        api_key="test-key",
        headers=(
            ("x-opencode-session", "s1"),
            ("User-Agent", "opencode/2.2.5"),
        ),
    )

    model = build_tier_pydantic_model(tier)
    assert isinstance(model, OpenAIChatModel)
    provider: Any = model.provider
    assert isinstance(provider._own_http_client, httpx2.AsyncClient)
    assert not isinstance(provider._own_http_client, AsyncHttpxClientWrapper)
    assert callable(provider._http_client_factory)
    # Business Rule: max_retries=0 evita dobrar timeout HTTP antes do failover entre tiers.
    assert provider.client.max_retries == 0
    assert provider.client.default_headers.get("x-opencode-session") == "s1"
    assert provider.client.default_headers.get("User-Agent") == "opencode/2.2.5"


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.bug("BUG-001")
@pytest.mark.asyncio
async def test_run_agent_sync_safe_closes_provider_http_client_before_loop_exits_and_supports_reuse() -> (
    None
):
    """Business Rule: run_agent_sync_safe deve fechar o cliente HTTP do provider antes do loop encerrar e permitir reuso seguro."""
    tier = LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode-go",
        model_name="deepseek-v4.1-flash",
        base_url="https://example.invalid/v1",
        api_key="test-key",
    )
    model = build_tier_pydantic_model(tier)
    provider: Any = model.provider
    mock_transport = httpx2.MockTransport(build_chat_completion_response)
    factory = TrackingClientFactory(transport=mock_transport)
    first_client = factory()
    provider._own_http_client = first_client
    provider._http_client_factory = factory
    provider._set_http_client(first_client)

    agent: Agent[None, str] = Agent(model=model, output_type=str)

    recorder = LoopExceptionRecorder()
    current_loop = asyncio.get_running_loop()
    previous_handler = current_loop.get_exception_handler()
    current_loop.set_exception_handler(recorder)
    try:
        res1 = run_agent_sync_safe(agent, "first")
        assert res1.output == "ok"
        assert first_client.is_closed
        assert first_client.aclose_calls == 1

        res2 = run_agent_sync_safe(agent, "second")
        assert res2.output == "ok"
        assert len(factory.created) >= 2
        assert factory.created[-1].is_closed
        assert factory.created[-1].aclose_calls == 1

        gc.collect()
        await asyncio.sleep(0)
    finally:
        current_loop.set_exception_handler(previous_handler)

    assert recorder.errors == []


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.bug("BUG-001")
def test_run_coroutine_sync_safe_works_outside_running_event_loop() -> None:
    """Business Rule: run_coroutine_sync_safe executa corrotinas fora de event loop."""
    assert run_coroutine_sync_safe(sample_async_value(21)) == 42


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.bug("BUG-001")
@pytest.mark.asyncio
async def test_run_coroutine_sync_safe_works_inside_running_event_loop() -> None:
    """Business Rule: run_coroutine_sync_safe executa corrotinas dentro de event loop ativo sem RuntimeError."""
    assert run_coroutine_sync_safe(sample_async_value(21)) == 42


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
@pytest.mark.asyncio
async def test_change_orchestrator_store_sync_and_wave_run_work_inside_active_event_loop(
    tmp_path: Path,
) -> None:
    """Business Rule: Orchestrator deve rodar store e onda dentro de event loop ativo fechando o StateStore."""
    hub_dir = tmp_path / "demo-spec-hub"
    active_dir = hub_dir / "changes" / "active"
    cap_dir = hub_dir / "capabilities" / "core"
    active_dir.mkdir(parents=True)
    cap_dir.mkdir(parents=True)
    (cap_dir / "capability.yaml").write_text(
        "id: core\nname: Core\n", encoding="utf-8"
    )
    change_file = active_dir / "CHG-099-loop.md"
    change_file.write_text(
        "---\n"
        "change_id: CHG-099\n"
        "type: change\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: core\n"
        "prompts: []\n"
        "affected_capabilities:\n"
        "  - capability: core\n"
        "    role: upstream-contract\n"
        "    requirements: []\n"
        "execution_waves:\n"
        "  - wave: 1\n"
        "    repo: eduardosan/my-spoke\n"
        "    status: PENDING\n"
        "    depends_on: []\n"
        "---\n\n"
        "# CHG-099: Loop Safety\n",
        encoding="utf-8",
    )

    proposal = ChangeProposal(
        change_id="CHG-099",
        change_type="feature",
        status="APPROVED",
        primary_capability="core",
        affected_capabilities=[
            AffectedCapability(
                capability="core", role="upstream-contract", requirements=[]
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="core",
                repo="eduardosan/my-spoke",
                status="PENDING",
            )
        ],
    )
    store = RecordingStateStore()
    synced = sync_change_state_to_store(store, proposal, hub_dir, spec_hub_sha="abc123")
    assert synced is True
    assert store.entered == 1
    assert store.exited == 1
    assert len(store.saved_changes) == 1

    runner = PydanticCoderRunner(
        model_override=FunctionModel(StaticTextResponder()),
        enforce_fail_first=False,
        live_execution=False,
    )
    wave_res = run_change_wave(
        change_path=change_file,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        live_execution=False,
        enforce_fail_first=False,
        runner=runner,
        state_store=store,
        sync_workspace=False,
    )
    assert wave_res["blocked"] is False
    assert wave_res["exit_code"] == 0
    assert store.entered == 2
    assert store.exited == 2

    with patch("harness_state.change_orchestrator.record_wave_completion") as mock_rec:
        mock_rec.return_value.change_id = "CHG-099"
        mock_rec.return_value.wave = 1
        mock_rec.return_value.wave_status = "FROZEN"
        mock_rec.return_value.lifecycle_event = "wave_frozen"
        mock_rec.return_value.is_final_wave = True
        mock_rec.return_value.consolidated = True
        mock_rec.return_value.should_close_origin_issue = False
        mock_rec.return_value.unblocked_waves = []
        mock_rec.return_value.updated_paths = []
        finish_res = finish_change_wave(
            change_path=change_file,
            spec_hub_dir=hub_dir,
            wave_number=1,
            state_store=store,
        )

    assert finish_res["wave_status"] == "FROZEN"
    assert store.entered == 3
    assert store.exited == 3
    assert len(store.updated_waves) == 1
