"""Testes de contrato para schemas MCP, brief de papel, validação e wikilinks (REQ-AR-02)."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from harness_state import mcp_server
from harness_state.mcp_server import HarnessMCPServer, create_mcp_server
from harness_state.models import AffectedCapability, ChangeProposal
from harness_state.runtimes import pydantic_coder
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderRunner,
    WorkspaceToolAdapter,
)
from harness_state.runtimes.roles import AgentRole, RolePermission


class RecordingToolStub:
    """Stub de definição de tool MCP expondo apenas `input_schema`."""

    def __init__(self, input_schema: dict[str, Any]) -> None:
        """Armazena o schema de entrada declarado para a tool."""
        self.input_schema = input_schema


class RecordingMCPServerStub:
    """Stub de servidor MCP que registra chamadas e argumentos recebidos."""

    def __init__(self) -> None:
        """Inicializa catálogo com tools com e sem propriedade `repo_dir`."""
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.tools: dict[str, RecordingToolStub] = {
            "run_sensors": RecordingToolStub(
                input_schema={
                    "type": "object",
                    "required": ["repo_dir"],
                    "properties": {
                        "repo_dir": {"type": "string"},
                        "files": {"type": "array", "items": {"type": "string"}},
                    },
                }
            ),
            "cap_get": RecordingToolStub(
                input_schema={
                    "type": "object",
                    "required": ["capability_id"],
                    "properties": {"capability_id": {"type": "string"}},
                }
            ),
        }

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Registra a invocação e devolve payload de sucesso sintético."""
        payload = dict(arguments or {})
        self.calls.append((name, payload))
        return {"tool": name, "passed": True, "received": payload}


