"""Testes unitários para failover LLM seletivo, timeout HTTP e resolução de paths MCP."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from openai import OpenAIError
from pydantic_ai.exceptions import (
    ModelAPIError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)

from harness_state.mcp_server import HarnessMCPServer
from harness_state.runtimes import llm_tiers, pydantic_coder
from harness_state.runtimes.llm_tiers import LLMTierKind, LLMTierSpec
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderConfig,
    PydanticCoderRunner,
    WorkspaceToolAdapter,
)
from harness_state.runtimes.roles import AgentRole


class MissingChangeStubMCPServer:
    """Servidor MCP mínimo que levanta FileNotFoundError ao despachar tools."""

    def __init__(self, error_message: str) -> None:
        """Inicializa o stub com a mensagem de arquivo não encontrado."""
        self.error_message = error_message
        self.tools: dict[str, object] = {"get_role_brief": object()}

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Simula falha de Change Proposal ausente levantando FileNotFoundError."""
        _ = (name, arguments)
        raise FileNotFoundError(self.error_message)


def build_sample_spec_hub(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Cria um spec-hub mínimo com CHG-018-sample.md e um diretório externo."""
    spec_hub_dir = tmp_path / "sample-spec-hub"
    workspace_root = tmp_path / "workspace"
    other_dir = tmp_path / "other-cwd"
    changes_active = spec_hub_dir / "changes" / "active"
    cap_dir = spec_hub_dir / "capabilities" / "demo-cap"
    changes_active.mkdir(parents=True)
    cap_dir.mkdir(parents=True)
    workspace_root.mkdir(parents=True)
    other_dir.mkdir(parents=True)

    (spec_hub_dir / "manifest.yaml").write_text(
        "version: '1.0'\nproject: demo\nrepositories: []\n",
        encoding="utf-8",
    )
    (changes_active / "CHG-018-sample.md").write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-018\n"
        "change_type: feature\n"
        "status: DRAFT\n"
        "primary_capability: demo-cap\n"
        "affected_capabilities: []\n"
        "prompts: []\n"
        "---\n\n# CHG-018: Sample Change\n",
        encoding="utf-8",
    )
    return spec_hub_dir, workspace_root, other_dir


def build_chained_runtime_timeout_error() -> RuntimeError:
    """Constrói um RuntimeError encadeando TimeoutError via __cause__."""
    error = RuntimeError("wrap")
    error.__cause__ = TimeoutError("inner")
    return error


def build_sample_tier_pair() -> tuple[LLMTierSpec, LLMTierSpec]:
    """Cria dois tiers LLM distintos para validar failover seletivo."""
    tier_one = LLMTierSpec(
        kind=LLMTierKind.OPENCODE,
        provider_name="opencode-go",
        model_name="deepseek-v4.1-flash",
        base_url="https://opencode.ai/inference/go/openai/v1",
        api_key="test-key-1",
    )
    tier_two = LLMTierSpec(
        kind=LLMTierKind.OPENROUTER,
        provider_name="openrouter",
        model_name="openrouter/free",
        base_url="https://openrouter.ai/api/v1",
        api_key="test-key-2",
    )
    return tier_one, tier_two


@pytest.mark.spec("REQ-AR-02")
def test_get_role_brief_resolves_relative_change_path_against_spec_hub_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: get_role_brief resolve change_path relativo contra spec_hub_dir mesmo com cwd distinto."""
    spec_hub_dir, workspace_root, other_dir = build_sample_spec_hub(tmp_path)
    monkeypatch.chdir(other_dir)
    server = HarnessMCPServer(
        spec_hub_dir=spec_hub_dir,
        workspace_root=workspace_root,
    )

    result = server.call_tool(
        "get_role_brief",
        {
            "role": "test_engineer",
            "change_path": "changes/active/CHG-018-sample.md",
        },
    )

    assert result["role"] == "test_engineer"
    assert "CHG-018" in result["brief"]


@pytest.mark.spec("REQ-AR-02")
def test_get_role_brief_resolves_short_change_id_via_obsidian_link_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: get_role_brief resolve IDs curtos como CHG-018 via resolve_obsidian_link_target no spec_hub_dir."""
    spec_hub_dir, workspace_root, other_dir = build_sample_spec_hub(tmp_path)
    monkeypatch.chdir(other_dir)
    server = HarnessMCPServer(
        spec_hub_dir=spec_hub_dir,
        workspace_root=workspace_root,
    )

    result = server.call_tool(
        "get_role_brief",
        {
            "role": "test_engineer",
            "change_path": "CHG-018",
        },
    )

    assert result["role"] == "test_engineer"
    assert "CHG-018" in result["brief"]


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    "exc",
    [
        ModelAPIError(model_name="m", message="err"),
        UnexpectedModelBehavior("bad"),
        UsageLimitExceeded("cap"),
        OpenAIError("api"),
        TimeoutError("slow"),
        ConnectionError("down"),
        build_chained_runtime_timeout_error(),
    ],
)
def test_is_failover_eligible_llm_error_returns_true_for_provider_errors(
    exc: Exception,
) -> None:
    """Business Rule: Erros de provedor LLM, rede, timeout ou causa encadeada elegem failover entre tiers."""
    assert llm_tiers.is_failover_eligible_llm_error(exc) is True


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError("missing"),
        ValueError("bad arg"),
        KeyError("k"),
        PermissionError("denied"),
        TypeError("t"),
    ],
)
def test_is_failover_eligible_llm_error_returns_false_for_local_bugs(
    exc: Exception,
) -> None:
    """Business Rule: Exceções locais ou de programação não devem mascarar bugs acionando failover LLM."""
    assert llm_tiers.is_failover_eligible_llm_error(exc) is False


@pytest.mark.spec("REQ-AR-02")
def test_run_pydantic_ai_role_reraises_non_eligible_error_without_failover(
    tmp_path: Path,
) -> None:
    """Business Rule: Quando o tier 1 falha com FileNotFoundError, o runner não tenta tier 2 e propaga imediatamente."""
    runner = PydanticCoderRunner(
        config=PydanticCoderConfig(model_name=None),
        live_execution=True,
    )
    tier_one, tier_two = build_sample_tier_pair()

    with (
        patch(
            "harness_state.runtimes.pydantic_coder.resolve_llm_tier_chain",
            return_value=[tier_one, tier_two],
        ),
        patch(
            "harness_state.runtimes.pydantic_coder.build_tier_pydantic_model",
            side_effect=[FileNotFoundError("missing spec"), object()],
        ) as mock_build,
        pytest.raises(FileNotFoundError, match="missing spec"),
    ):
        runner._run_pydantic_ai_role(AgentRole.CODER, "brief", tmp_path)

    assert mock_build.call_count == 1


@pytest.mark.spec("REQ-AR-02")
def test_run_pydantic_ai_role_fails_over_on_timeout_error(
    tmp_path: Path,
) -> None:
    """Business Rule: Quando o tier 1 falha com TimeoutError, o runner faz failover para o tier 2 e retorna sua saída."""
    runner = PydanticCoderRunner(
        config=PydanticCoderConfig(model_name=None),
        live_execution=True,
    )
    tier_one, tier_two = build_sample_tier_pair()

    with (
        patch(
            "harness_state.runtimes.pydantic_coder.resolve_llm_tier_chain",
            return_value=[tier_one, tier_two],
        ),
        patch(
            "harness_state.runtimes.pydantic_coder.build_tier_pydantic_model",
            side_effect=[TimeoutError("provider timed out"), object()],
        ) as mock_build,
        patch.object(
            runner,
            "_execute_role_agent",
            return_value="tier-2-output",
        ),
    ):
        result = runner._run_pydantic_ai_role(AgentRole.CODER, "brief", tmp_path)

    assert mock_build.call_count == 2
    assert result == "tier-2-output"


@pytest.mark.spec("REQ-AR-02")
def test_default_llm_http_timeout_is_300_seconds() -> None:
    """Business Rule: O timeout HTTP padrão para chamadas LLM deve ser 300.0 segundos."""
    assert llm_tiers.DEFAULT_LLM_HTTP_TIMEOUT_SECONDS == 300.0
    assert llm_tiers.resolve_llm_http_timeout_seconds({}) == 300.0


@pytest.mark.spec("REQ-AR-02")
def test_call_harness_mcp_returns_error_string_on_file_not_found(
    tmp_path: Path,
) -> None:
    """Business Rule: call_harness_mcp converte FileNotFoundError em string ERRO sem propagar exceção ao agente."""
    mcp_server = MissingChangeStubMCPServer("Change Proposal não encontrado")
    adapter = WorkspaceToolAdapter(
        spoke_dir=tmp_path,
        permission=pydantic_coder.RolePermission.READ_ONLY,
        mcp_server=mcp_server,
    )

    result = adapter.call_harness_mcp("get_role_brief", "{}")

    assert result.startswith("ERRO:")
    assert "Change Proposal não encontrado" in result
