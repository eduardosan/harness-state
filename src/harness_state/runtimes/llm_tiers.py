"""Heurística canônica de failover LLM em 3 tiers (`opencode → openrouter → ollama`).

Centraliza a resolução de provedores e modelos para todos os agentes e para o
LLM-as-a-Judge (`PydanticValidatorRunner` / `judge.py`), garantindo que:

1. A ordem de prioridade seja sempre ``opencode -> openrouter -> ollama``.
2. O orçamento/compactação de tokens (``token_budget_enabled``) seja aplicado
   exclusivamente quando o provedor ativo for o fallback ``ollama``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import inspect
import math
import os
import sys
import uuid
from collections.abc import Coroutine, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx2
from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel
from pydantic_ai import Agent, PromptedOutput, UsageLimits
from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    OutputTokenLimitExceeded,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings

DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_OPENCODE_MODEL = "deepseek-v4.1-flash"
DEFAULT_OPENCODE_USER_AGENT = "opencode/2.2.5"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "openrouter/free"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_OLLAMA_API_KEY = "ollama"
DEFAULT_OLLAMA_MODEL = "agentic-qwen"
DEFAULT_OLLAMA_SECONDARY_MODEL = "qwen2.5-coder:14b"
DEFAULT_LLM_HTTP_TIMEOUT_SECONDS = 300.0
DEFAULT_LLM_MAX_RETRIES = 0

LLM_FAILOVER_EXCEPTIONS: tuple[type[Exception], ...] = (
    ModelAPIError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    OutputTokenLimitExceeded,
    ContentFilterError,
    OpenAIError,
    httpx2.HTTPError,
    TimeoutError,
    ConnectionError,
)


def is_failover_eligible_llm_error(exc: BaseException) -> bool:
    """Verifica se uma exceção (ou sua cadeia ``__cause__``) justifica failover LLM.

    Erros de provedor, rede, timeout ou limites do modelo habilitam failover entre
    tiers; erros locais ou de programação devem propagar sem mascaramento.

    Args:
        exc: Exceção capturada durante a execução do tier LLM.

    Returns:
        ``True`` se ``exc`` ou alguma causa em ``__cause__`` for elegível a failover.
    """
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, LLM_FAILOVER_EXCEPTIONS):
            return True
        seen.add(id(current))
        current = current.__cause__
    return False


def resolve_llm_http_timeout_seconds(
    environ: Mapping[str, str] | None = None,
) -> float:
    """Resolve timeout HTTP (em segundos) para chamadas OpenAI-compatible."""
    env_map = environ if environ is not None else os.environ
    raw = env_map.get("HARNESS_LLM_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_LLM_HTTP_TIMEOUT_SECONDS
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_LLM_HTTP_TIMEOUT_SECONDS
    if not math.isfinite(parsed) or parsed <= 0:
        return DEFAULT_LLM_HTTP_TIMEOUT_SECONDS
    return parsed


def resolve_llm_max_retries(
    environ: Mapping[str, str] | None = None,
) -> int:
    """Resolve o limite de retries do SDK OpenAI por requisição HTTP.

    Args:
        environ: Mapa opcional de variáveis de ambiente (default: `os.environ`).

    Returns:
        Inteiro não negativo lido de `HARNESS_LLM_MAX_RETRIES` ou `0` por padrão
        para evitar dobrar o timeout antes do failover entre tiers.
    """
    env_map = environ if environ is not None else os.environ
    raw = env_map.get("HARNESS_LLM_MAX_RETRIES", "").strip()
    if raw.isascii() and raw.isdigit():
        return int(raw)
    return DEFAULT_LLM_MAX_RETRIES


def resolve_role_timeout_seconds(
    environ: Mapping[str, str] | None = None,
) -> float | None:
    """Resolve timeout opt-in (em segundos) para execução completa de um papel.

    Args:
        environ: Mapa opcional de variáveis de ambiente (default: `os.environ`).

    Returns:
        Float positivo lido de `HARNESS_ROLE_TIMEOUT_SECONDS` ou `None` quando
        ausente/inválido/zero (sem limite wall-clock por padrão).
    """
    env_map = environ if environ is not None else os.environ
    raw = env_map.get("HARNESS_ROLE_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


class LLMTierKind(StrEnum):
    """Tipos canônicos de provedor na cadeia de failover LLM."""

    OPENCODE = "opencode"
    OPENROUTER = "openrouter"
    OLLAMA = "ollama"


@dataclass(frozen=True, slots=True)
class LLMTierSpec:
    """Especificação imutável de um tier LLM resolvido.

    Attributes:
        kind: Categoria canônica do provedor (`opencode`, `openrouter` ou `ollama`).
        provider_name: Identificador descritivo do provedor.
        model_name: Nome do modelo sem prefixo redundante do provedor quando aplicável.
        base_url: URL base OpenAI-compatible do provedor.
        api_key: Chave de autenticação (ou placeholder quando não configurada).
        headers: Cabeçalhos HTTP adicionais imutáveis exigidos pelo provedor.
    """

    kind: LLMTierKind
    provider_name: str
    model_name: str
    base_url: str
    api_key: str
    headers: tuple[tuple[str, str], ...] = ()

    @property
    def is_ollama_fallback(self) -> bool:
        """Indica se este tier corresponde ao fallback local Ollama."""
        return self.kind == LLMTierKind.OLLAMA

    @property
    def token_budget_enabled(self) -> bool:
        """Indica se o orçamento de tokens deve ser aplicado (somente Ollama)."""
        return self.kind == LLMTierKind.OLLAMA


def is_ollama_provider_name(provider: str | None) -> bool:
    """Verifica se o nome de provedor informado refere-se ao fallback Ollama.

    Args:
        provider: Nome opcional do provedor ativo (ex.: `opencode`, `openrouter`, `ollama`).

    Returns:
        True somente quando o provedor normalizado for `ollama`.
    """
    if not provider:
        return False
    return provider.strip().lower() == LLMTierKind.OLLAMA.value


def strip_opencode_prefix(model_name: str) -> str:
    """Remove prefixos `opencode-go/` ou `opencode/` do nome do modelo."""
    cleaned = model_name.strip()
    if cleaned.startswith("opencode-go/"):
        return cleaned[len("opencode-go/") :]
    if cleaned.startswith("opencode/"):
        return cleaned[len("opencode/") :]
    return cleaned


def is_opencode_model_name(model_name: str) -> bool:
    """Indica se o identificador do modelo pertence explicitamente ao OpenCode."""
    lowered = model_name.strip().lower()
    return lowered.startswith(("opencode/", "opencode-go/"))


def is_openrouter_model_name(model_name: str) -> bool:
    """Indica se o identificador do modelo pertence explicitamente ao OpenRouter."""
    return model_name.strip().lower().startswith("openrouter/")


def is_local_or_ollama_base_url(base_url: str, api_key: str) -> bool:
    """Detecta se `base_url`/`api_key` apontam para um endpoint Ollama."""
    lowered_url = base_url.strip().lower()
    return (
        api_key.strip().lower() == DEFAULT_OLLAMA_API_KEY
        or ":1143" in lowered_url
        or "ollama" in lowered_url
    )


def build_opencode_headers(env_map: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Constrói os cabeçalhos padrão para chamadas ao endpoint OpenCode."""
    headers: list[tuple[str, str]] = [
        ("x-opencode-session", str(uuid.uuid4())),
        ("User-Agent", DEFAULT_OPENCODE_USER_AGENT),
    ]
    org_id = env_map.get("OPENCODE_ORG_ID", "").strip()
    if org_id:
        headers.append(("x-opencode-org-id", org_id))
    return tuple(headers)


