"""Testes unitários para Traceability Gate, Contract-to-AST Gate e Drift Sensor (REQ-QG-01, REQ-QG-02)."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from harness_state.cli import main
from harness_state.contracts import verify_contracts_against_ast
from harness_state.models import (
    AffectedCapability,
    CapabilityNode,
    ChangeProposal,
    CodeOwnerRef,
    ContractSpec,
)
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift,
    check_spec_code_drift_for_files,
    check_traceability,
)


def write_sample_repo(repo_dir: Path, source_code: str, module_rel: str = "src/pkg/service.py") -> None:
    """Cria estrutura mínima de repositório Python para testes do drift sensor."""
    module_file = repo_dir / module_rel
    module_file.parent.mkdir(parents=True, exist_ok=True)
    module_file.write_text(source_code, encoding="utf-8")


@pytest.mark.spec("REQ-QG-01")
def test_traceability_blocks_req_without_spec_marker(tmp_path: Path) -> None:
    """Business Rule: check_traceability deve reprovar quando um REQ-ID não possui teste marcado com @pytest.mark.spec."""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_sample.py").write_text(
        "def test_unmarked() -> None:\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )

    report = check_traceability(["REQ-LC-02"], tmp_path)

    assert report.passed is False
    assert report.missing_reqs == ["REQ-LC-02"]
    assert report.covered_reqs == {}


@pytest.mark.spec("REQ-QG-01")
def test_traceability_passes_with_pytest_mark_spec(tmp_path: Path) -> None:
    """Business Rule: check_traceability deve aprovar e vincular test_ref quando encontra @pytest.mark.spec."""
    tests_dir = tmp_path / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_feature.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-LC-02")\n'
        "def test_composite_wave_rule() -> None:\n"
        '    """Business Rule: valida regra."""\n'
        "    assert True is not False\n\n"
        "class TestGrouped:\n"
        '    @pytest.mark.spec("REQ-CR-01", "REQ-CR-02")\n'
        "    def test_grouped_rule(self) -> None:\n"
        "        assert 2 == 2\n",
        encoding="utf-8",
    )

    report = check_traceability(["REQ-LC-02", "REQ-CR-02"], tmp_path)

    assert report.passed is True
    assert report.missing_reqs == []
    assert report.covered_reqs["REQ-LC-02"] == [
        "tests/unit/test_feature.py::test_composite_wave_rule"
    ]
    assert report.covered_reqs["REQ-CR-02"] == [
        "tests/unit/test_feature.py::TestGrouped.test_grouped_rule"
    ]


@pytest.mark.spec("REQ-QG-02")
def test_contract_drift_on_signature_change_without_proposal(tmp_path: Path) -> None:
    """Business Rule: Alteração de assinatura pública sem Change Proposal deve reportar CONTRACT_DRIFT."""
    write_sample_repo(
        tmp_path,
        "def compute_total(amount: int, tax: int) -> int:\n"
        "    return amount + tax\n",
    )
    cap = CapabilityNode(
        capability_id="billing",
        code_owners=[
            CodeOwnerRef(
                repo=tmp_path.name,
                path="src/pkg/service.py",
                symbols=["compute_total"],
            )
        ],
        contracts=[
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/service.py::compute_total",
                signature="(amount: int) -> int",
            )
        ],
    )

    report = check_spec_code_drift(tmp_path, [cap], active_change=None)

    assert report.has_drift is True
    assert len(report.contract_drifts) == 1
    assert "CONTRACT_DRIFT" in report.contract_drifts[0]
    assert "harness sync code-to-spec" in report.contract_drifts[0]
    assert report.unowned_symbols == []


@pytest.mark.spec("REQ-QG-02")
def test_unowned_public_symbol_reported(tmp_path: Path) -> None:
    """Business Rule: Símbolo público fora de qualquer code_owners deve ser reportado como UNOWNED_CODE."""
    write_sample_repo(
        tmp_path,
        "def known_fn(value: str) -> str:\n"
        "    return value\n\n"
        "class OrphanService:\n"
        "    pass\n",
    )
    cap = CapabilityNode(
        capability_id="core",
        code_owners=[
            CodeOwnerRef(
                repo=tmp_path.name,
                path="src/pkg/service.py",
                symbols=["known_fn"],
            )
        ],
        contracts=[
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/service.py::known_fn",
                signature="(value: str) -> str",
            )
        ],
    )

    report = check_spec_code_drift(tmp_path, [cap], active_change=None)

    assert report.has_drift is True
    assert report.contract_drifts == []
    assert len(report.unowned_symbols) == 1
    assert "UNOWNED_CODE" in report.unowned_symbols[0]
    assert "OrphanService" in report.unowned_symbols[0]


@pytest.mark.spec("REQ-QG-02")
def test_internal_refactor_passes_without_drift(tmp_path: Path) -> None:
    """Business Rule: Refatoração interna preservando assinatura pública e ownership não deve gerar drift."""
    write_sample_repo(
        tmp_path,
        "def _normalize(value: str) -> str:\n"
        "    return value.strip().lower()\n\n"
        "def known_fn(value: str) -> str:\n"
        "    return _normalize(value)\n",
    )
    cap = CapabilityNode(
        capability_id="core",
        code_owners=[
            CodeOwnerRef(
                repo=tmp_path.name,
                path="src/pkg/service.py",
                symbols=["known_fn"],
            )
        ],
        contracts=[
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/service.py::known_fn",
                signature="(value: str) -> str",
            )
        ],
    )

    report = check_spec_code_drift(tmp_path, [cap], active_change=None)

    assert report.has_drift is False
    assert report.contract_drifts == []
    assert report.unowned_symbols == []


@pytest.mark.spec("REQ-QG-02")
def test_verify_contracts_against_ast_validates_methods_and_functions(
    tmp_path: Path,
) -> None:
    """Business Rule: verify_contracts_against_ast deve inspecionar AST real de funções, métodos e retornos."""
    write_sample_repo(
        tmp_path,
        "class Engine:\n"
        "    def __init__(self, name: str) -> None:\n"
        "        self.name = name\n\n"
        "    def run(self, count: int) -> bool:\n"
        "        return count > 0\n\n"
        "def helper_api(items: list[str]) -> int:\n"
        "    return len(items)\n",
    )

    ok_result = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol="sample:src/pkg/service.py::Engine",
                signature="(name: str) -> None",
            ),
            ContractSpec(
                symbol="sample:src/pkg/service.py::Engine.run",
                signature="(count: int) -> bool",
            ),
            ContractSpec(
                symbol="sample:src/pkg/service.py::helper_api",
                signature="(items: list[str]) -> int",
            ),
        ],
        tmp_path,
    )
    assert ok_result.valid is True
    assert ok_result.errors == []
    assert len(ok_result.schemas) == 3

    bad_result = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol="sample:src/pkg/service.py::Engine.run",
                signature="(count: int, mode: str) -> str",
            ),
            ContractSpec(
                symbol="sample:src/pkg/service.py::MissingSymbol",
                signature="() -> None",
            ),
        ],
        tmp_path,
    )
    assert bad_result.valid is False
    assert len(bad_result.errors) >= 2


@pytest.mark.spec("REQ-QG-02")
def test_verify_contracts_against_ast_checks_param_types_and_pydantic_fields(
    tmp_path: Path,
) -> None:
    """Business Rule: verify_contracts_against_ast valida tipos de parâmetros e campos anotados sem __init__."""
    write_sample_repo(
        tmp_path,
        "from typing import ClassVar\n\n"
        "class ItemPayload:\n"
        "    model_config: ClassVar[dict[str, str]] = {}\n"
        "    item_id: str\n"
        "    count: int\n\n"
        "def process_item(item_id: str, limit: int | None = None) -> bool:\n"
        "    return bool(item_id)\n",
    )

    ok_res = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol="sample:src/pkg/service.py::ItemPayload",
                signature="(item_id: str, count: int)",
            ),
            ContractSpec(
                symbol="sample:src/pkg/service.py::process_item",
                signature="(item_id: 'str', limit: int|None = None) -> bool",
            ),
        ],
        tmp_path,
    )
    assert ok_res.valid is True, ok_res.errors

    bad_type = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol="sample:src/pkg/service.py::ItemPayload",
                signature="(item_id: int, count: int)",
            ),
            ContractSpec(
                symbol="sample:src/pkg/service.py::process_item",
                signature="(item_id: int, limit: int | None = None) -> bool",
            ),
        ],
        tmp_path,
    )
    assert bad_type.valid is False
    assert len(bad_type.errors) == 2


@pytest.mark.spec("REQ-QG-02")
def test_active_change_proposal_allows_governed_contract_evolution(
    tmp_path: Path,
) -> None:
    """Business Rule: Change Proposal ativo cobrindo a capability dispensa alerta de CONTRACT_DRIFT."""
    write_sample_repo(
        tmp_path,
        "def compute_total(amount: int, tax: int) -> int:\n"
        "    return amount + tax\n",
    )
    cap = CapabilityNode(
        capability_id="billing",
        code_owners=[
            CodeOwnerRef(
                repo=tmp_path.name,
                path="src/pkg/service.py",
                symbols=["compute_total"],
            )
        ],
        contracts=[
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/service.py::compute_total",
                signature="(amount: int) -> int",
            )
        ],
    )
    active_change = ChangeProposal(
        change_id="CHG-010",
        status="APPROVED",
        primary_capability="billing",
        affected_capabilities=[
            AffectedCapability(
                capability="billing",
                role="upstream-contract",
                requirements=["REQ-B-01"],
            )
        ],
    )

    report = check_spec_code_drift(tmp_path, [cap], active_change=active_change)

    assert report.has_drift is False
    assert report.contract_drifts == []


@pytest.mark.spec("REQ-QG-01")
def test_cli_cap_quality_gate_commands(tmp_path: Path) -> None:
    """Business Rule: CLI deve expor check-traceability, verify-contracts e check-drift sob `harness cap`."""
    repo_dir = tmp_path / "sample-repo"
    hub_dir = tmp_path / "spec-hub"
    write_sample_repo(
        repo_dir,
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
    )
    tests_dir = repo_dir / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_greet.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-GR-01")\n'
        "def test_greet_ok() -> None:\n"
        '    """Business Rule: greet ok."""\n'
        "    assert len('hi') == 2\n",
        encoding="utf-8",
    )
    cap_dir = hub_dir / "capabilities" / "greeting"
    cap_dir.mkdir(parents=True)
    (hub_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"version": "1.0", "project": "demo", "repositories": []}),
        encoding="utf-8",
    )
    (cap_dir / "greeting.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: greeting\n"
        "status: active\n"
        "phase: 1\n"
        "code_owners:\n"
        "  - repo: sample-repo\n"
        "    path: src/pkg/service.py\n"
        "    symbols:\n"
        "      - greet\n"
        "contracts:\n"
        '  - symbol: "sample-repo:src/pkg/service.py::greet"\n'
        '    signature: "(name: str) -> str"\n'
        "requirements:\n"
        '  - "[[REQ-GR-01]]"\n'
        "---\n# Greeting\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    res_trace = runner.invoke(
        main,
        ["cap", "check-traceability", "--req", "REQ-GR-01", "--repo-dir", str(repo_dir)],
    )
    assert res_trace.exit_code == 0, res_trace.output
    assert "REQ-GR-01" in res_trace.output

    res_ast = runner.invoke(
        main,
        [
            "cap",
            "verify-contracts",
            "--repo-dir",
            str(repo_dir),
            "--spec-hub-dir",
            str(hub_dir),
        ],
    )
    assert res_ast.exit_code == 0, res_ast.output

    res_drift = runner.invoke(
        main,
        [
            "cap",
            "check-drift",
            "--repo-dir",
            str(repo_dir),
            "--spec-hub-dir",
            str(hub_dir),
        ],
    )
    assert res_drift.exit_code == 0, res_drift.output


@pytest.mark.spec("REQ-QG-01")
def test_traceability_collects_class_level_spec_marker(tmp_path: Path) -> None:
    """Business Rule: @pytest.mark.spec no nível da classe deve propagar para seus métodos test_*."""
    tests_dir = tmp_path / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_cls.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-QG-01")\n'
        "class TestSuite:\n"
        "    def test_first(self) -> None:\n"
        '        """Business Rule: primeiro."""\n'
        "        assert 1 == 1\n",
        encoding="utf-8",
    )

    report = check_traceability(["REQ-QG-01"], tmp_path)

    assert report.passed is True
    assert report.covered_reqs["REQ-QG-01"] == [
        "tests/unit/test_cls.py::TestSuite.test_first"
    ]


@pytest.mark.spec("REQ-QG-02")
def test_drift_for_files_ignores_legacy_unowned_modules(tmp_path: Path) -> None:
    """Business Rule: check_spec_code_drift_for_files deve ignorar UNOWNED_CODE fora de changed_files (boy scout)."""

    write_sample_repo(tmp_path, "def legacy_fn() -> int:\n    return 1\n", "src/pkg/legacy.py")
    write_sample_repo(tmp_path, "def owned_fn(x: int) -> int:\n    return x\n", "src/pkg/owned.py")
    cap = CapabilityNode(
        capability_id="core",
        code_owners=[
            CodeOwnerRef(repo=tmp_path.name, path="src/pkg/owned.py", symbols=["owned_fn"])
        ],
        contracts=[
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/owned.py::owned_fn",
                signature="(x: int) -> int",
            )
        ],
    )

    full_report = check_spec_code_drift_for_files(tmp_path, [cap], changed_files=None)
    assert full_report.has_drift is True
    assert len(full_report.unowned_symbols) == 1

    scoped_report = check_spec_code_drift_for_files(
        tmp_path, [cap], changed_files=["src/pkg/owned.py"]
    )
    assert scoped_report.has_drift is False

    empty_report = check_spec_code_drift_for_files(tmp_path, [cap], changed_files=[])
    assert empty_report.has_drift is False


@pytest.mark.spec("REQ-QG-02")
def test_cli_sync_check_drift_diff_only(tmp_path: Path) -> None:
    """Business Rule: `harness sync check-drift --diff-only` deve rodar sem falhar em módulos legados não tocados."""
    repo_dir = tmp_path / "spoke"
    hub_dir = tmp_path / "hub"
    write_sample_repo(repo_dir, "def legacy_fn() -> int:\n    return 1\n", "src/pkg/legacy.py")
    (hub_dir / "capabilities" / "core").mkdir(parents=True)
    (hub_dir / "capabilities" / "core" / "core.md").write_text(
        "---\ntype: capability\ncapability_id: core\n---\n\n# Core\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "sync",
            "check-drift",
            "--diff-only",
            "--repo-dir",
            str(repo_dir),
            "--spec-hub-dir",
            str(hub_dir),
        ],
    )
    assert res.exit_code == 0, res.output


@pytest.mark.spec("REQ-QG-02")
def test_verify_contracts_follows_explicit_facade_reexports(tmp_path: Path) -> None:
    """Business Rule: verify_contracts_against_ast deve seguir re-exports explícitos de fachada e detectar divergência real e ciclos."""
    pkg_dir = tmp_path / "src" / "pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "impl.py").write_text(
        "def compute_total(amount: int) -> int:\n"
        "    return amount\n",
        encoding="utf-8",
    )
    (pkg_dir / "facade.py").write_text(
        "from pkg.impl import compute_total\n\n"
        '__all__ = ["compute_total"]\n',
        encoding="utf-8",
    )
    (pkg_dir / "cycle_a.py").write_text(
        "from pkg.cycle_b import looped_fn\n",
        encoding="utf-8",
    )
    (pkg_dir / "cycle_b.py").write_text(
        "from pkg.cycle_a import looped_fn\n",
        encoding="utf-8",
    )

    ok_res = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/facade.py::compute_total",
                signature="(amount: int) -> int",
            )
        ],
        tmp_path,
    )
    assert ok_res.valid is True, ok_res.errors

    bad_sig_res = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/facade.py::compute_total",
                signature="(amount: str) -> str",
            )
        ],
        tmp_path,
    )
    assert bad_sig_res.valid is False
    assert "Assinatura divergente" in bad_sig_res.errors[0]

    missing_res = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/facade.py::does_not_exist",
                signature="() -> None",
            )
        ],
        tmp_path,
    )
    assert missing_res.valid is False
    assert "Símbolo ausente na AST" in missing_res.errors[0]

    cycle_res = verify_contracts_against_ast(
        [
            ContractSpec(
                symbol=f"{tmp_path.name}:src/pkg/cycle_a.py::looped_fn",
                signature="() -> None",
            )
        ],
        tmp_path,
    )
    assert cycle_res.valid is False
    assert "Símbolo ausente na AST" in cycle_res.errors[0]


@pytest.mark.spec("REQ-QG-02")
def test_cli_check_drift_and_verify_contracts_fail_on_unmatched_repo_dir(
    tmp_path: Path,
) -> None:
    """Business Rule: check-drift e verify-contracts devem falhar em vez de emitir falso verde quando repo-dir não casa com nenhum contrato/spoke."""
    hub_dir = tmp_path / "spec-hub"
    empty_dir = tmp_path / "wrong-root"
    empty_dir.mkdir(parents=True)
    cap_dir = hub_dir / "capabilities" / "greeting"
    cap_dir.mkdir(parents=True)
    (cap_dir / "greeting.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: greeting\n"
        "status: active\n"
        "phase: 1\n"
        "code_owners:\n"
        "  - repo: sample-repo\n"
        "    path: src/pkg/service.py\n"
        "    symbols:\n"
        "      - greet\n"
        "contracts:\n"
        '  - symbol: "sample-repo:src/pkg/service.py::greet"\n'
        '    signature: "(name: str) -> str"\n'
        "---\n# Greeting\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    verify_res = runner.invoke(
        main,
        [
            "cap",
            "verify-contracts",
            "--repo-dir",
            str(empty_dir),
            "--spec-hub-dir",
            str(hub_dir),
        ],
    )
    assert verify_res.exit_code != 0
    assert "nenhum contrato" in verify_res.output.lower()

    drift_res = runner.invoke(
        main,
        [
            "sync",
            "check-drift",
            "--repo-dir",
            str(empty_dir),
            "--spec-hub-dir",
            str(hub_dir),
        ],
    )
    assert drift_res.exit_code != 0
    assert "nenhum contrato" in drift_res.output.lower()


