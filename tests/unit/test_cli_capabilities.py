"""Testes unitários para o grupo de comandos CLI `harness cap` (REQ-CR-02)."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.cli import main


def build_sample_spec_hub(hub_dir: Path) -> None:
    """Cria um spec-hub mínimo com manifest.yaml, 2 capabilities e 1 requisito.

    Args:
        hub_dir: Diretório temporário alvo para o spec-hub de teste.
    """
    manifest = {
        "version": "1.0",
        "project": "harness",
        "repositories": [
            {
                "name": "repo-core",
                "repo": "org/repo-core",
                "role": "core",
                "language": "python",
                "depends_on": [],
            }
        ],
    }
    (hub_dir / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    cap_dir = hub_dir / "capabilities" / "capability-registry"
    cap_dir.mkdir(parents=True)
    (cap_dir / "capability-registry.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: capability-registry\n"
        "product: harness\n"
        "phase: 1\n"
        "status: planned\n"
        "drift: false\n"
        "capability_hotspot: false\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        "  - repo: org/repo-core\n"
        "    path: src/core/registry.py\n"
        "    symbols:\n"
        "      - Registry\n"
        "requirements:\n"
        '  - "[[REQ-CR-01]]"\n'
        "---\n\n"
        "# Capability Registry\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-CR-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-CR-01\n"
        'capability: "[[capability-registry]]"\n'
        "phase: 1\n"
        "status: planned\n"
        "test_refs: []\n"
        "---\n\n"
        "# REQ-CR-01\n",
        encoding="utf-8",
    )


@pytest.mark.spec("REQ-CR-02")
def test_cli_cap_tree_and_show(tmp_path: Path) -> None:
    """Business Rule: harness cap tree e cap show devem exibir árvore e detalhes das capabilities."""
    build_sample_spec_hub(tmp_path)
    runner = CliRunner()

    tree_result = runner.invoke(main, ["cap", "tree", "--spec-hub-dir", str(tmp_path)])
    assert tree_result.exit_code == 0, tree_result.output
    assert "capability-registry" in tree_result.output
    assert "REQ-CR-01" in tree_result.output

    show_result = runner.invoke(
        main, ["cap", "show", "capability-registry", "--spec-hub-dir", str(tmp_path)]
    )
    assert show_result.exit_code == 0, show_result.output
    assert "capability-registry" in show_result.output
    assert "src/core/registry.py" in show_result.output
    assert "REQ-CR-01" in show_result.output

    missing_result = runner.invoke(
        main, ["cap", "show", "inexistente", "--spec-hub-dir", str(tmp_path)]
    )
    assert missing_result.exit_code != 0


@pytest.mark.spec("REQ-CR-02")
def test_cli_cap_build_catalog_with_dashboard(tmp_path: Path) -> None:
    """Business Rule: harness cap build-catalog --with-dashboard deve gerar catalog.yaml e Dashboard.base."""
    build_sample_spec_hub(tmp_path)
    runner = CliRunner()

    result = runner.invoke(
        main,
        ["cap", "build-catalog", "--spec-hub-dir", str(tmp_path), "--with-dashboard"],
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / "catalog.yaml").is_file()
    assert (tmp_path / "Dashboard.base").is_file()
