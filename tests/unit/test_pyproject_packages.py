"""Testes unitários para resolução de raízes de pacotes e dependências via pyproject.toml."""

from pathlib import Path

import pytest

from harness_state.pyproject_packages import (
    read_project_name,
    resolve_internal_dependencies,
    resolve_python_package_roots,
)


@pytest.mark.spec("REQ-QG-02")
def test_resolve_hatch_packages_root_and_src_prefix(tmp_path: Path) -> None:
    """Business Rule: Hatch wheel packages deve ter precedência tanto para raiz simples quanto para src/<pkg>."""
    repo_a = tmp_path / "vehicles"
    (repo_a / "vehicles").mkdir(parents=True)
    (repo_a / "pyproject.toml").write_text(
        '[project]\nname = "vehicles"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["vehicles"]\n',
        encoding="utf-8",
    )
    assert read_project_name(repo_a) == "vehicles"
    assert resolve_python_package_roots(repo_a) == ["vehicles"]

    repo_b = tmp_path / "slackbot"
    (repo_b / "src" / "slackbot").mkdir(parents=True)
    (repo_b / "pyproject.toml").write_text(
        '[project]\nname = "slackbot"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/slackbot"]\n',
        encoding="utf-8",
    )
    assert resolve_python_package_roots(repo_b) == ["src/slackbot"]


@pytest.mark.spec("REQ-QG-02")
def test_resolve_setuptools_find_where_and_poetry_packages(tmp_path: Path) -> None:
    """Business Rule: Setuptools find.where e Poetry packages devem resolver apenas diretórios existentes."""
    repo_set = tmp_path / "flywheel"
    (repo_set / "src").mkdir(parents=True)
    (repo_set / "pyproject.toml").write_text(
        '[project]\nname = "agentic-flywheel"\n'
        '[tool.setuptools.packages.find]\nwhere = ["src", "missing"]\n',
        encoding="utf-8",
    )
    assert resolve_python_package_roots(repo_set) == ["src"]

    repo_list = tmp_path / "pkglist"
    (repo_list / "my" / "pkg").mkdir(parents=True)
    (repo_list / "pyproject.toml").write_text(
        '[project]\nname = "pkglist"\n'
        '[tool.setuptools]\npackages = ["my.pkg"]\n',
        encoding="utf-8",
    )
    assert resolve_python_package_roots(repo_list) == ["my/pkg"]

    repo_poetry = tmp_path / "poetry"
    (repo_poetry / "lib" / "demo").mkdir(parents=True)
    (repo_poetry / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n'
        '[tool.poetry]\npackages = [{include = "demo", from = "lib"}]\n',
        encoding="utf-8",
    )
    assert resolve_python_package_roots(repo_poetry) == ["lib/demo"]


@pytest.mark.spec("REQ-QG-02")
def test_resolve_fallbacks_src_project_name_and_empty(tmp_path: Path) -> None:
    """Business Rule: Sem declaração explícita, deve cair para src/, depois [project].name normalizado, senão lista vazia."""
    repo_src = tmp_path / "with-src"
    (repo_src / "src").mkdir(parents=True)
    (repo_src / "pyproject.toml").write_text('[project]\nname = "foo"\n', encoding="utf-8")
    assert resolve_python_package_roots(repo_src) == ["src"]

    repo_name = tmp_path / "with-name"
    (repo_name / "my_service").mkdir(parents=True)
    (repo_name / "pyproject.toml").write_text('[project]\nname = "my-service"\n', encoding="utf-8")
    assert resolve_python_package_roots(repo_name) == ["my_service"]

    repo_empty = tmp_path / "no-pyproject"
    repo_empty.mkdir()
    assert resolve_python_package_roots(repo_empty) == []


@pytest.mark.spec("REQ-QG-02")
def test_resolve_internal_dependencies_pep508_extras_and_versions(tmp_path: Path) -> None:
    """Business Rule: Dependências internas devem ser extraídas de PEP 508 com extras/versões e normalizadas."""
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "vehicles"\n'
        'dependencies = [\n'
        '  "google-adk[a2a]>=2.7.1",\n'
        '  "paralax_evo_crm[extra]>=0.2.39",\n'
        '  "paralax-agents-common>=0.0.26",\n'
        '  "pydantic>=2.12.0",\n'
        ']\n',
        encoding="utf-8",
    )
    dist_map = {
        "paralax-evo-crm": "paralax-evo-crm",
        "paralax-agents-common": "paralax-agents-common",
    }
    assert resolve_internal_dependencies(repo, dist_map) == [
        "paralax-evo-crm",
        "paralax-agents-common",
    ]
