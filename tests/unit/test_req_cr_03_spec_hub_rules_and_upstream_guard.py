"""Testes TDD Fail-First para sincronização de regras do spec-hub e guardião de upstream-fork (REQ-CR-03)."""

import inspect
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from harness_state import change_orchestrator
from harness_state.capabilities import load_manifest
from harness_state.cli import (
    cap_change_cmd,
    change_run_cmd,
    install_cmd,
    main,
    spec_plan_cmd,
)
from harness_state.installer import install_agent_guidelines
from harness_state.mcp_server import create_mcp_server
from harness_state.sensors.cicd_sensor import CICDValidator


def create_demo_spec_hub(
    tmp_path: Path,
    repositories: list[dict[str, Any]],
    agent_rules_text: str | None = None,
) -> Path:
    """Cria um spec-hub temporário com manifest.yaml e guidelines opcionais.

    Args:
        tmp_path: Diretório temporário do pytest.
        repositories: Entradas de repositórios para o manifest.yaml.
        agent_rules_text: Conteúdo opcional para guidelines/agent-rules.md.

    Returns:
        Caminho raiz do demo-spec-hub criado.
    """
    hub_dir = tmp_path / "demo-spec-hub"
    hub_dir.mkdir(parents=True, exist_ok=True)
    manifest_payload = {
        "version": "1.0",
        "project": "demo",
        "repositories": repositories,
    }
    (hub_dir / "manifest.yaml").write_text(
        yaml.safe_dump(manifest_payload, sort_keys=False),
        encoding="utf-8",
    )
    if agent_rules_text is not None:
        guidelines_dir = hub_dir / "guidelines"
        guidelines_dir.mkdir(parents=True, exist_ok=True)
        (guidelines_dir / "agent-rules.md").write_text(
            agent_rules_text,
            encoding="utf-8",
        )
    return hub_dir


def create_minimal_chg_001(
    hub_dir: Path,
    repo_slug: str = "org/vendor-crm-fork",
) -> Path:
    """Cria capability mínima e ChangeProposal CHG-001-demo.md aprovado no spec-hub.

    Args:
        hub_dir: Raiz do spec-hub temporário.
        repo_slug: Identificador org/repo atribuído à onda 1.

    Returns:
        Caminho do arquivo CHG-001-demo.md criado.
    """
    cap_dir = hub_dir / "capabilities" / "demo-cap"
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "demo-cap.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: demo-cap\n"
        "product: demo\n"
        "status: active\n"
        "phase: 1\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        f"  - repo: {repo_slug}\n"
        "    path: app/service.rb\n"
        "    symbols:\n"
        "      - run\n"
        "requirements:\n"
        '  - "[[REQ-CR-03]]"\n'
        "---\n\n# Demo Cap\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-CR-03.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-CR-03\n"
        'capability: "[[demo-cap]]"\n'
        "phase: 1\n"
        "status: active\n"
        "---\n\n# REQ-CR-03\n",
        encoding="utf-8",
    )
    active_dir = hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    change_path = active_dir / "CHG-001-demo.md"
    change_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-001\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: demo-cap\n"
        "affected_capabilities:\n"
        '  - capability: "[[demo-cap]]"\n'
        "    role: upstream-contract\n"
        "    requirements:\n"
        '      - "[[REQ-CR-03]]"\n'
        "execution_waves:\n"
        "  - wave: 1\n"
        "    capability: demo-cap\n"
        f"    repo: {repo_slug}\n"
        "    requirements:\n"
        "      - REQ-CR-03\n"
        "    depends_on: []\n"
        "    status: PENDING\n"
        "prompts: []\n"
        "---\n\n# CHG-001: Demo\n",
        encoding="utf-8",
    )
    return change_path