def resolve_opencode_model(
    env_map: Mapping[str, str],
    for_judge: bool,
    primary_model_override: str,
) -> str:
    """Resolve o nome do modelo OpenCode sem prefixos redundantes."""
    if primary_model_override and is_opencode_model_name(primary_model_override):
        return strip_opencode_prefix(primary_model_override)
    if for_judge:
        judge_specific = env_map.get("OPENCODE_JUDGE_MODEL", "").strip()
        if judge_specific:
            return strip_opencode_prefix(judge_specific)
        llm_judge = (
            env_map.get("LLM_JUDGE_MODEL", "").strip()
            or env_map.get("JUDGE_MODEL", "").strip()
        )
        if is_opencode_model_name(llm_judge):
            return strip_opencode_prefix(llm_judge)
    explicit = env_map.get("OPENCODE_MODEL", "").strip()
    if explicit:
        return strip_opencode_prefix(explicit)
    default_llm = env_map.get("LLM_DEFAULT_MODEL", "").strip()
    if is_opencode_model_name(default_llm):
        return strip_opencode_prefix(default_llm)
    return DEFAULT_OPENCODE_MODEL


def resolve_openrouter_model(
    env_map: Mapping[str, str],
    for_judge: bool,
    primary_model_override: str,
) -> str:
    """Resolve o nome do modelo OpenRouter."""
    if primary_model_override and is_openrouter_model_name(primary_model_override):
        return primary_model_override.strip()
    if for_judge:
        judge_specific = env_map.get("OPENROUTER_JUDGE_MODEL", "").strip()
        if judge_specific:
            return judge_specific
        llm_judge = (
            env_map.get("LLM_JUDGE_MODEL", "").strip()
            or env_map.get("JUDGE_MODEL", "").strip()
        )
        if is_openrouter_model_name(llm_judge):
            return llm_judge
    explicit = env_map.get("OPENROUTER_MODEL", "").strip()
    if explicit:
        return explicit
    return DEFAULT_OPENROUTER_MODEL


