"""Testes unitários para rótulos de modelos LLM e erros do adaptador MCP."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from harness_state.runtimes import pydantic_coder
from harness_state.runtimes.llm_tiers import LLMTierKind, LLMTierSpec
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderConfig,
    PydanticCoderRunner,
    WorkspaceToolAdapter,
    resolve_pydantic_coder_settings,
)
from harness_state.runtimes.roles import AgentRole


class StubMCPServer:
    """Servidor MCP mínimo para testar tratamento de erros no adaptador."""

    def __init__(self, tools: dict[str, object]) -> None:
        """Inicializa o stub com o mapa de tools registradas."""
        self.tools = tools

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Simula despacho MCP levantando KeyError para tools desconhecidas."""
        _ = arguments
        if name not in self.tools:
            raise KeyError(f"Tool MCP desconhecida: {name}")
        return {"ok": True, "tool": name}


@pytest.mark.spec("REQ-AR-02")
def test_call_harness_mcp_unknown_tool_returns_error_with_available_tools(
    tmp_path: Path,
) -> None:
    """Business Rule: Tool MCP inexistente retorna ERRO listando tools disponíveis sem levantar KeyError."""
    mcp_server = StubMCPServer(
        tools={
            "list_capabilities": object(),
            "inspect_capability": object(),
        }
    )
    adapter = WorkspaceToolAdapter(
        spoke_dir=tmp_path,
        permission=pydantic_coder.RolePermission.READ_ONLY,
        mcp_server=mcp_server,
    )

    result = adapter.call_harness_mcp("tool_inexistente", "{}")

    assert result.startswith("ERRO:")
    assert "list_capabilities" in result
    assert "inspect_capability" in result


@pytest.mark.spec("REQ-AR-02")
def test_call_harness_mcp_invalid_json_returns_error_string(tmp_path: Path) -> None:
    """Business Rule: Argumentos JSON inválidos em call_harness_mcp retornam ERRO sem levantar JSONDecodeError."""
    mcp_server = StubMCPServer(tools={"list_capabilities": object()})
    adapter = WorkspaceToolAdapter(
        spoke_dir=tmp_path,
        permission=pydantic_coder.RolePermission.READ_ONLY,
        mcp_server=mcp_server,
    )

    result = adapter.call_harness_mcp("list_capabilities", "{invalid json")

    assert result.startswith("ERRO:")


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    ("kind", "provider_name", "model_name", "expected_label"),
    [
        (
            LLMTierKind.OPENROUTER,
            "openrouter",
            "openrouter/free",
            "openrouter/free",
        ),
        (
            LLMTierKind.OPENROUTER,
            "openrouter",
            "anthropic/claude-sonnet-4",
            "openrouter/anthropic/claude-sonnet-4",
        ),
        (
            LLMTierKind.OPENCODE,
            "opencode-go",
            "deepseek-v4.1-flash",
            "opencode/deepseek-v4.1-flash",
        ),
        (
            LLMTierKind.OLLAMA,
            "ollama",
            "agentic-qwen:14b",
            "ollama/agentic-qwen:14b",
        ),
    ],
)
def test_format_tier_label_avoids_duplicate_provider_prefix(
    kind: LLMTierKind,
    provider_name: str,
    model_name: str,
    expected_label: str,
) -> None:
    """Business Rule: format_tier_label formata provedor/modelo sem duplicar prefixos como openrouter/openrouter/."""
    tier = LLMTierSpec(
        kind=kind,
        provider_name=provider_name,
        model_name=model_name,
        base_url="https://example.invalid/v1",
        api_key="test-key",
    )

    assert pydantic_coder.format_tier_label(tier) == expected_label


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pydantic_coder_settings_prefers_opencode_model_over_hardcoded_default() -> None:
    """Business Rule: Sem LLM_DEFAULT_MODEL, resolve_pydantic_coder_settings usa OPENCODE_MODEL em vez de agentic-qwen:7b."""
    settings = resolve_pydantic_coder_settings(
        {
            "OPENCODE_MODEL": "opencode-go/deepseek-v4.1-flash",
            "AIDER_MODEL": "openai/agentic-qwen:14b",
        }
    )

    assert settings.model_name == "opencode-go/deepseek-v4.1-flash"


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pydantic_coder_settings_empty_env_returns_none_model() -> None:
    """Business Rule: Ambiente vazio retorna model_name None para não forçar override agentic-qwen:7b na cadeia de tiers."""
    settings = resolve_pydantic_coder_settings({})

    assert settings.model_name is None


@pytest.mark.spec("REQ-AR-02")
def test_run_pydantic_ai_role_failure_progress_reports_exception_detail_without_double_prefix(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: Progresso de falha em stderr inclui tipo e detalhe da exceção e não duplica prefixo openrouter/."""
    runner = PydanticCoderRunner(
        config=PydanticCoderConfig(model_name=None),
        live_execution=True,
    )
    tier = LLMTierSpec(
        kind=LLMTierKind.OPENROUTER,
        provider_name="openrouter",
        model_name="openrouter/free",
        base_url="https://openrouter.ai/api/v1",
        api_key="test-key",
    )

    with (
        patch(
            "harness_state.runtimes.pydantic_coder.resolve_llm_tier_chain",
            return_value=[tier],
        ),
        patch(
            "harness_state.runtimes.pydantic_coder.build_tier_pydantic_model",
            side_effect=TimeoutError("provider timed out"),
        ),
        pytest.raises(RuntimeError),
    ):
        runner._run_pydantic_ai_role(AgentRole.CODER, "brief", tmp_path)

    stderr_output = capsys.readouterr().err
    assert "TimeoutError" in stderr_output
    assert "provider timed out" in stderr_output
    assert "openrouter/openrouter/free" not in stderr_output
