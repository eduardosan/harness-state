"""Testes unitários para o ciclo de vida e atualização CI/CD de Spec Hubs (SPEC-015)."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.hub import (
    HUB_WORKFLOW_NAMES,
    SpecHubSyncResult,
    init_spec_hub,
    render_hub_workflows,
    update_spec_hub,
)


def test_render_hub_workflows_replaces_ref_and_flywheel_repo() -> None:
    """Business Rule: render_hub_workflows produz thin callers YAML válidos com ref e flywheel_repo injetados."""
    rendered = render_hub_workflows(
        harness_ref="v1.3.0", flywheel_repo="acme/custom-flywheel"
    )

    assert set(rendered.keys()) == set(HUB_WORKFLOW_NAMES)
    for name, content in rendered.items():
        parsed = yaml.safe_load(content)
        assert isinstance(parsed, dict), name
        assert "__HARNESS_REF__" not in content
        assert "__FLYWHEEL_REPO__" not in content
        assert "@v1.3.0" in content
    assert "acme/custom-flywheel" in rendered["spec-dispatch.yml"]


def test_init_spec_hub_scaffolds_full_structure_and_thin_callers(
    tmp_path: Path,
) -> None:
    """Business Rule: init_spec_hub cria estrutura DDD completa e thin callers apontando para harness-state."""
    hub_dir = tmp_path / "acme-spec-hub"
    result = init_spec_hub(
        path=hub_dir,
        project="acme",
        org="acme-org",
        flywheel_repo="acme-org/acme-flywheel",
        harness_ref="v1.3.0",
    )

    assert isinstance(result, SpecHubSyncResult)
    assert result.project == "acme"
    assert result.dry_run is False
    assert (hub_dir / "manifest.yaml").is_file()
    assert (hub_dir / "products" / "acme.yaml").is_file()
    assert (hub_dir / "capabilities").is_dir()
    assert (hub_dir / "specs" / "SPEC-TEMPLATE.md").is_file()
    assert (hub_dir / "justfile").is_file()
    assert (hub_dir / "AGENTS.md").is_file()
    assert (hub_dir / "CLAUDE.md").is_file()
    assert (hub_dir / ".harness" / "sensors" / "cicd_sensor.py").is_file()
    assert (
        hub_dir / ".claude" / "skills" / "hub-orchestration" / "SKILL.md"
    ).is_file()

    manifest = yaml.safe_load((hub_dir / "manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["project"] == "acme"
    repo_slugs = [r["repo"] for r in manifest["repositories"]]
    assert "acme-org/acme-spec-hub" in repo_slugs
    assert "acme-org/acme-flywheel" in repo_slugs

    for wf_name in HUB_WORKFLOW_NAMES:
        wf_path = hub_dir / ".github" / "workflows" / wf_name
        assert wf_path.is_file()
        wf_text = wf_path.read_text(encoding="utf-8")
        assert "@v1.3.0" in wf_text
        assert "eduardosan/harness-state/.github/workflows/reusable-" in wf_text

    assert not (hub_dir / ".github" / "workflows" / "bug-post-merge.yml").exists()
    assert not (hub_dir / ".github" / "workflows" / "tag-gate.yml").exists()
    assert ".flywheel_src/" in (hub_dir / ".gitignore").read_text(encoding="utf-8")


def test_init_spec_hub_refuses_non_empty_directory(tmp_path: Path) -> None:
    """Business Rule: init_spec_hub recusa sobrescrever diretório não vazio abortando com exit code 1."""
    target = tmp_path / "dirty-hub"
    target.mkdir()
    (target / "README.md").write_text("existing", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        init_spec_hub(path=target, project="acme")
    assert excinfo.value.code == 1


def test_update_spec_hub_regenerates_thin_callers_and_preserves_domain_files(
    tmp_path: Path,
) -> None:
    """Business Rule: update_spec_hub atualiza CI/CD para thin callers preservando manifest, products, capabilities e specs."""
    hub_dir = tmp_path / "existing-hub"
    init_spec_hub(
        path=hub_dir,
        project="harness",
        org="eduardosan",
        flywheel_repo="eduardosan/agentic-flywheel",
        harness_ref="main",
    )

    # Simula workflow inline legado e artefatos de domínio customizados
    legacy_wf = hub_dir / ".github" / "workflows" / "capabilities-sync.yml"
    legacy_wf.write_text("name: Legacy\n# flywheel.capabilities\n", encoding="utf-8")

    custom_manifest = (hub_dir / "manifest.yaml").read_text(encoding="utf-8")
    custom_product = (hub_dir / "products" / "harness.yaml").read_text(encoding="utf-8")
    custom_cap = hub_dir / "capabilities" / "core" / "capability.yaml"
    custom_cap.parent.mkdir(parents=True, exist_ok=True)
    custom_cap_text = "capability_id: core\nname: Core\n"
    custom_cap.write_text(custom_cap_text, encoding="utf-8")
    custom_spec = hub_dir / "specs" / "SPEC-001-demo.md"
    custom_spec_text = "---\nspec_id: SPEC-001\n---\n# Demo\n"
    custom_spec.write_text(custom_spec_text, encoding="utf-8")

    result = update_spec_hub(path=hub_dir, harness_ref="v1.4.0")

    assert result.dry_run is False
    assert len(result.updated_workflows) == len(HUB_WORKFLOW_NAMES)
    updated_wf = legacy_wf.read_text(encoding="utf-8")
    assert "flywheel.capabilities" not in updated_wf
    assert "reusable-capabilities-sync.yml@v1.4.0" in updated_wf

    # Preservação integral dos arquivos de domínio
    assert (hub_dir / "manifest.yaml").read_text(encoding="utf-8") == custom_manifest
    assert (hub_dir / "products" / "harness.yaml").read_text(
        encoding="utf-8"
    ) == custom_product
    assert custom_cap.read_text(encoding="utf-8") == custom_cap_text
    assert custom_spec.read_text(encoding="utf-8") == custom_spec_text


def test_update_spec_hub_dry_run_makes_no_disk_changes(tmp_path: Path) -> None:
    """Business Rule: update_spec_hub com --dry-run não altera nenhum arquivo no disco."""
    hub_dir = tmp_path / "dry-hub"
    init_spec_hub(path=hub_dir, project="harness")
    wf_path = hub_dir / ".github" / "workflows" / "capabilities-sync.yml"
    wf_path.write_text("name: Legacy Inline\n", encoding="utf-8")

    result = update_spec_hub(path=hub_dir, harness_ref="v9.9.9", dry_run=True)

    assert result.dry_run is True
    assert ".github/workflows/capabilities-sync.yml" in result.updated_workflows
    assert wf_path.read_text(encoding="utf-8") == "name: Legacy Inline\n"


def test_update_spec_hub_aborts_on_non_hub_directory(tmp_path: Path) -> None:
    """Business Rule: update_spec_hub aborta com exit code 1 se o diretório não contiver manifest.yaml."""
    not_a_hub = tmp_path / "random-dir"
    not_a_hub.mkdir()

    with pytest.raises(SystemExit) as excinfo:
        update_spec_hub(path=not_a_hub)
    assert excinfo.value.code == 1
    assert not (not_a_hub / ".github").exists()


def test_cli_hub_init_and_update_commands(tmp_path: Path) -> None:
    """Business Rule: CLI `harness hub init` e `harness hub update` operam ponta a ponta."""
    runner = CliRunner()
    hub_dir = tmp_path / "cli-spec-hub"

    init_res = runner.invoke(
        main,
        [
            "hub",
            "init",
            str(hub_dir),
            "--project",
            "demo",
            "--org",
            "eduardosan",
            "--harness-ref",
            "main",
        ],
    )
    assert init_res.exit_code == 0, init_res.output
    assert (hub_dir / "manifest.yaml").is_file()

    upd_res = runner.invoke(
        main,
        [
            "hub",
            "update",
            str(hub_dir),
            "--harness-ref",
            "v1.5.0",
        ],
    )
    assert upd_res.exit_code == 0, upd_res.output
    wf_content = (
        hub_dir / ".github" / "workflows" / "capabilities-sync.yml"
    ).read_text(encoding="utf-8")
    assert "reusable-capabilities-sync.yml@v1.5.0" in wf_content


def test_update_spec_hub_skip_workflows_preserves_workflow_files(
    tmp_path: Path,
) -> None:
    """Business Rule: update_spec_hub com skip_workflows=True sincroniza skills sem sobrescrever .github/workflows."""
    hub_dir = tmp_path / "skip-wf-hub"
    init_spec_hub(path=hub_dir, project="harness", harness_ref="main")
    wf_path = hub_dir / ".github" / "workflows" / "capabilities-sync.yml"
    wf_path.write_text("name: Custom Hub Workflow\n", encoding="utf-8")
    skill_path = hub_dir / ".claude" / "skills" / "hub-orchestration" / "SKILL.md"
    skill_path.write_text("# Stale Skill\n", encoding="utf-8")

    result = update_spec_hub(
        path=hub_dir, harness_ref="v1.4.0", skip_workflows=True
    )

    assert result.dry_run is False
    assert result.updated_workflows == []
    assert wf_path.read_text(encoding="utf-8") == "name: Custom Hub Workflow\n"
    assert skill_path.read_text(encoding="utf-8") != "# Stale Skill\n"
    assert (hub_dir / "AGENTS.md").is_file()


def test_cli_hub_update_accepts_skip_workflows_flag(tmp_path: Path) -> None:
    """Business Rule: CLI `harness hub update --skip-workflows` sai com 0 preservando workflows existentes."""
    runner = CliRunner()
    hub_dir = tmp_path / "cli-skip-wf-hub"
    init_spec_hub(path=hub_dir, project="demo", harness_ref="main")
    wf_path = hub_dir / ".github" / "workflows" / "capabilities-sync.yml"
    wf_path.write_text("name: Custom Pinned Workflow\n", encoding="utf-8")

    upd_res = runner.invoke(
        main,
        [
            "hub",
            "update",
            str(hub_dir),
            "--harness-ref",
            "v1.5.0",
            "--skip-workflows",
        ],
    )

    assert upd_res.exit_code == 0, upd_res.output
    assert wf_path.read_text(encoding="utf-8") == "name: Custom Pinned Workflow\n"