def resolve_ollama_model(
    env_map: Mapping[str, str],
    for_judge: bool,
    primary_model_override: str,
    fallback_model_override: str,
) -> str:
    """Resolve o nome do modelo Ollama para o fallback local."""
    if fallback_model_override.strip():
        return fallback_model_override.strip()
    if for_judge:
        judge_fb = (
            env_map.get("LLM_JUDGE_FALLBACK_MODEL", "").strip()
            or env_map.get("JUDGE_FALLBACK_MODEL", "").strip()
        )
        if judge_fb:
            return judge_fb
        judge_primary = (
            env_map.get("JUDGE_MODEL", "").strip()
            or env_map.get("LLM_JUDGE_MODEL", "").strip()
            or env_map.get("HARNESS_JUDGE_MODEL", "").strip()
        )
        if (
            judge_primary
            and not is_opencode_model_name(judge_primary)
            and not is_openrouter_model_name(judge_primary)
        ):
            return judge_primary
    if (
        primary_model_override.strip()
        and not is_opencode_model_name(primary_model_override)
        and not is_openrouter_model_name(primary_model_override)
    ):
        return primary_model_override.strip()
    return (
        env_map.get("OLLAMA_MODEL", "").strip()
        or env_map.get("AIDER_MODEL", "").replace("openai/", "").strip()
        or DEFAULT_OLLAMA_MODEL
    )


def resolve_ollama_endpoint(
    env_map: Mapping[str, str],
    base_url_override: str,
    api_key_override: str,
) -> tuple[str, str]:
    """Resolve URL base e API key do endpoint Ollama."""
    base_url = (
        base_url_override.strip()
        or env_map.get("OLLAMA_PROXY_URL", "").strip()
        or env_map.get("OPENAI_BASE_URL", "").strip()
        or env_map.get("OPENAI_API_BASE", "").strip()
        or env_map.get("LLM_INTERNAL_BASE_URL", "").strip()
        or env_map.get("LLM_BASE_URL", "").strip()
        or env_map.get("LLM_EXTERNAL_BASE_URL", "").strip()
        or env_map.get("OLLAMA_BASE_URL", "").strip()
        or DEFAULT_OLLAMA_BASE_URL
    )
    api_key = (
        api_key_override.strip()
        or env_map.get("OLLAMA_API_KEY", "").strip()
        or env_map.get("OPENAI_API_KEY", "").strip()
        or env_map.get("LLM_API_KEY", "").strip()
        or DEFAULT_OLLAMA_API_KEY
    )
    return base_url, api_key


