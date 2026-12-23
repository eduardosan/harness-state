"""Testes de drift sensor e WorkspaceToolAdapter em repositórios Python sem pasta src/."""

import subprocess
from pathlib import Path

import pytest

from harness_state.models import CapabilityNode, CodeOwnerRef, ContractSpec
from harness_state.runtimes.pydantic_coder import WorkspaceToolAdapter
from harness_state.runtimes.roles import RolePermission
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift,
    check_spec_code_drift_for_files,
    get_git_changed_python_files,
)


def _create_vehicles_repo(tmp_path: Path) -> Path:
    """Cria spoke Python com layout `vehicles/` declarado via hatch."""
    repo = tmp_path / "customer-support-vehicles"
    (repo / "vehicles").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "vehicles"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["vehicles"]\n',
        encoding="utf-8",
    )
    (repo / "vehicles" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "vehicles" / "service.py").write_text(
        "def find_car(model: str) -> str:\n    return model\n\n"
        "def orphan_helper(flag: bool) -> bool:\n    return flag\n",
        encoding="utf-8",
    )
    return repo


@pytest.mark.spec("REQ-QG-02")
def test_drift_sensor_detects_unowned_and_contract_drift_outside_src(
    tmp_path: Path,
) -> None:
    """Business Rule: Drift sensor deve auditar raízes declaradas no pyproject.toml mesmo sem pasta src/."""
    repo = _create_vehicles_repo(tmp_path)
    caps = [
        CapabilityNode(
            capability_id="crm",
            code_owners=[
                CodeOwnerRef(
                    repo="paralax-ia/customer-support-vehicles",
                    path="vehicles/service.py",
                    symbols=["find_car"],
                )
            ],
            contracts=[
                ContractSpec(
                    symbol="customer-support-vehicles:vehicles/service.py::find_car",
                    signature="(model: str, year: int) -> str",
                )
            ],
        )
    ]

    report = check_spec_code_drift(repo, caps)
    assert report.has_drift is True
    assert any("CONTRACT_DRIFT" in item for item in report.contract_drifts)
    assert any("vehicles/service.py::orphan_helper" in item for item in report.unowned_symbols)

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    (repo / "vehicles" / "extra.py").write_text(
        "def added_fn() -> int:\n    return 1\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "vehicles/extra.py"], cwd=repo, check=True)
    changed = get_git_changed_python_files(repo, staged_only=True)
    assert changed == ["vehicles/extra.py"]

    scoped = check_spec_code_drift_for_files(repo, caps, changed_files=changed)
    assert scoped.has_drift is True
    assert any("vehicles/extra.py::added_fn" in item for item in scoped.unowned_symbols)


@pytest.mark.spec("REQ-AR-02")
def test_workspace_tool_adapter_uses_pyproject_package_root_for_write_code(
    tmp_path: Path,
) -> None:
    """Business Rule: WorkspaceToolAdapter deve permitir WRITE_CODE em pacotes do pyproject.toml e bloquear tests/."""
    repo = _create_vehicles_repo(tmp_path)
    adapter = WorkspaceToolAdapter(repo, RolePermission.WRITE_CODE)
    assert adapter.write_workspace_file("vehicles/new_mod.py", "X = 1\n").startswith("OK:")
    assert adapter.write_workspace_file("tests/bad.py", "X = 1\n").startswith("ERRO:")
    assert adapter.write_workspace_file("src/bad.py", "X = 1\n").startswith("ERRO:")