@pytest.mark.spec("REQ-CR-03")
def test_load_manifest_reads_ownership_and_modification_policy_with_defaults(
    tmp_path: Path,
) -> None:
    """Business Rule: load_manifest aplica defaults proprietary/standard e preserva política upstream-fork."""
    hub_dir = create_demo_spec_hub(
        tmp_path,
        repositories=[
            {
                "name": "core-app",
                "repo": "org/core-app",
                "role": "service",
                "language": "python",
                "depends_on": [],
            },
            {
                "name": "vendor-crm-fork",
                "repo": "org/vendor-crm-fork",
                "role": "crm",
                "language": "ruby",
                "depends_on": [],
                "ownership": "upstream-fork",
                "modification_policy": "avoid-unless-explicit-or-unavoidable",
            },
        ],
    )

    manifest = load_manifest(hub_dir / "manifest.yaml")
    by_name = {repo.name: repo for repo in manifest.repositories}

    assert by_name["core-app"].ownership == "proprietary"
    assert by_name["core-app"].modification_policy == "standard"
    assert by_name["vendor-crm-fork"].ownership == "upstream-fork"
    assert (
        by_name["vendor-crm-fork"].modification_policy
        == "avoid-unless-explicit-or-unavoidable"
    )


@pytest.mark.spec("REQ-CR-03")
def test_install_agent_guidelines_upserts_spec_hub_rules_preserving_global_and_manual_notes(
    tmp_path: Path,
) -> None:
    """Business Rule: install_agent_guidelines sincroniza regras do spec-hub de forma idempotente preservando notas manuais."""
    hub_dir = create_demo_spec_hub(
        tmp_path,
        repositories=[
            {
                "name": "core-app",
                "repo": "org/core-app",
                "role": "service",
                "language": "python",
                "depends_on": [],
            },
            {
                "name": "vendor-crm-fork",
                "repo": "org/vendor-crm-fork",
                "role": "crm",
                "language": "ruby",
                "depends_on": [],
                "ownership": "upstream-fork",
                "modification_policy": "avoid-unless-explicit-or-unavoidable",
            },
        ],
        agent_rules_text="Regra especifica do ecossistema.\n",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "AGENTS.md").write_text(
        "# Notas Locais\nPreservar esta linha.\n",
        encoding="utf-8",
    )

    install_agent_guidelines(workspace, spec_hub_dir=hub_dir)
    first_pass = {
        name: (workspace / name).read_text(encoding="utf-8")
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")
    }

    install_agent_guidelines(workspace, spec_hub_dir=hub_dir)
    second_pass = {
        name: (workspace / name).read_text(encoding="utf-8")
        for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")
    }

    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        content = second_pass[name]
        assert content == first_pass[name]
        assert content.count("<!-- SUPERPOWERS-HARNESS:START -->") == 1
        assert content.count("<!-- SPEC-HUB-RULES:START -->") == 1
        assert "Regra especifica do ecossistema." in content
        assert "org/vendor-crm-fork" in content

    assert "Preservar esta linha." in second_pass["AGENTS.md"]


