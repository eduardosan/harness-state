"""Testes unitários para o servidor MCP harness-mcp e paridade com a CLI (REQ-AR-01)."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.mcp_server import create_mcp_server

EXPECTED_MCP_TOOLS = {
    "cap_tree",
    "cap_get",
    "propose_change",
    "get_role_brief",
    "get_language_rules",
    "verify_code",
    "check_drift",
    "propose_spec_amendment",
    "advance_gate",
}


def setup_mcp_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """Cria spec-hub e workspace mínimos para testar todas as tools MCP."""
    hub_dir = tmp_path / "demo-spec-hub"
    ws_dir = tmp_path / "workspace"
    repo_dir = ws_dir / "demo-repo"
    cap_dir = hub_dir / "capabilities" / "demo-cap"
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
    (cap_dir / "demo-cap.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: demo-cap\n"
        "product: demo\n"
        "status: active\n"
        "phase: 1\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        "  - repo: org/demo-repo\n"
        "    path: src/demo/app.py\n"
        "    symbols:\n"
        "      - greet\n"
        "contracts:\n"
        '  - symbol: "demo-repo:src/demo/app.py::greet"\n'
        '    signature: "(name: str) -> str"\n'
        "requirements:\n"
        '  - "[[REQ-DM-01]]"\n'
        "---\n\n# Demo Cap\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-DM-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-DM-01\n"
        'capability: "[[demo-cap]]"\n'
        "phase: 1\n"
        "status: active\n"
        "---\n\n# REQ-DM-01: Saudação canônica\n\nRetorna saudação formatada.\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "demo" / "app.py").write_text(
        'def greet(name: str) -> str:\n    return f"hi {name}"\n',
        encoding="utf-8",
    )
    (repo_dir / "tests" / "test_app.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-DM-01")\n'
        "def test_greet_rule() -> None:\n"
        '    """Business Rule: greet ok."""\n'
        "    assert len('hi') == 2\n",
        encoding="utf-8",
    )
    return hub_dir, ws_dir


@pytest.mark.spec("REQ-AR-01")
def test_mcp_tools_parity_with_cli_services(tmp_path: Path) -> None:
    """Business Rule: create_mcp_server deve expor e executar as 9 tools com paridade ao motor Python da CLI."""
    hub_dir, ws_dir = setup_mcp_workspace(tmp_path)
    repo_dir = ws_dir / "demo-repo"
    server = create_mcp_server(hub_dir, ws_dir)

    tool_names = {tool["name"] for tool in server.list_tools()}
    assert EXPECTED_MCP_TOOLS.issubset(tool_names)

    tree = server.call_tool("cap_tree", {})
    assert len(tree["capabilities"]) == 1
    assert tree["capabilities"][0]["capability_id"] == "demo-cap"

    detail = server.call_tool("cap_get", {"capability_id": "demo-cap"})
    assert detail["capability"]["capability_id"] == "demo-cap"
    assert detail["requirements"][0]["req_id"] == "REQ-DM-01"

    proposed = server.call_tool(
        "propose_change",
        {"capability_id": "demo-cap", "intent": "Saudação canônica formatada"},
    )
    assert proposed["delta_action"] == "MODIFY_REQ"
    change_path = Path(proposed["change_path"])
    assert change_path.is_file()

    brief = server.call_tool(
        "get_role_brief",
        {
            "role": "coder",
            "change_path": str(change_path),
            "target_files": [str(repo_dir / "src" / "demo" / "app.py")],
            "diff": "+async def greet_async() -> str:\n+    return 'ok'\n",
        },
    )
    assert "SPEC-PY-12" in brief["brief"]
    assert brief["permission"] == "write_code"

    rules = server.call_tool(
        "get_language_rules",
        {"language": "python", "diff": "+async def run() -> None:\n+    pass\n"},
    )
    assert "SPEC-PY-12" in rules["routed_specs"]

    verified = server.call_tool(
        "verify_code",
        {"repo_dir": str(repo_dir), "req_ids": ["REQ-DM-01"]},
    )
    assert verified["traceability"]["passed"] is True
    assert verified["contracts"]["valid"] is True

    drift = server.call_tool("check_drift", {"repo_dir": str(repo_dir)})
    assert drift["has_drift"] is False

    amendment = server.call_tool(
        "propose_spec_amendment",
        {
            "capability_id": "demo-cap",
            "summary": "Adicionar parâmetro locale opcional",
            "req_ids": ["REQ-DM-01"],
        },
    )
    assert Path(amendment["change_path"]).is_file()

    gate_result = server.call_tool(
        "advance_gate",
        {"change_path": str(change_path), "wave_number": 1},
    )
    assert gate_result["wave_status"] == "FROZEN"
    assert gate_result["consolidated"] is True


@pytest.mark.spec("REQ-AR-01")
def test_mcp_jsonrpc_protocol_and_cli_list_tools(tmp_path: Path) -> None:
    """Business Rule: HarnessMCPServer deve responder JSON-RPC 2.0 e `harness mcp list-tools` deve listar as tools."""
    hub_dir, ws_dir = setup_mcp_workspace(tmp_path)
    server = create_mcp_server(hub_dir, ws_dir)

    init_resp = server.handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert init_resp["result"]["serverInfo"]["name"] == "harness-mcp"

    list_resp = server.handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )
    listed_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert EXPECTED_MCP_TOOLS.issubset(listed_names)

    call_resp = server.handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "cap_tree", "arguments": {}},
        }
    )
    assert call_resp["result"]["isError"] is False

    runner = CliRunner()
    cli_res = runner.invoke(
        main,
        [
            "mcp",
            "list-tools",
            "--spec-hub-dir",
            str(hub_dir),
            "--workspace-root",
            str(ws_dir),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    for tool_name in EXPECTED_MCP_TOOLS:
        assert tool_name in cli_res.output
