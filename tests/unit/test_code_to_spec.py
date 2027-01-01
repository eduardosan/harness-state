"""Testes unitários para emenda governada Code → Spec (REQ-QG-02, REQ-AR-01)."""

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state.capabilities import load_all_capability_nodes
from harness_state.cli import main
from harness_state.mcp_server import create_mcp_server
from harness_state.spec.code_to_spec import (
    build_code_to_spec_amendments,
    extract_ast_symbol_signature,
    sync_code_to_spec,
)
from harness_state.spec.lifecycle import (
    consolidate_change_proposal,
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)


def build_drift_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Cria spoke e spec-hub mínimos com CONTRACT_DRIFT e UNOWNED_CODE."""
    repo_dir = tmp_path / "demo-spoke"
    src_file = repo_dir / "src" / "pkg" / "billing.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text(
        "def compute_total(amount: int, tax: int = 0) -> int:\n"
        "    return amount + tax\n\n"
        "def helper_public(name: str) -> str:\n"
        "    return name\n",
        encoding="utf-8",
    )
    hub_dir = tmp_path / "demo-spec-hub"
    cap_dir = hub_dir / "capabilities" / "billing"
    cap_dir.mkdir(parents=True)
    (cap_dir / "billing.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: billing\n"
        "code_owners:\n"
        "  - repo: demo-spoke\n"
        "    path: src/pkg/billing.py\n"
        "    symbols:\n"
        "      - compute_total\n"
        "contracts:\n"
        "  - symbol: demo-spoke:src/pkg/billing.py::compute_total\n"
        "    signature: '(amount: int) -> int'\n"
        "---\n\n# Billing\n",
        encoding="utf-8",
    )
    return repo_dir, hub_dir


@pytest.mark.spec("REQ-QG-02")
def test_extract_ast_symbol_signature_handles_fn_and_class(tmp_path: Path) -> None:
    """Business Rule: extract_ast_symbol_signature deve extrair assinaturas reais de funções, métodos e __init__."""
    mod = tmp_path / "sample.py"
    mod.write_text(
        "def add(a: int, b: int = 1) -> int:\n"
        "    return a + b\n\n"
        "class Box:\n"
        "    def __init__(self, label: str) -> None:\n"
        "        self.label = label\n"
        "    def read(self, count: int) -> str:\n"
        "        return self.label * count\n",
        encoding="utf-8",
    )

    assert extract_ast_symbol_signature(mod, "add") == "(a: int, b: int = 1) -> int"
    assert extract_ast_symbol_signature(mod, "Box") == "(label: str) -> None"
    assert extract_ast_symbol_signature(mod, "Box.read") == "(count: int) -> str"
    assert extract_ast_symbol_signature(mod, "missing") is None


@pytest.mark.spec("REQ-QG-02")
def test_build_and_sync_code_to_spec_writes_ast_amendments(tmp_path: Path) -> None:
    """Business Rule: sync_code_to_spec deve extrair assinaturas reais da AST e gravar emenda estruturada em Change Proposal."""
    repo_dir, hub_dir = build_drift_fixture(tmp_path)
    caps = [cap for cap, _ in load_all_capability_nodes(hub_dir)]

    amendments = build_code_to_spec_amendments(
        repo_dir, caps, changed_files=["src/pkg/billing.py"]
    )
    kinds = {item["kind"] for item in amendments}
    assert kinds == {"CONTRACT_DRIFT", "UNOWNED_CODE"}
    drift_item = next(item for item in amendments if item["kind"] == "CONTRACT_DRIFT")
    assert drift_item["new_signature"] == "(amount: int, tax: int = 0) -> int"

    result = sync_code_to_spec(
        repo_dir=repo_dir,
        spec_hub_dir=hub_dir,
        changed_files=["src/pkg/billing.py"],
        summary="Atualizar contrato de billing",
    )
    change_path = Path(result["change_path"])
    assert change_path.is_file()
    text = change_path.read_text(encoding="utf-8")
    assert "Emenda AST (Code → Spec)" in text
    assert "(amount: int, tax: int = 0) -> int" in text

    # Anexar em proposal existente preserva conteúdo anterior
    append_res = sync_code_to_spec(
        repo_dir=repo_dir,
        spec_hub_dir=hub_dir,
        change_path=change_path,
        changed_files=["src/pkg/billing.py"],
    )
    assert append_res["change_id"] == result["change_id"]
    assert change_path.read_text(encoding="utf-8").count("Emenda AST (Code → Spec)") == 2


@pytest.mark.spec("REQ-QG-02")
def test_sync_code_to_spec_creates_branch_and_cli_mcp_parity(tmp_path: Path) -> None:
    """Business Rule: `harness sync code-to-spec --create-branch` e MCP `propose_spec_amendment` devem compartilhar o mesmo motor."""
    repo_dir, hub_dir = build_drift_fixture(tmp_path)
    subprocess.run(["git", "init", "-b", "main"], cwd=hub_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=hub_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=hub_dir, check=True)
    subprocess.run(["git", "add", "capabilities"], cwd=hub_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=hub_dir, check=True, capture_output=True)

    runner = CliRunner()
    cli_res = runner.invoke(
        main,
        [
            "sync",
            "code-to-spec",
            "--repo-dir",
            str(repo_dir),
            "--spec-hub-dir",
            str(hub_dir),
            "--create-branch",
            "--json-output",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_payload = json.loads(cli_res.output)
    assert cli_payload["branch"].startswith("change/chg-")
    assert len(cli_payload["amendments"]) == 2

    server = create_mcp_server(hub_dir, tmp_path)
    mcp_payload = server.call_tool(
        "propose_spec_amendment",
        {
            "capability_id": "billing",
            "summary": "Emenda MCP billing",
            "repo_dir": str(repo_dir),
            "req_ids": ["REQ-BL-01"],
        },
    )
    assert mcp_payload["delta_action"] == "AMEND_SPEC"
    assert len(mcp_payload["amendments"]) == 2
    assert Path(mcp_payload["change_path"]).is_file()


@pytest.mark.spec("REQ-QG-02")
@pytest.mark.parametrize("keep_reexport", [True, False])
def test_code_to_spec_detects_moved_contract_symbol_and_consolidation_rewrites_cap_and_req(
    tmp_path: Path,
    keep_reexport: bool,
) -> None:
    """Business Rule: sync_code_to_spec deve emitir CONTRACT_MOVED para símbolos movidos e a consolidação deve atualizar capability e REQ-*.md sem duplicar."""
    repo_dir = tmp_path / "demo-spoke"
    pkg_dir = repo_dir / "src" / "pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "billing_calc.py").write_text(
        "def compute_total(amount: int, tax: int = 0) -> int:\n"
        "    return amount + tax\n",
        encoding="utf-8",
    )
    if keep_reexport:
        (pkg_dir / "billing.py").write_text(
            "from pkg.billing_calc import compute_total\n\n"
            '__all__ = ["compute_total"]\n',
            encoding="utf-8",
        )
    else:
        (pkg_dir / "billing.py").write_text('"""Módulo legado."""\n', encoding="utf-8")

    hub_dir = tmp_path / "demo-spec-hub"
    cap_dir = hub_dir / "capabilities" / "billing"
    cap_dir.mkdir(parents=True)
    (cap_dir / "billing.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: billing\n"
        "status: active\n"
        "code_owners:\n"
        "  - repo: demo-spoke\n"
        "    path: src/pkg/billing.py\n"
        "    symbols:\n"
        "      - compute_total\n"
        "  - repo: demo-spoke\n"
        "    path: src/pkg/billing_calc.py\n"
        "    symbols:\n"
        "      - compute_total\n"
        "contracts:\n"
        "  - symbol: demo-spoke:src/pkg/billing.py::compute_total\n"
        "    signature: '(amount: int) -> int'\n"
        "requirements:\n"
        "  - '[[REQ-B-01]]'\n"
        "---\n\n# Billing\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-B-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-B-01\n"
        "capability: '[[billing]]'\n"
        "status: active\n"
        "contracts:\n"
        "  - demo-spoke:src/pkg/billing.py::compute_total\n"
        "---\n\n# REQ-B-01\n",
        encoding="utf-8",
    )

    caps = [cap for cap, _ in load_all_capability_nodes(hub_dir)]
    amendments = build_code_to_spec_amendments(
        repo_dir, caps, changed_files=["src/pkg/billing.py"]
    )
    moved_items = [item for item in amendments if item["kind"] == "CONTRACT_MOVED"]
    assert len(moved_items) == 1
    moved = moved_items[0]
    assert moved["old_symbol"] == "demo-spoke:src/pkg/billing.py::compute_total"
    assert moved["symbol"] == "demo-spoke:src/pkg/billing_calc.py::compute_total"
    assert moved["new_signature"] == "(amount: int, tax: int = 0) -> int"

    result = sync_code_to_spec(
        repo_dir=repo_dir,
        spec_hub_dir=hub_dir,
        changed_files=["src/pkg/billing.py"],
        summary="Renomear contrato movido para billing_calc",
    )
    change_path = Path(result["change_path"])
    fm, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    for wave in fm.get("execution_waves", []):
        wave["status"] = "FROZEN"
    change_path.write_text(render_markdown_with_frontmatter(fm, body), encoding="utf-8")

    consolidate_change_proposal(change_path, hub_dir)

    cap_fm, _ = extract_yaml_frontmatter(
        (cap_dir / "billing.md").read_text(encoding="utf-8")
    )
    cap_symbols = [entry["symbol"] for entry in cap_fm["contracts"]]
    assert cap_symbols == ["demo-spoke:src/pkg/billing_calc.py::compute_total"]
    assert cap_fm["contracts"][0]["signature"] == "(amount: int, tax: int = 0) -> int"

    req_fm, _ = extract_yaml_frontmatter(
        (cap_dir / "REQ-B-01.md").read_text(encoding="utf-8")
    )
    assert req_fm["contracts"] == ["demo-spoke:src/pkg/billing_calc.py::compute_total"]