@pytest.mark.spec("REQ-CR-03")
def test_install_agent_guidelines_omits_empty_spec_hub_rules_block(
    tmp_path: Path,
) -> None:
    """Business Rule: install_agent_guidelines omite bloco SPEC-HUB-RULES quando não há regras nem repos restritos."""
    hub_dir = create_demo_spec_hub(
        tmp_path,
        repositories=[
            {
                "name": "core-app",
                "repo": "org/core-app",
                "role": "service",
                "language": "python",
                "depends_on": [],
                "ownership": "proprietary",
                "modification_policy": "standard",
            }
        ],
        agent_rules_text=None,
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    install_agent_guidelines(workspace, spec_hub_dir=hub_dir)

    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        content = (workspace / name).read_text(encoding="utf-8")
        assert "<!-- SUPERPOWERS-HARNESS:START -->" in content
        assert "<!-- SPEC-HUB-RULES:START -->" not in content


@pytest.mark.spec("REQ-CR-03")
def test_mcp_get_role_brief_includes_restricted_repositories_policy(
    tmp_path: Path,
) -> None:
    """Business Rule: get_role_brief inclui restricted_repositories e upstream_fork_warning para papéis de planejamento e código."""
    hub_dir = create_demo_spec_hub(
        tmp_path,
        repositories=[
            {
                "name": "vendor-crm-fork",
                "repo": "org/vendor-crm-fork",
                "role": "crm",
                "language": "ruby",
                "depends_on": [],
                "ownership": "upstream-fork",
                "modification_policy": "avoid-unless-explicit-or-unavoidable",
            }
        ],
    )
    change_path = create_minimal_chg_001(hub_dir, repo_slug="org/vendor-crm-fork")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    server = create_mcp_server(spec_hub_dir=hub_dir, workspace_root=workspace)

    for role in ("navigator", "spec_architect", "coder"):
        result = server.call_tool(
            "get_role_brief",
            {"role": role, "change_path": str(change_path)},
        )
        restricted = result.get("restricted_repositories", [])
        matching = [
            item
            for item in restricted
            if item.get("repo") == "org/vendor-crm-fork"
        ]
        assert len(matching) == 1
        assert (
            matching[0].get("modification_policy")
            == "avoid-unless-explicit-or-unavoidable"
        )
        assert str(result.get("upstream_fork_warning", "")).strip() != ""


@pytest.mark.spec("REQ-CR-03")
def test_upstream_fork_guard_blocks_without_opt_in_and_allows_with_flag(
    tmp_path: Path,
) -> None:
    """Business Rule: Guardião de upstream-fork bloqueia execução sem opt-in explícito e libera com allow_upstream_fork."""
    hub_dir = create_demo_spec_hub(
        tmp_path,
        repositories=[
            {
                "name": "vendor-crm-fork",
                "repo": "org/vendor-crm-fork",
                "role": "crm",
                "language": "ruby",
                "depends_on": [],
                "ownership": "upstream-fork",
                "modification_policy": "avoid-unless-explicit-or-unavoidable",
            }
        ],
    )
    change_path = create_minimal_chg_001(hub_dir, repo_slug="org/vendor-crm-fork")

    blocked_repos = change_orchestrator.check_upstream_fork_guard(
        ["org/vendor-crm-fork"],
        hub_dir,
        allow_upstream_fork=False,
    )
    assert "org/vendor-crm-fork" in blocked_repos

    allowed_repos = change_orchestrator.check_upstream_fork_guard(
        ["org/vendor-crm-fork"],
        hub_dir,
        allow_upstream_fork=True,
    )
    assert allowed_repos == []

    wave_result = change_orchestrator.run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        allow_upstream_fork=False,
    )
    assert wave_result["blocked"] is True
    assert "--allow-upstream-fork" in str(wave_result["error"])

    runner = CliRunner()
    cli_res = runner.invoke(
        main,
        ["change", "run", "CHG-001", "--spec-hub-dir", str(hub_dir)],
    )
    assert cli_res.exit_code == 2
    assert "--allow-upstream-fork" in cli_res.output


@pytest.mark.spec("REQ-CR-03")
def test_cli_public_callbacks_preserve_default_arguments() -> None:
    """Business Rule: Callbacks públicos da CLI preservam argumentos default para chamada direta em Python."""
    assert install_cmd.callback is not None
    install_params = inspect.signature(install_cmd.callback).parameters
    assert install_params["spec_hub_dir"].default is not inspect.Parameter.empty
    assert install_params["spec_hub_dir"].default is None

    for cmd in (spec_plan_cmd, cap_change_cmd, change_run_cmd):
        assert cmd.callback is not None
        params = inspect.signature(cmd.callback).parameters
        assert params["allow_upstream_fork"].default is not inspect.Parameter.empty
        assert params["allow_upstream_fork"].default is False