def resolve_llm_tier_chain(
    environ: Mapping[str, str] | None = None,
    *,
    for_judge: bool = False,
    primary_model_override: str = "",
    fallback_model_override: str = "",
    base_url_override: str = "",
    api_key_override: str = "",
    include_unconfigured: bool = False,
    include_secondary_ollama: bool = False,
) -> list[LLMTierSpec]:
    """Constrói a cadeia ordenada de failover `opencode → openrouter → ollama`.

    Args:
        environ: Mapa opcional de variáveis de ambiente (default: `os.environ`).
        for_judge: Quando True, prioriza variáveis específicas do Judge.
        primary_model_override: Modelo primário explícito informado pelo chamador.
        fallback_model_override: Modelo de fallback Ollama explícito.
        base_url_override: Endpoint explícito (ex.: override de teste/CLI).
        api_key_override: Chave explícita (ex.: override de teste/CLI).
        include_unconfigured: Inclui OpenCode/OpenRouter mesmo sem chave configurada.
        include_secondary_ollama: Adiciona tier secundário Ollama se distinto.

    Returns:
        Lista ordenada de `LLMTierSpec` respeitando `opencode → openrouter → ollama`.
    """
    env_map = environ if environ is not None else os.environ
    tiers: list[LLMTierSpec] = []

    opencode_key = env_map.get("OPENCODE_API_KEY", "").strip()
    opencode_explicit = bool(
        is_opencode_model_name(primary_model_override)
        or env_map.get("OPENCODE_BASE_URL", "").strip()
    )
    if opencode_key or opencode_explicit or include_unconfigured:
        tiers.append(
            LLMTierSpec(
                kind=LLMTierKind.OPENCODE,
                provider_name="opencode-go",
                model_name=resolve_opencode_model(
                    env_map, for_judge, primary_model_override
                ),
                base_url=(
                    env_map.get("OPENCODE_BASE_URL", "").strip()
                    or DEFAULT_OPENCODE_BASE_URL
                ),
                api_key=opencode_key or "unconfigured",
                headers=build_opencode_headers(env_map),
            )
        )

    openrouter_key = (
        env_map.get("OPENROUTER_API_KEY", "").strip()
        or env_map.get("OPEN_ROUTER_API_KEY", "").strip()
    )
    openrouter_explicit = is_openrouter_model_name(primary_model_override)
    if openrouter_key or openrouter_explicit or include_unconfigured:
        tiers.append(
            LLMTierSpec(
                kind=LLMTierKind.OPENROUTER,
                provider_name="openrouter",
                model_name=resolve_openrouter_model(
                    env_map, for_judge, primary_model_override
                ),
                base_url=(
                    env_map.get("OPENROUTER_BASE_URL", "").strip()
                    or DEFAULT_OPENROUTER_BASE_URL
                ),
                api_key=openrouter_key or "unconfigured",
            )
        )

    ollama_url, ollama_key = resolve_ollama_endpoint(
        env_map, base_url_override, api_key_override
    )
    ollama_model = resolve_ollama_model(
        env_map, for_judge, primary_model_override, fallback_model_override
    )
    tiers.append(
        LLMTierSpec(
            kind=LLMTierKind.OLLAMA,
            provider_name="ollama",
            model_name=ollama_model,
            base_url=ollama_url,
            api_key=ollama_key,
        )
    )

    if include_secondary_ollama:
        secondary_model = (
            env_map.get("OLLAMA_SECONDARY_MODEL", "").strip()
            or DEFAULT_OLLAMA_SECONDARY_MODEL
        )
        if secondary_model != ollama_model:
            tiers.append(
                LLMTierSpec(
                    kind=LLMTierKind.OLLAMA,
                    provider_name="ollama",
                    model_name=secondary_model,
                    base_url=ollama_url,
                    api_key=ollama_key,
                )
            )

    return tiers