def create_bug_lifecycle_workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Cria spec-hub e workspace mínimos contendo a capability `bug-lifecycle`."""
    hub_dir = tmp_path / "demo-spec-hub"
    ws_dir = tmp_path / "workspace"
    repo_dir = ws_dir / "demo-repo"
    cap_dir = hub_dir / "capabilities" / "bug-lifecycle"
    cap_dir.mkdir(parents=True)
    (repo_dir / "src" / "demo").mkdir(parents=True)
    (repo_dir / "tests").mkdir(parents=True)

    (hub_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "project": "demo",
                "repositories": [
                    {
                        "name": "demo-repo",
                        "repo": "org/demo-repo",
                        "role": "lib",
                        "language": "python",
                        "depends_on": [],
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (cap_dir / "bug-lifecycle.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: bug-lifecycle\n"
        "product: demo\n"
        "status: active\n"
        "phase: 1\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        "  - repo: org/demo-repo\n"
        "    path: src/demo/app.py\n"
        "    symbols:\n"
        "      - triage\n"
        "contracts:\n"
        '  - symbol: "demo-repo:src/demo/app.py::triage"\n'
        '    signature: "(issue_id: str) -> str"\n'
        "requirements:\n"
        '  - "[[REQ-BL-01]]"\n'
        "---\n\n# Bug Lifecycle\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-BL-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-BL-01\n"
        'capability: "[[bug-lifecycle]]"\n'
        "phase: 1\n"
        "status: active\n"
        "---\n\n# REQ-BL-01: Triagem canônica\n\nClassifica o bug informado.\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "demo" / "app.py").write_text(
        'def triage(issue_id: str) -> str:\n    return f"triage:{issue_id}"\n',
        encoding="utf-8",
    )
    (repo_dir / "tests" / "test_app.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-BL-01")\n'
        "def test_triage_rule() -> None:\n"
        '    """Business Rule: triage ok."""\n'
        "    assert len('ok') == 2\n",
        encoding="utf-8",
    )
    return hub_dir, ws_dir, repo_dir


def make_sample_change() -> ChangeProposal:
    """Constrói um `ChangeProposal` mínimo para geração de role brief."""
    return ChangeProposal(
        change_id="CHG-001",
        change_type="bug",
        status="IN_PROGRESS",
        primary_capability="bug-lifecycle",
        affected_capabilities=[
            AffectedCapability(
                capability="bug-lifecycle",
                role="upstream-contract",
                requirements=["REQ-BL-01"],
            )
        ],
    )


@pytest.mark.spec("REQ-AR-02")
def test_format_mcp_tool_catalog_includes_param_markers_types_and_descriptions(
    tmp_path: Path,
) -> None:
    """Business Rule: format_mcp_tool_catalog deve exibir parâmetros obrigatórios (`*`), opcionais (`?`), tipos e descrições das tools MCP."""
    hub_dir, ws_dir, _ = create_bug_lifecycle_workspace(tmp_path)
    server = create_mcp_server(hub_dir, ws_dir)
    tools = server.list_tools()
    tools_by_name = {str(tool["name"]): tool for tool in tools}

    catalog = pydantic_coder.format_mcp_tool_catalog(tools)

    assert "cap_get(capability_id*: string)" in catalog
    assert "verify_code(repo_dir*: string" in catalog
    assert "run_sensors(repo_dir*: string" in catalog
    assert "req_ids?: array" in catalog
    assert "files?: array" in catalog
    for name in ("cap_get", "verify_code", "run_sensors"):
        assert str(tools_by_name[name]["description"]) in catalog


@pytest.mark.spec("REQ-AR-02")
def test_build_role_brief_injects_mcp_schemas_and_active_repo_dir(
    tmp_path: Path,
) -> None:
    """Business Rule: PydanticCoderRunner._build_role_brief deve injetar schemas formatados das tools MCP e `Active repo_dir: <spoke_dir>` quando `mcp_server` está anexado."""
    hub_dir, ws_dir, repo_dir = create_bug_lifecycle_workspace(tmp_path)
    server = create_mcp_server(hub_dir, ws_dir)
    runner = PydanticCoderRunner(mcp_server=server)

    brief = runner._build_role_brief(
        AgentRole.CODER,
        make_sample_change(),
        diff="",
        target_files=[],
        repo_dir=repo_dir,
    )

    assert "capability_id*" in brief
    assert "repo_dir*" in brief
    assert "cap_get(capability_id*: string)" in brief
    assert "run_sensors(repo_dir*: string" in brief
    assert f"Active repo_dir: {repo_dir}" in brief


@pytest.mark.spec("REQ-AR-02")
def test_call_tool_missing_required_arg_raises_value_error_with_schema(
    tmp_path: Path,
) -> None:
    """Business Rule: HarnessMCPServer.call_tool deve lançar ValueError (não KeyError) citando o argumento obrigatório ausente e as propriedades aceitas pelo schema."""
    hub_dir, ws_dir, _ = create_bug_lifecycle_workspace(tmp_path)
    server = HarnessMCPServer(spec_hub_dir=hub_dir, workspace_root=ws_dir)

    with pytest.raises(ValueError) as exc_info:
        server.call_tool("verify_code", {})

    error_message = str(exc_info.value)
    assert "repo_dir" in error_message
    assert "req_ids" in error_message


@pytest.mark.spec("REQ-AR-02")
def test_normalize_capability_id_strips_wikilinks_and_whitespace() -> None:
    """Business Rule: normalize_capability_id deve remover delimitadores de wikilink Obsidian `[[...]]` e espaços excedentes."""
    assert mcp_server.normalize_capability_id("[[bug-lifecycle]]") == "bug-lifecycle"
    assert mcp_server.normalize_capability_id("  bug-lifecycle  ") == "bug-lifecycle"
    assert (
        mcp_server.normalize_capability_id("  [[bug-lifecycle]]  ") == "bug-lifecycle"
    )


@pytest.mark.spec("REQ-AR-02")
def test_call_tool_cap_get_accepts_obsidian_wikilink(tmp_path: Path) -> None:
    """Business Rule: HarnessMCPServer.call_tool('cap_get') deve normalizar wikilink Obsidian `[[...]]` e retornar a capability existente sem KeyError."""
    hub_dir, ws_dir, _ = create_bug_lifecycle_workspace(tmp_path)
    server = HarnessMCPServer(spec_hub_dir=hub_dir, workspace_root=ws_dir)

    detail = server.call_tool("cap_get", {"capability_id": "[[bug-lifecycle]]"})

    assert detail["capability"]["capability_id"] == "bug-lifecycle"
    assert len(detail["requirements"]) == 1
    assert detail["requirements"][0]["req_id"] == "REQ-BL-01"


@pytest.mark.spec("REQ-AR-02")
def test_workspace_tool_adapter_auto_injects_repo_dir_when_omitted(
    tmp_path: Path,
) -> None:
    """Business Rule: WorkspaceToolAdapter.call_harness_mcp deve injetar automaticamente `repo_dir = str(spoke_dir)` quando o schema declara `repo_dir` e o caller omite o argumento."""
    spoke_dir = tmp_path / "demo-repo"
    spoke_dir.mkdir()
    stub_server = RecordingMCPServerStub()
    adapter = WorkspaceToolAdapter(spoke_dir, RolePermission.WRITE_CODE, stub_server)

    raw_output = adapter.call_harness_mcp("run_sensors", "{}")

    assert stub_server.calls == [
        ("run_sensors", {"repo_dir": str(spoke_dir.resolve())})
    ]
    assert '"passed": true' in raw_output


@pytest.mark.spec("REQ-AR-02")
def test_workspace_tool_adapter_preserves_explicit_repo_dir_and_skips_unrelated_tool(
    tmp_path: Path,
) -> None:
    """Business Rule: WorkspaceToolAdapter.call_harness_mcp não deve sobrescrever `repo_dir` explícito nem injetá-lo em tools cujo schema não declara essa propriedade."""
    spoke_dir = tmp_path / "demo-repo"
    explicit_dir = tmp_path / "other-repo"
    spoke_dir.mkdir()
    explicit_dir.mkdir()
    stub_server = RecordingMCPServerStub()
    adapter = WorkspaceToolAdapter(spoke_dir, RolePermission.WRITE_CODE, stub_server)

    adapter.call_harness_mcp(
        "run_sensors",
        f'{{"repo_dir": "{explicit_dir}"}}',
    )
    adapter.call_harness_mcp(
        "cap_get",
        '{"capability_id": "bug-lifecycle"}',
    )

    assert stub_server.calls == [
        ("run_sensors", {"repo_dir": str(explicit_dir)}),
        ("cap_get", {"capability_id": "bug-lifecycle"}),
    ]