@pytest.mark.spec("REQ-CR-03")
def test_reusable_agentic_harness_enforces_upstream_fork_guard() -> None:
    """Business Rule: Workflows reusable-agentic-harness.yml e agentic-harness.yml propagam allow_upstream_fork e aplicam o guardião antes do entrypoint."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-agentic-harness.yml"
    assert wf_path.is_file()

    wf_data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert isinstance(wf_data, dict)

    wf_on = wf_data.get("on") if "on" in wf_data else wf_data.get(True, {})
    assert isinstance(wf_on, dict)
    wf_inputs = wf_on["workflow_call"]["inputs"]
    assert "allow_upstream_fork" in wf_inputs
    wf_allow_input = wf_inputs["allow_upstream_fork"]
    assert wf_allow_input["required"] is False
    assert wf_allow_input["default"] == "false"
    assert wf_allow_input["type"] == "string"

    steps = wf_data["jobs"]["agent"]["steps"]
    assert isinstance(steps, list)

    guard_index = -1
    entrypoint_index = -1
    guard_step: dict[str, Any] | None = None
    entrypoint_step: dict[str, Any] | None = None
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        step_name = step.get("name")
        if step_name == "Validar Política de Preservação Upstream/Fork (REQ-CR-03)":
            guard_index = idx
            guard_step = step
        elif step_name == "Executar Agente via Harness Entrypoint":
            entrypoint_index = idx
            entrypoint_step = step

    assert guard_step is not None
    assert entrypoint_step is not None
    assert 0 <= guard_index < entrypoint_index
    assert not guard_step.get("continue-on-error")

    guard_env = guard_step.get("env", {})
    assert isinstance(guard_env, dict)
    assert "TARGET_REPO" in guard_env
    assert "ALLOW_UPSTREAM_FORK" in guard_env

    guard_run = str(guard_step.get("run", ""))
    assert "set -eo pipefail" in guard_run
    assert "check_upstream_fork_guard" in guard_run
    assert "describe_restricted_repos" in guard_run
    assert "spec-hub" in guard_run
    assert "|| true" not in guard_run

    entrypoint_run = str(entrypoint_step.get("run", ""))
    install_section = entrypoint_run.split("harness mcp config", 1)[0]
    assert "harness install" in install_section
    assert re.search(r'-d\s+["\']?\.\./spec-hub["\']?', install_section) is not None
    assert "--spec-hub-dir ../spec-hub" in install_section

    wf_validator = CICDValidator(repo_root)
    wf_validator.validate_file(wf_path)
    assert wf_validator.violations == []

    caller_path = (
        repo_root
        / "src"
        / "harness_state"
        / "catalog"
        / "pipeline"
        / "flywheel"
        / "agentic-harness.yml"
    )
    assert caller_path.is_file()

    caller_data = yaml.safe_load(caller_path.read_text(encoding="utf-8"))
    assert isinstance(caller_data, dict)

    caller_on = (
        caller_data.get("on") if "on" in caller_data else caller_data.get(True, {})
    )
    assert isinstance(caller_on, dict)
    dispatch_inputs = caller_on["workflow_dispatch"]["inputs"]
    assert "allow_upstream_fork" in dispatch_inputs
    caller_allow_input = dispatch_inputs["allow_upstream_fork"]
    assert caller_allow_input["required"] is False
    assert caller_allow_input["default"] == "false"
    assert caller_allow_input["type"] == "string"

    orchestrate_with = caller_data["jobs"]["orchestrate"]["with"]
    assert "allow_upstream_fork" in orchestrate_with
    expected_expr = (
        "format('{0}', github.event.client_payload.allow_upstream_fork "
        "|| inputs.allow_upstream_fork || 'false')"
    )
    assert expected_expr in str(orchestrate_with["allow_upstream_fork"])

    caller_validator = CICDValidator(repo_root)
    caller_validator.validate_file(caller_path)
    assert caller_validator.violations == []