class ManagedAsyncHttpxClientFactory:
    """Fábrica de `httpx2.AsyncClient` sem `AsyncHttpxClientWrapper.__del__`.

    Permite que o `Provider` do Pydantic AI feche o cliente na mesma loop da
    execução (`async with agent:`) e crie outro cliente limpo caso o mesmo
    modelo seja reutilizado em outro event loop.
    """

    def __init__(self, timeout: float) -> None:
        """Inicializa a fábrica com o timeout HTTP configurado.

        Args:
            timeout: Timeout em segundos aplicado aos clientes criados.
        """
        self._timeout = timeout

    def __call__(self) -> httpx2.AsyncClient:
        """Cria uma nova instância limpa de `httpx2.AsyncClient`."""
        return httpx2.AsyncClient(timeout=self._timeout)


def build_managed_openai_client(
    base_url: str,
    api_key: str,
    *,
    default_headers: Mapping[str, str] | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
) -> tuple[AsyncOpenAI, httpx2.AsyncClient, ManagedAsyncHttpxClientFactory]:
    """Constrói `AsyncOpenAI` com `httpx2.AsyncClient` gerenciado e retries explícitos.

    Args:
        base_url: URL base OpenAI-compatible do provedor.
        api_key: Chave de autenticação do provedor.
        default_headers: Cabeçalhos HTTP adicionais opcionais.
        timeout: Timeout HTTP em segundos (default: `resolve_llm_http_timeout_seconds()`).
        max_retries: Limite de retries do SDK (default: `resolve_llm_max_retries()`).

    Returns:
        Tupla `(client, http_client, factory)` pronta para injeção no provider.
    """
    effective_timeout = (
        timeout if timeout is not None else resolve_llm_http_timeout_seconds()
    )
    effective_retries = (
        max_retries if max_retries is not None else resolve_llm_max_retries()
    )
    factory = ManagedAsyncHttpxClientFactory(timeout=effective_timeout)
    http_client = factory()
    client = AsyncOpenAI(
        base_url=base_url,
        api_key=api_key,
        default_headers=dict(default_headers) if default_headers else None,
        timeout=effective_timeout,
        max_retries=effective_retries,
        http_client=http_client,
    )
    return client, http_client, factory


def attach_managed_http_client(
    provider: Any,
    http_client: httpx2.AsyncClient,
    factory: ManagedAsyncHttpxClientFactory,
) -> Any:
    """Anexa referências de ciclo de vida do `httpx2.AsyncClient` ao provider.

    Args:
        provider: Provider Pydantic AI baseado em `_OpenAISDKProvider`.
        http_client: Cliente `httpx2.AsyncClient` criado pela fábrica gerenciada.
        factory: Fábrica usada para recriar clientes limpos em novos loops.

    Returns:
        A própria instância de `provider` com atributos de gerenciamento anexados.
    """
    provider._own_http_client = http_client
    provider._http_client_factory = factory
    return provider


class ManagedOpenAICompatibleProvider(OpenAICompatibleProvider):
    """Provedor OpenAI-compatible com cliente `httpx2.AsyncClient` gerenciado.

    Evita o `AsyncHttpxClientWrapper.__del__` interno do SDK OpenAI, que agenda
    `aclose()` no loop já encerrado durante garbage collection e emite
    `RuntimeError: Event loop is closed`.
    """

    def __init__(
        self,
        name: str,
        *,
        base_url: str,
        api_key: str,
        default_headers: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_LLM_HTTP_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_LLM_MAX_RETRIES,
    ) -> None:
        """Inicializa o provedor com fábrica gerenciada de `httpx2.AsyncClient`.

        Args:
            name: Identificador do provedor (ex.: `opencode-go`).
            base_url: URL base da API OpenAI-compatible.
            api_key: Chave de API do provedor.
            default_headers: Cabeçalhos HTTP adicionais opcionais.
            timeout: Timeout HTTP em segundos.
            max_retries: Limite de retries do SDK OpenAI.
        """
        client, http_client, factory = build_managed_openai_client(
            base_url=base_url,
            api_key=api_key,
            default_headers=default_headers,
            timeout=timeout,
            max_retries=max_retries,
        )
        super().__init__(name, openai_client=client)
        attach_managed_http_client(self, http_client, factory)


