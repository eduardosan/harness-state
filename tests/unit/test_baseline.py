"""Testes TDD Fail-First para baseline inicial de modularização e harness da linguagem (REQ-QG-06)."""

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.baseline import (
    apply_repo_baseline,
    create_baseline_change_proposal,
    scan_repo_baseline,
    scan_workspace_baselines,
)
from harness_state.capabilities import build_catalog
from harness_state.cli import main
from harness_state.mcp_server import create_mcp_server
from harness_state.workspace_sync import sync_workspace_context


def create_clean_python_repo(repo_dir: Path) -> Path:
    """Cria repositório Python mínimo e limpo para testes de baseline."""
    src_dir = repo_dir / "src" / "demo"
    src_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (src_dir / "__init__.py").write_text('"""Demo package."""\n', encoding="utf-8")
    (src_dir / "greet.py").write_text(
        '"""Modulo simples de saudacao."""\n\n\n'
        "def greet(name: str) -> str:\n"
        '    """Retorna saudacao formatada."""\n'
        '    return f"hello {name}"\n',
        encoding="utf-8",
    )
    return repo_dir


def create_dirty_python_file(path: Path, name: str) -> None:
    """Escreve um arquivo Python com função aninhada (violação PYF001)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'"""Modulo com violacao AST {name}."""\n\n\n'
        f"def outer_{name}(value: int) -> int:\n"
        f'    """Funcao externa com helper aninhado."""\n'
        f"    def inner(item: int) -> int:\n"
        f'        """Helper aninhado proibido."""\n'
        f"        return item + 1\n"
        f"    return inner(value)\n",
        encoding="utf-8",
    )


def create_baseline_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """Cria workspace com hub, repo proprietário Python, upstream-fork e hub YAML."""
    ws = tmp_path / "workspace"
    hub = ws / "demo-spec-hub"
    hub.mkdir(parents=True, exist_ok=True)
    (hub / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "project": "demo",
                "repositories": [
                    {
                        "name": "demo-spec-hub",
                        "repo": "org/demo-spec-hub",
                        "role": "hub",
                        "language": "yaml",
                        "depends_on": [],
                    },
                    {
                        "name": "py-svc",
                        "repo": "org/py-svc",
                        "role": "service",
                        "language": "python",
                        "depends_on": [],
                    },
                    {
                        "name": "vendor-fork",
                        "repo": "org/vendor-fork",
                        "role": "vendor",
                        "language": "python",
                        "depends_on": [],
                        "ownership": "upstream-fork",
                        "modification_policy": "avoid-unless-explicit-or-unavoidable",
                    },
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    create_clean_python_repo(ws / "py-svc")
    create_clean_python_repo(ws / "vendor-fork")
    return ws, hub


@pytest.mark.spec("REQ-QG-06")
def test_scan_repo_baseline_detects_pending_modularity_ast_and_missing_marker(
    tmp_path: Path,
) -> None:
    """Business Rule: scan_repo_baseline identifica ausência de marcador e violações AST."""
    repo = create_clean_python_repo(tmp_path / "py-dirty")
    create_dirty_python_file(repo / "src" / "demo" / "bad.py", "bad")

    report = scan_repo_baseline(repo, language="python")

    assert report.status == "pending"
    assert report.marker_present is False
    assert report.harness_installed is False
    assert report.ast_violation_count >= 1
    assert any(p.endswith("bad.py") for p in report.pending_files)


@pytest.mark.spec("REQ-QG-06")
def test_scan_workspace_baselines_skips_restricted_upstream_fork_and_non_code_repos(
    tmp_path: Path,
) -> None:
    """Business Rule: upstream-fork e hubs YAML são pulados por padrão no scan de baseline."""
    ws, hub = create_baseline_workspace(tmp_path)

    reports = scan_workspace_baselines(ws, spec_hub_dir=hub)
    by_name = {item.repo_name: item for item in reports}

    assert by_name["py-svc"].status == "pending"
    assert by_name["vendor-fork"].status == "skipped_restricted"
    assert by_name["demo-spec-hub"].status == "not_applicable"

    included = scan_workspace_baselines(ws, spec_hub_dir=hub, include_restricted=True)
    by_name_inc = {item.repo_name: item for item in included}
    assert by_name_inc["vendor-fork"].status == "pending"


@pytest.mark.spec("REQ-QG-06")
def test_create_baseline_change_proposal_batches_pending_modules_into_waves(
    tmp_path: Path,
) -> None:
    """Business Rule: baseline plan agrupa arquivos pendentes em ondas pequenas com `prompts: []`."""
    ws, hub = create_baseline_workspace(tmp_path)
    py_repo = ws / "py-svc"
    for idx in range(4):
        create_dirty_python_file(
            py_repo / "src" / "demo" / f"mod_{idx}.py", f"m{idx}"
        )

    plan = create_baseline_change_proposal(
        spec_hub_dir=hub,
        workspace_root=ws,
        batch_size=2,
    )

    assert plan.change_path is not None
    assert plan.change_path.is_file()
    assert plan.change_path.parent.name == "active"
    assert len(plan.batches) == 2
    assert all(len(batch.files) <= 2 for batch in plan.batches)
    assert plan.batches[0].wave == 1
    assert plan.batches[0].depends_on == []
    assert plan.batches[1].wave == 2
    assert plan.batches[1].depends_on == [1]

    text = plan.change_path.read_text(encoding="utf-8")
    assert "prompts: []" in text
    assert "primary_capability: quality-gates" in text
    assert "§3.5" in text


@pytest.mark.spec("REQ-QG-06")
def test_apply_repo_baseline_certifies_clean_repo_and_blocks_marker_on_violations(
    tmp_path: Path,
) -> None:
    """Business Rule: apply_repo_baseline só grava marcador quando sensores passam ou residual é aceito."""
    dirty_repo = create_clean_python_repo(tmp_path / "dirty")
    create_dirty_python_file(dirty_repo / "src" / "demo" / "bad.py", "bad")

    dirty_result = apply_repo_baseline(dirty_repo, mark_only=False)
    assert dirty_result["certified"] is False
    assert not (dirty_repo / ".harness" / "baseline.json").exists()

    clean_repo = create_clean_python_repo(tmp_path / "clean")
    tests_dir = clean_repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_body = "\n\n".join(
        f"def test_case_{idx}() -> None:\n"
        f'    """Business Rule: caso {idx} independente."""\n'
        f"    assert {idx} == {idx}"
        for idx in range(10)
    )
    (tests_dir / "test_many_cases.py").write_text(
        f'"""Suite independente."""\n\n\n{test_body}\n',
        encoding="utf-8",
    )
    clean_result = apply_repo_baseline(clean_repo)
    assert clean_result["certified"] is True
    assert clean_result["report"]["modularity_review_files"] == []
    marker_path = clean_repo / ".harness" / "baseline.json"
    assert marker_path.is_file()
    marker_data = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker_data["language_harness"]["applied"] is True
    assert marker_data["modularity"]["applied"] is True

    rescanned = scan_repo_baseline(clean_repo, language="python")
    assert rescanned.status == "complete"
    assert rescanned.marker_present is True


@pytest.mark.spec("REQ-QG-06")
def test_baseline_cli_mcp_and_non_blocking_workspace_sync_warning(
    tmp_path: Path,
) -> None:
    """Business Rule: CLI, MCP, workspace_sync e build_catalog expõem baseline pendente sem bloquear."""
    ws, hub = create_baseline_workspace(tmp_path)
    py_repo = ws / "py-svc"

    runner = CliRunner()
    status_res = runner.invoke(
        main,
        [
            "baseline",
            "status",
            "--spec-hub-dir",
            str(hub),
            "--workspace-root",
            str(ws),
            "--json-output",
        ],
    )
    assert status_res.exit_code == 0, status_res.output
    status_payload = json.loads(status_res.output)
    assert any(
        item["repo_name"] == "py-svc" and item["status"] == "pending"
        for item in status_payload["repositories"]
    )

    plan_res = runner.invoke(
        main,
        [
            "baseline",
            "plan",
            "--spec-hub-dir",
            str(hub),
            "--workspace-root",
            str(ws),
            "--json-output",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output

    server = create_mcp_server(hub, ws)
    tool_names = {tool["name"] for tool in server.list_tools()}
    assert "baseline_status" in tool_names
    assert "baseline_plan" in tool_names
    mcp_status = server.call_tool("baseline_status", {})
    assert any(
        item["repo_name"] == "py-svc" and item["status"] == "pending"
        for item in mcp_status["repositories"]
    )

    sync_before = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert sync_before.pending_baseline_repos == ["py-svc"]

    catalog_before = build_catalog(hub, write_file=False)
    assert catalog_before["repo_baselines"]["py-svc"] == "pending"
    assert catalog_before["repo_baselines"]["vendor-fork"] == "skipped_restricted"
    assert catalog_before["repo_baselines"]["demo-spec-hub"] == "not_applicable"

    apply_res = runner.invoke(
        main,
        ["baseline", "apply", "--path", str(py_repo), "--json-output"],
    )
    assert apply_res.exit_code == 0, apply_res.output
    assert json.loads(apply_res.output)["certified"] is True

    sync_after = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert sync_after.pending_baseline_repos == []

    catalog_after = build_catalog(hub, write_file=False)
    assert catalog_after["repo_baselines"]["py-svc"] == "complete"
