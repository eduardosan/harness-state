"""Testes TDD para estrutura de skills de Spec Hub, bug-workflow e Superpowers."""

from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from harness_state.cli import main
from harness_state.installer import (
    detect_project_language,
    install_module_harness,
    is_spec_hub_root,
)
from harness_state.workspace import init_all_repositories


def test_detect_project_language_identifies_spec_hub_from_manifest_yaml(
    tmp_path: Path,
) -> None:
    """Business Rule: Diretório com manifest.yaml sem manifesto de código é 'hub'."""
    (tmp_path / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")

    assert is_spec_hub_root(tmp_path) is True
    assert detect_project_language(tmp_path) == "hub"


def test_install_module_harness_on_spec_hub_installs_hub_and_bug_skills(
    tmp_path: Path,
) -> None:
    """Business Rule: Spec Hub recebe skills de orquestração, bug e SDD alinhadas."""
    (tmp_path / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")

    result = install_module_harness(project_root=tmp_path)

    assert result.language == "hub"
    skills_dir = tmp_path / ".claude" / "skills"

    hub_skill = skills_dir / "hub-orchestration" / "SKILL.md"
    assert hub_skill.is_file()
    hub_text = hub_skill.read_text(encoding="utf-8")
    assert "superpowers" in hub_text.lower()
    assert "harness spec" in hub_text
    assert "harness bug" in hub_text
    assert "prompts" in hub_text.lower()
    assert "products/" in hub_text
    assert "capabilities/" in hub_text
    assert "H3" in hub_text
    assert "Score >= 90" in hub_text
    assert "Gate 1" in hub_text and "Gate 4" in hub_text
    assert "SPEC-011" in hub_text
    assert "harness spec update" in hub_text
    assert "frozen_tasks" in hub_text
    assert "score >= 0.8" in hub_text
    assert "mesmo agente autor" in hub_text

    bug_skill = skills_dir / "bug-workflow" / "SKILL.md"
    assert bug_skill.is_file()
    bug_text = bug_skill.read_text(encoding="utf-8")
    assert "systematic-debugging" in bug_text
    assert "harness bug plan" in bug_text
    assert "harness bug ready" in bug_text
    assert "harness bug run" in bug_text
    assert "harness bug finish" in bug_text
    assert "rca_guidelines.md" in bug_text
    assert "roles/logging.viewer" in bug_text
    assert "bug:ready" in bug_text
    assert "Cenário A" in bug_text
    assert "Cenário B" in bug_text
    assert "Cenário C" in bug_text
    assert "agent/bug-issue-" in bug_text

    sdd_skill = skills_dir / "sdd-workflow" / "SKILL.md"
    assert sdd_skill.is_file()
    sdd_text = sdd_skill.read_text(encoding="utf-8")
    assert "<project>-spec-hub/specs/SPEC-XXX" in sdd_text
    assert "guarda apenas a organização" not in sdd_text

    federated_skill = skills_dir / "federated-sdd" / "SKILL.md"
    assert federated_skill.is_file()
    fed_text = federated_skill.read_text(encoding="utf-8")
    assert "harness spec refine" in fed_text
    assert "bug-workflow" in fed_text

    assert (tmp_path / "specs" / "SPEC-TEMPLATE.md").is_file()
    assert (tmp_path / "AGENTS.md").is_file()
    assert (tmp_path / "CLAUDE.md").is_file()


def test_install_module_harness_on_spoke_installs_bug_workflow_only_for_spoke(
    tmp_path: Path,
) -> None:
    """Business Rule: Spoke recebe bug-workflow comum, mas não skill exclusiva de hub."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'spoke-svc'\n", encoding="utf-8"
    )

    result = install_module_harness(project_root=tmp_path)

    assert result.language == "python"
    skills_dir = tmp_path / ".claude" / "skills"
    assert (skills_dir / "bug-workflow" / "SKILL.md").is_file()
    assert not (skills_dir / "hub-orchestration" / "SKILL.md").exists()


def test_install_module_harness_on_hub_with_superpowers_installs_both(
    tmp_path: Path,
) -> None:
    """Business Rule: Hub com with_superpowers=True instala Superpowers + Hub skills."""
    mock_upstream = tmp_path / "upstream_superpowers"
    for skill_name in (
        "using-superpowers",
        "brainstorming",
        "systematic-debugging",
        "writing-plans",
    ):
        skill_dir = mock_upstream / "skills" / skill_name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {skill_name}\n---\n# {skill_name}\n", encoding="utf-8"
        )

    hub_dir = tmp_path / "paralax-spec-hub"
    hub_dir.mkdir()
    (hub_dir / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")

    with patch(
        "harness_state.superpowers.sync_superpowers_upstream",
        return_value=mock_upstream,
    ):
        result = install_module_harness(project_root=hub_dir, with_superpowers=True)

    skills_dir = hub_dir / ".claude" / "skills"
    assert (skills_dir / "using-superpowers" / "SKILL.md").is_file()
    assert (skills_dir / "brainstorming" / "SKILL.md").is_file()
    assert (skills_dir / "systematic-debugging" / "SKILL.md").is_file()
    assert (skills_dir / "hub-orchestration" / "SKILL.md").is_file()
    assert (skills_dir / "bug-workflow" / "SKILL.md").is_file()
    assert any("hub-orchestration" in p for p in result.installed_skills)


def test_init_all_repositories_forwards_with_superpowers_flag(tmp_path: Path) -> None:
    """Business Rule: init_all_repositories propaga with_superpowers aos módulos."""
    hub_dir = tmp_path / "demo-hub"
    hub_dir.mkdir()
    manifest_file = hub_dir / "manifest.yaml"
    manifest_file.write_text(
        "repositories:\n"
        "  - name: demo-hub\n"
        "    repo: org/demo-hub\n"
        "    role: hub\n"
        "    language: yaml\n",
        encoding="utf-8",
    )

    with (
        patch("harness_state.workspace.sync_workspace_repositories"),
        patch("harness_state.workspace.install_module_harness") as mock_install,
    ):
        init_all_repositories(
            manifest_path=manifest_file,
            workspace_root=tmp_path,
            with_superpowers=True,
        )

    mock_install.assert_called_once()
    assert mock_install.call_args.kwargs["with_superpowers"] is True


def test_harness_install_cli_defaults_to_with_superpowers_true(
    tmp_path: Path,
) -> None:
    """Business Rule: `harness install` ativa Superpowers por padrão na CLI."""
    runner = CliRunner()
    with patch("harness_state.installer.install_module_harness") as mock_install:
        mock_install.return_value.project_root = tmp_path
        mock_install.return_value.language = "hub"
        res_default = runner.invoke(main, ["install", "--path", str(tmp_path)])
        assert res_default.exit_code == 0
        assert mock_install.call_args.kwargs["with_superpowers"] is True

        res_opt_out = runner.invoke(
            main, ["install", "--path", str(tmp_path), "--no-superpowers"]
        )
        assert res_opt_out.exit_code == 0
        assert mock_install.call_args.kwargs["with_superpowers"] is False


def test_hub_and_sdd_skills_mandate_langfuse_prompt_mapping_and_planning_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: Skills exigem mapeamento de prompts Langfuse e branch na spec."""
    (tmp_path / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")
    install_module_harness(project_root=tmp_path)
    skills_dir = tmp_path / ".claude" / "skills"

    for skill_name in ("hub-orchestration", "sdd-workflow", "federated-sdd"):
        text = (skills_dir / skill_name / "SKILL.md").read_text(encoding="utf-8")
        assert "target_repo:" in text or "target_repo" in text
        assert "symbol" in text
        assert "prompts: []" in text
        assert "Langfuse" in text
        assert "§3.5" in text
        assert "spec/SPEC-" in text or "spec/<spec-id>" in text.lower()
        assert "harness spec plan --spec" in text

    bug_text = (skills_dir / "bug-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "prompts:" in bug_text
    assert "symbol" in bug_text
    assert "Langfuse" in bug_text
    assert "§3.5" in bug_text


def test_hub_and_sdd_skills_define_complete_github_delivery_contract(
    tmp_path: Path,
) -> None:
    """Business Rule: Skills definem tudo que precisa ser enviado ao GitHub."""
    (tmp_path / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")
    install_module_harness(project_root=tmp_path)
    skills_dir = tmp_path / ".claude" / "skills"

    for skill_name in ("hub-orchestration", "sdd-workflow", "federated-sdd"):
        text = (skills_dir / skill_name / "SKILL.md").read_text(encoding="utf-8")
        assert "gh pr create" in text
        assert "git push -u origin" in text
        assert "git tag" in text
        assert "Closes #<issue>" in text or "Closes #" in text
        assert "capability.yaml" in text

    bug_text = (skills_dir / "bug-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "gh pr create" in bug_text
    assert "git push -u origin" in bug_text
    assert "Fixes #<issue>" in bug_text
    assert "git tag" in bug_text


def test_all_lifecycle_skills_mandate_language_harness_skills_before_pr(
    tmp_path: Path,
) -> None:
    """Business Rule: Skills exigem rodar skills de harness da linguagem antes do PR."""
    (tmp_path / "manifest.yaml").write_text("repositories: []\n", encoding="utf-8")
    install_module_harness(project_root=tmp_path)
    skills_dir = tmp_path / ".claude" / "skills"

    for skill_name in (
        "hub-orchestration",
        "sdd-workflow",
        "federated-sdd",
        "bug-workflow",
        "git-governance",
    ):
        text = (skills_dir / skill_name / "SKILL.md").read_text(encoding="utf-8")
        assert "fluent-python" in text
        assert "python-style" in text
        assert "go-idioms" in text
        assert "ts-react" in text
        assert (
            "antes de abrir ou fechar" in text.lower()
            or "antes de fechar" in text.lower()
        )