def build_tier_pydantic_model(tier: LLMTierSpec) -> OpenAIChatModel:
    """Instancia `OpenAIChatModel` do Pydantic AI correspondente ao `tier`.

    Aplica cliente `httpx2.AsyncClient` gerenciado, `timeout` e `max_retries`
    consistentes nos três tiers (`opencode`, `openrouter`, `ollama`).

    Args:
        tier: Especificação do tier LLM resolvido.

    Returns:
        Instância de `OpenAIChatModel` pronta para uso no `Agent`.
    """
    timeout = resolve_llm_http_timeout_seconds()
    max_retries = resolve_llm_max_retries()
    if tier.kind == LLMTierKind.OPENCODE:
        return OpenAIChatModel(
            tier.model_name,
            provider=ManagedOpenAICompatibleProvider(
                tier.provider_name or "opencode-go",
                base_url=tier.base_url,
                api_key=tier.api_key or "unconfigured",
                default_headers=dict(tier.headers) if tier.headers else None,
                timeout=timeout,
                max_retries=max_retries,
            ),
        )
    if tier.kind == LLMTierKind.OPENROUTER:
        openrouter_base = tier.base_url or DEFAULT_OPENROUTER_BASE_URL
        client, http_client, factory = build_managed_openai_client(
            base_url=openrouter_base,
            api_key=tier.api_key or "unconfigured",
            timeout=timeout,
            max_retries=max_retries,
        )
        custom_base = openrouter_base.rstrip("/")
        if custom_base and custom_base != DEFAULT_OPENROUTER_BASE_URL.rstrip("/"):
            provider: Any = OpenAIProvider(openai_client=client)
        else:
            provider = OpenRouterProvider(openai_client=client)
        return OpenAIChatModel(
            tier.model_name,
            provider=attach_managed_http_client(provider, http_client, factory),
        )
    ollama_client, ollama_http, ollama_factory = build_managed_openai_client(
        base_url=tier.base_url,
        api_key=tier.api_key or DEFAULT_OLLAMA_API_KEY,
        timeout=timeout,
        max_retries=max_retries,
    )
    ollama_provider = attach_managed_http_client(
        OllamaProvider(openai_client=ollama_client),
        ollama_http,
        ollama_factory,
    )
    return OpenAIChatModel(tier.model_name, provider=ollama_provider)


class LLMTiersExhaustedError(RuntimeError):
    """Levantada quando todos os tiers da cadeia `opencode -> openrouter -> ollama` falham."""


