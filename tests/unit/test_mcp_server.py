"""Testes unitários para o servidor MCP harness-mcp e paridade com a CLI (REQ-AR-01)."""

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.mcp_server import (
    HarnessMCPServer,
    build_mcp_client_config,
    create_mcp_server,
    write_mcp_client_config,
)
from harness_state.runtimes.pydantic_validator import ValidationVerdict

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
    "workspace_sync",
    "baseline_status",
    "baseline_plan",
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


class StubMCPValidatorRunner:
    """Validador determinístico para testar `validate_diff` via MCP sem rede."""

    def __init__(self) -> None:
        self.called_reqs: list[str] = []

    def evaluate_requirement(
        self,
        req: object,
        diff_text: str,
        req_markdown: str = "",
    ) -> object:

        req_id = getattr(req, "req_id", "UNKNOWN")
        self.called_reqs.append(str(req_id))
        return ValidationVerdict(
            approved=bool(diff_text),
            score=100 if diff_text else 0,
            summary=f"ok:{req_id}",
        )


@pytest.mark.spec("REQ-AR-04")
def test_mcp_exposes_run_sensors_validate_diff_and_client_config(
    tmp_path: Path,
) -> None:
    """Business Rule: harness-mcp expõe run_sensors, validate_diff e config segura."""


    hub_dir, ws_dir = setup_mcp_workspace(tmp_path)
    repo_dir = ws_dir / "demo-repo"
    stub_validator = StubMCPValidatorRunner()
    server = HarnessMCPServer(
        spec_hub_dir=hub_dir,
        workspace_root=ws_dir,
        validator_runner=stub_validator,
    )

    tool_names = {tool["name"] for tool in server.list_tools()}
    assert "run_sensors" in tool_names
    assert "validate_diff" in tool_names

    clean_sensors = server.call_tool("run_sensors", {"repo_dir": str(repo_dir)})
    assert clean_sensors["passed"] is True
    assert clean_sensors["ast_violations"] == []

    bad_file = repo_dir / "src" / "demo" / "bad.py"
    bad_file.write_text(
        "def outer() -> int:\n    def inner() -> int:\n        return 1\n    return inner()\n",
        encoding="utf-8",
    )
    failing_sensors = server.call_tool(
        "run_sensors",
        {"repo_dir": str(repo_dir), "files": [str(bad_file)]},
    )
    assert failing_sensors["passed"] is False
    assert any(v["code"] == "PYF001" for v in failing_sensors["ast_violations"])

    diff_eval = server.call_tool(
        "validate_diff",
        {
            "repo_dir": str(repo_dir),
            "req_ids": ["REQ-DM-01"],
            "diff": "+def greet(name: str) -> str:\n+    return name\n",
        },
    )
    assert diff_eval["approved"] is True
    assert diff_eval["score"] == 100
    assert stub_validator.called_reqs == ["REQ-DM-01"]

    opencode_cfg = build_mcp_client_config(
        hub_dir, ws_dir, client_format="opencode"
    )
    assert opencode_cfg["mcp"]["harness-mcp"]["command"][:3] == [
        "harness",
        "mcp",
        "serve",
    ]
    mcp_json_cfg = build_mcp_client_config(
        hub_dir, ws_dir, client_format="mcp-json"
    )
    assert mcp_json_cfg["mcpServers"]["harness-mcp"]["command"] == "harness"

    (repo_dir / ".git" / "info").mkdir(parents=True)
    written = write_mcp_client_config(
        target_dir=repo_dir,
        spec_hub_dir=hub_dir,
        workspace_root=ws_dir,
        client_format="opencode",
        exclude_from_git=True,
    )
    assert written == repo_dir / "opencode.json"
    assert json.loads(written.read_text(encoding="utf-8"))["mcp"]["harness-mcp"]
    exclude_text = (repo_dir / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "opencode.json" in exclude_text.splitlines()

    # Idempotente: gravar novamente não duplica entrada no exclude
    write_mcp_client_config(
        target_dir=repo_dir,
        spec_hub_dir=hub_dir,
        workspace_root=ws_dir,
        client_format="opencode",
        exclude_from_git=True,
    )
    exclude_lines = (repo_dir / ".git" / "info" / "exclude").read_text(
        encoding="utf-8"
    ).splitlines()
    assert exclude_lines.count("opencode.json") == 1

    runner = CliRunner()
    cli_cfg = runner.invoke(
        main,
        [
            "mcp",
            "config",
            "--format",
            "mcp-json",
            "--target-dir",
            str(repo_dir),
            "--spec-hub-dir",
            str(hub_dir),
            "--workspace-root",
            str(ws_dir),
        ],
    )
    assert cli_cfg.exit_code == 0, cli_cfg.output
    assert (repo_dir / ".mcp.json").is_file()


class SynthesizeLearningsStub:
    """Stub invocável para validar delegação simétrica de `learn_synthesize` no MCP."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs: object) -> dict[str, object]:
        """Registra os argumentos e retorna payload canônico do Learner v2."""
        self.calls.append(kwargs)
        return {
            "new": ["LRN-001"],
            "reinforced": [],
            "tier": "opencode/deepseek-v4.1-flash",
        }


@pytest.mark.spec("REQ-AR-01")
@pytest.mark.spec("REQ-BL-02")
def test_mcp_learn_synthesize_registered_and_symmetric_with_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: harness-mcp deve registrar `learn_synthesize` e delegar para `synthesize_learnings` em simetria com a CLI."""
    hub_dir, ws_dir = setup_mcp_workspace(tmp_path)
    server = create_mcp_server(hub_dir, ws_dir)
    stub = SynthesizeLearningsStub()
    monkeypatch.setattr("harness_state.mcp_server.synthesize_learnings", stub)

    tool_names = {tool["name"] for tool in server.list_tools()}
    assert "learn_synthesize" in tool_names

    result = server.call_tool(
        "learn_synthesize",
        {"days": 7, "from_es": False, "apply_hotspots": True, "write_learnings": True},
    )

    assert result["new"] == ["LRN-001"]
    assert result["tier"] == "opencode/deepseek-v4.1-flash"
    assert len(stub.calls) == 1
    assert stub.calls[0]["days"] == 7
    assert stub.calls[0]["write_learnings"] is True