def has_running_event_loop() -> bool:
    """Indica se há um event loop asyncio ativo na thread corrente.

    Returns:
        `True` quando existe um loop ativo, `False` caso contrário.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def run_coroutine_sync_safe[ResultT](coro: Coroutine[Any, Any, ResultT]) -> ResultT:
    """Executa uma corrotina de forma síncrona com segurança em qualquer contexto.

    Quando não há event loop ativo na thread atual, delega diretamente para
    `asyncio.run(coro)`. Quando já existe um loop rodando, executa
    `asyncio.run(coro)` em uma thread dedicada com `contextvars.Context`
    isolado para evitar `RuntimeError: asyncio.run() cannot be called from a
    running event loop`.

    Args:
        coro: Corrotina Python a executar até a conclusão.

    Returns:
        Valor retornado pela corrotina.
    """
    if not has_running_event_loop():
        return asyncio.run(coro)
    ctx = contextvars.Context()
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(ctx.run, asyncio.run, coro).result()


def supports_async_agent_context(agent: Any) -> bool:
    """Indica se `agent` suporta `async with agent:` e `await agent.run(...)`.

    Args:
        agent: Instância de `pydantic_ai.Agent` ou stub síncrono de teste.

    Returns:
        `True` quando expõe `async def run` e protocolo de contexto assíncrono.
    """
    return (
        inspect.iscoroutinefunction(getattr(agent, "run", None))
        and hasattr(agent, "__aenter__")
        and hasattr(agent, "__aexit__")
    )


async def execute_agent_async_isolated(
    agent: Any,
    user_prompt: str,
    usage_limits: UsageLimits | None,
    timeout_seconds: float | None = None,
) -> Any:
    """Executa `agent.run` dentro de `async with agent:` fechando clientes HTTP.

    Args:
        agent: Instância configurada de `pydantic_ai.Agent`.
        user_prompt: Prompt textual enviado ao agente.
        usage_limits: Limites opcionais de uso (`UsageLimits`).
        timeout_seconds: Timeout opt-in em segundos para a execução completa.

    Returns:
        Resultado retornado por `agent.run`.
    """
    async with agent:
        coro = (
            agent.run(user_prompt)
            if usage_limits is None
            else agent.run(user_prompt, usage_limits=usage_limits)
        )
        if timeout_seconds is not None and timeout_seconds > 0:
            return await asyncio.wait_for(coro, timeout=timeout_seconds)
        return await coro


def run_agent_in_clean_loop(
    agent: Any,
    user_prompt: str,
    usage_limits: UsageLimits | None,
    timeout_seconds: float | None = None,
) -> Any:
    """Executa um agente em um event loop limpo ou cai para stub síncrono legado.

    Args:
        agent: Instância de `pydantic_ai.Agent` ou stub síncrono.
        user_prompt: Prompt textual enviado ao agente.
        usage_limits: Limites opcionais de uso (`UsageLimits`).
        timeout_seconds: Timeout opt-in em segundos aplicado ao agente async.

    Returns:
        Resultado retornado pela execução do agente.
    """
    if supports_async_agent_context(agent):
        return asyncio.run(
            execute_agent_async_isolated(
                agent, user_prompt, usage_limits, timeout_seconds
            )
        )
    if usage_limits is None:
        return agent.run_sync(user_prompt)
    return agent.run_sync(user_prompt, usage_limits=usage_limits)


def run_agent_sync_safe(
    agent: Agent[Any, Any],
    user_prompt: str,
    *,
    usage_limits: UsageLimits | None = None,
    timeout_seconds: float | None = None,
) -> Any:
    """Executa um agente com segurança em thread, contexto e event loop isolados.

    Executa sempre em uma thread dedicada via `ThreadPoolExecutor` com um
    `contextvars.Context` vazio, evitando tanto
    `RuntimeError: This event loop is already running` quando chamado dentro de
    um event loop asyncio ativo quanto o bloqueio de callbacks síncronos do
    Pydantic AI (`_in_sync_callback`) ao rodar dentro de uma tool síncrona.
    Para agentes reais, entra em `async with agent:` dentro de `asyncio.run`
    para fechar todos os clientes `httpx2.AsyncClient` antes do loop encerrar.
    Quando `usage_limits` é `None`, não repassa o kwarg para preservar
    compatibilidade com stubs legados. `timeout_seconds` é opt-in.

    Args:
        agent: Instância configurada de `pydantic_ai.Agent`.
        user_prompt: Prompt textual enviado ao agente.
        usage_limits: Limites opcionais de uso (`UsageLimits`) repassados ao agente.
        timeout_seconds: Timeout opt-in em segundos para execução do agente.

    Returns:
        Resultado retornado pela execução do agente.

    Raises:
        TimeoutError: Se `timeout_seconds` positivo expirar antes da conclusão.
    """
    ctx = contextvars.Context()
    is_async_agent = supports_async_agent_context(agent)
    effective_timeout = (
        timeout_seconds if timeout_seconds is not None and timeout_seconds > 0 else None
    )
    executor = ThreadPoolExecutor(max_workers=1)
    timed_out = False
    try:
        future = executor.submit(
            ctx.run,
            run_agent_in_clean_loop,
            agent,
            user_prompt,
            usage_limits,
            effective_timeout,
        )
        if is_async_agent or effective_timeout is None:
            return future.result()
        return future.result(timeout=effective_timeout)
    except concurrent.futures.TimeoutError as exc:
        timed_out = True
        executor.shutdown(wait=False, cancel_futures=True)
        raise TimeoutError(
            f"Execução do agente excedeu timeout de {effective_timeout:.0f}s."
        ) from exc
    finally:
        if not timed_out:
            executor.shutdown(wait=True)


def run_typed_agent[OutputModelT: BaseModel](
    result_type: type[OutputModelT],
    system_prompt: str,
    user_prompt: str,
    model: object,
    *,
    retries: int = 3,
    model_settings: ModelSettings | None = None,
) -> OutputModelT:
    """Executa um `pydantic_ai.Agent` tipado com `PromptedOutput`.

    Usa `PromptedOutput(result_type)` para não enviar definições sintéticas de
    ferramenta (`final_result`) a modelos locais/Ollama.

    Args:
        result_type: Modelo Pydantic esperado como resposta.
        system_prompt: Instruções de sistema do agente.
        user_prompt: Prompt de entrada para avaliação.
        model: Modelo Pydantic AI (`OpenAIChatModel`, `FunctionModel`, etc.).
        retries: Quantidade máxima de tentativas de validação estruturada.
        model_settings: Configurações opcionais do modelo (default: temperature 0.0).

    Returns:
        Instância validada de `result_type`.
    """
    agent = Agent(
        model=model,  # type: ignore[arg-type]
        output_type=PromptedOutput(result_type),
        system_prompt=system_prompt,
        retries=retries,
        model_settings=model_settings or ModelSettings(temperature=0.0),
    )
    run_result = run_agent_sync_safe(agent, user_prompt)
    return run_result.output


def truncate_prompt_for_ollama(
    user_prompt: str,
    tier: LLMTierSpec,
    token_budget: int | None,
) -> str:
    """Trunca `user_prompt` exclusivamente quando o tier ativo é o fallback Ollama.

    Args:
        user_prompt: Prompt completo construído para o agente.
        tier: Especificação do tier LLM em tentativa.
        token_budget: Limite aproximado de tokens (4 caracteres/token).

    Returns:
        Prompt original nos tiers cloud ou truncado no fallback Ollama.
    """
    if not tier.is_ollama_fallback or token_budget is None or token_budget <= 0:
        return user_prompt
    max_chars = token_budget * 4
    if len(user_prompt) <= max_chars:
        return user_prompt
    return user_prompt[:max_chars]


def run_typed_agent_with_failover[OutputModelT: BaseModel](
    result_type: type[OutputModelT],
    system_prompt: str,
    user_prompt: str,
    tiers: list[LLMTierSpec] | None = None,
    token_budget: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[OutputModelT, LLMTierSpec]:
    """Executa agente tipado percorrendo a cadeia `opencode -> openrouter -> ollama`.

    O truncamento por `token_budget` é aplicado exclusivamente no fallback `ollama`.
    Falhas de cada tier são registradas explicitamente em stderr antes de avançar.

    Args:
        result_type: Modelo Pydantic esperado como saída estruturada.
        system_prompt: Prompt de sistema do papel executado.
        user_prompt: Contexto de entrada do agente.
        tiers: Lista explícita opcional de tiers; quando omitida resolve do ambiente.
        token_budget: Limite de tokens aplicado somente quando `tier.is_ollama_fallback`.
        environ: Mapa opcional de variáveis de ambiente para resolução de tiers.

    Returns:
        Tupla `(veredito_tipado, tier_que_respondeu)`.

    Raises:
        LLMTiersExhaustedError: Quando todos os tiers falham ou a cadeia está vazia.
    """
    resolved_tiers = (
        tiers if tiers is not None else resolve_llm_tier_chain(environ=environ)
    )
    if not resolved_tiers:
        raise LLMTiersExhaustedError("Nenhum tier LLM configurado para execução.")

    errors: list[str] = []
    for tier in resolved_tiers:
        effective_prompt = truncate_prompt_for_ollama(user_prompt, tier, token_budget)
        try:
            model = build_tier_pydantic_model(tier)
            verdict = run_typed_agent(
                result_type=result_type,
                system_prompt=system_prompt,
                user_prompt=effective_prompt,
                model=model,
            )
            return verdict, tier
        except LLM_FAILOVER_EXCEPTIONS as exc:
            detail = f"{tier.kind.value}/{tier.model_name}: {exc}"
            errors.append(detail)
            sys.stderr.write(f"Aviso: failover LLM após falha em {detail}\n")

    raise LLMTiersExhaustedError("Todos os tiers LLM falharam: " + "; ".join(errors))
