"""Sensor determinístico de Traceability (`@pytest.mark.spec`) e AST Drift."""

from pathlib import Path

from harness_state.capabilities import (
    code_owner_matches,
    repo_names_match,
    strip_wikilink,
)
from harness_state.contracts import (
    parse_contract_symbol,
    verify_contracts_against_ast,
)
from harness_state.models import (
    CapabilityNode,
    ChangeProposal,
    ContractSpec,
    DriftReport,
    TraceabilityReport,
)
from harness_state.sensors.source_symbol_scanner import (
    IGNORED_SCAN_DIRS,
    collect_public_symbols_in_dir,
    collect_public_symbols_in_files,
    collect_public_symbols_in_src,
    get_git_changed_python_files,
    is_scannable_src_python,
    normalize_relative_posix,
    should_skip_path,
)
from harness_state.sensors.traceability_ast import (
    collect_spec_markers_in_file,
    extract_class_spec_markers,
    extract_spec_marker_ids,
    is_pytest_mark_spec_attr,
    iter_test_files,
    record_class_spec_markers,
    record_function_markers,
)

__all__ = [
    "IGNORED_SCAN_DIRS",
    "check_spec_code_drift",
    "check_spec_code_drift_for_files",
    "check_traceability",
    "collect_active_change_capabilities",
    "collect_public_symbols_in_dir",
    "collect_public_symbols_in_files",
    "collect_public_symbols_in_src",
    "collect_scoped_contracts_to_check",
    "collect_spec_markers_in_file",
    "contract_relevant_for_repo",
    "extract_class_spec_markers",
    "extract_spec_marker_ids",
    "get_git_changed_python_files",
    "has_matching_repo_owner",
    "is_pytest_mark_spec_attr",
    "is_scannable_src_python",
    "iter_test_files",
    "normalize_relative_posix",
    "record_class_spec_markers",
    "record_function_markers",
    "should_skip_path",
    "symbol_has_code_owner",
]

def check_traceability(
    req_ids: list[str],
    repo_dir: Path,
) -> TraceabilityReport:
    """Verifica cobertura rastreável de `REQ-IDs` por `@pytest.mark.spec`.

    Args:
        req_ids: Lista de identificadores de requisitos exigidos pelo gate.
        repo_dir: Diretório raiz do repositório contendo os testes.

    Returns:
        `TraceabilityReport` com `passed`, `covered_reqs` e `missing_reqs`.
    """
    all_markers: dict[str, list[str]] = {}
    for test_file in iter_test_files(repo_dir):
        file_markers = collect_spec_markers_in_file(test_file, repo_dir)
        for req_id, refs in file_markers.items():
            bucket = all_markers.setdefault(req_id, [])
            for ref in refs:
                if ref not in bucket:
                    bucket.append(ref)

    normalized_requested = list(
        dict.fromkeys(strip_wikilink(r) for r in req_ids if strip_wikilink(r))
    )
    if not normalized_requested:
        return TraceabilityReport(
            passed=True,
            covered_reqs={k: sorted(v) for k, v in sorted(all_markers.items())},
            missing_reqs=[],
        )

    covered: dict[str, list[str]] = {}
    missing: list[str] = []
    for req_id in normalized_requested:
        refs = all_markers.get(req_id, [])
        if refs:
            covered[req_id] = sorted(refs)
        else:
            missing.append(req_id)

    return TraceabilityReport(
        passed=len(missing) == 0,
        covered_reqs=covered,
        missing_reqs=missing,
    )

def has_matching_repo_owner(
    capabilities: list[CapabilityNode],
    repo_dir: Path,
) -> bool:
    """Indica se alguma capability declara `code_owners` com nome igual ao `repo_dir`."""
    repo_name = repo_dir.name
    for cap in capabilities:
        if any(repo_names_match(owner.repo, repo_name) for owner in cap.code_owners):
            return True
    return False

def contract_relevant_for_repo(
    contract: ContractSpec,
    repo_dir: Path,
    strict_repo_match: bool,
) -> bool:
    """Determina se um contrato deve ser auditado contra `repo_dir`."""
    repo_part, rel_path, _ = parse_contract_symbol(contract.symbol)
    if repo_part and strict_repo_match and repo_names_match(repo_part, repo_dir.name):
        return True
    return bool(rel_path) and (repo_dir / rel_path).is_file()

def collect_active_change_capabilities(
    active_change: ChangeProposal | None,
) -> set[str]:
    """Coleta IDs de capabilities já autorizadas por um `ChangeProposal` ativo."""
    if active_change is None:
        return set()
    allowed: set[str] = set()
    if active_change.primary_capability:
        allowed.add(strip_wikilink(active_change.primary_capability))
    for affected in active_change.affected_capabilities:
        cap_id = strip_wikilink(affected.capability)
        if cap_id:
            allowed.add(cap_id)
    return allowed

def symbol_has_code_owner(
    capabilities: list[CapabilityNode],
    repo_name: str,
    rel_path: str,
    symbol: str,
    strict_repo_match: bool,
) -> bool:
    """Verifica se `(rel_path, symbol)` possui ownership em alguma capability."""
    for cap in capabilities:
        for owner in cap.code_owners:
            owner_repo = owner.repo if strict_repo_match else repo_name
            if code_owner_matches(owner.model_copy(update={"repo": owner_repo}), repo_name, rel_path, symbol):
                return True
    return False

def check_spec_code_drift(
    repo_dir: Path,
    capabilities: list[CapabilityNode],
    active_change: ChangeProposal | None = None,
) -> DriftReport:
    """Detecta drift de contratos (`CONTRACT_DRIFT`) e código sem dono (`UNOWNED_CODE`).

    Args:
        repo_dir: Raiz do repositório alvo.
        capabilities: Living Capabilities carregadas do spec-hub.
        active_change: Change Proposal ativo autorizando evolução de contratos.

    Returns:
        `DriftReport` consolidado.
    """
    strict_repo_match = has_matching_repo_owner(capabilities, repo_dir)
    allowed_caps = collect_active_change_capabilities(active_change)

    contracts_to_check: list[ContractSpec] = []
    for cap in capabilities:
        if cap.capability_id in allowed_caps:
            continue
        for contract in cap.contracts:
            if contract_relevant_for_repo(contract, repo_dir, strict_repo_match):
                contracts_to_check.append(contract)

    contract_drifts: list[str] = []
    if contracts_to_check:
        ast_result = verify_contracts_against_ast(contracts_to_check, repo_dir)
        for err in ast_result.errors:
            contract_drifts.append(
                f"CONTRACT_DRIFT: {err} — execute 'harness sync code-to-spec' "
                "ou abra um Change Proposal."
            )

    unowned_symbols: list[str] = []
    for rel_path, symbol in collect_public_symbols_in_src(repo_dir):
        if not symbol_has_code_owner(
            capabilities, repo_dir.name, rel_path, symbol, strict_repo_match
        ):
            unowned_symbols.append(
                f"UNOWNED_CODE: {rel_path}::{symbol} não pertence a nenhuma "
                "capability em code_owners."
            )

    return DriftReport(
        has_drift=bool(contract_drifts or unowned_symbols),
        contract_drifts=contract_drifts,
        unowned_symbols=unowned_symbols,
    )

def collect_scoped_contracts_to_check(
    capabilities: list[CapabilityNode],
    repo_dir: Path,
    normalized_files: set[str],
    allowed_caps: set[str],
    strict_repo_match: bool,
) -> list[ContractSpec]:
    """Seleciona contratos cujos arquivos pertencem ao conjunto `normalized_files`."""
    contracts_to_check: list[ContractSpec] = []
    for cap in capabilities:
        if cap.capability_id in allowed_caps:
            continue
        for contract in cap.contracts:
            _, rel_path, _ = parse_contract_symbol(contract.symbol)
            if normalize_relative_posix(rel_path) not in normalized_files:
                continue
            if contract_relevant_for_repo(contract, repo_dir, strict_repo_match):
                contracts_to_check.append(contract)
    return contracts_to_check

def check_spec_code_drift_for_files(
    repo_dir: Path,
    capabilities: list[CapabilityNode],
    changed_files: list[str] | None = None,
    active_change: ChangeProposal | None = None,
) -> DriftReport:
    """Detecta drift de contratos e símbolos órfãos com escopo opcional (*boy scout*).

    Quando `changed_files` é `None`, delega integralmente para
    `check_spec_code_drift`. Quando fornecido (inclusive lista vazia), audita
    `CONTRACT_DRIFT` apenas nos contratos cujos arquivos estão em `changed_files`
    e `UNOWNED_CODE` apenas para símbolos públicos presentes nesses arquivos.

    Args:
        repo_dir: Raiz do repositório alvo.
        capabilities: Living Capabilities carregadas do spec-hub.
        changed_files: Lista opcional de caminhos relativos POSIX alterados.
        active_change: Change Proposal ativo autorizando evolução de contratos.

    Returns:
        `DriftReport` consolidado.
    """
    if changed_files is None:
        return check_spec_code_drift(
            repo_dir, capabilities, active_change=active_change
        )

    normalized_set = {
        normalize_relative_posix(item)
        for item in changed_files
        if normalize_relative_posix(item)
    }
    if not normalized_set:
        return DriftReport(has_drift=False, contract_drifts=[], unowned_symbols=[])

    strict_repo_match = has_matching_repo_owner(capabilities, repo_dir)
    allowed_caps = collect_active_change_capabilities(active_change)
    contracts_to_check = collect_scoped_contracts_to_check(
        capabilities, repo_dir, normalized_set, allowed_caps, strict_repo_match
    )

    contract_drifts: list[str] = []
    if contracts_to_check:
        ast_result = verify_contracts_against_ast(contracts_to_check, repo_dir)
        for err in ast_result.errors:
            contract_drifts.append(
                f"CONTRACT_DRIFT: {err} — execute 'harness sync code-to-spec' "
                "ou abra um Change Proposal."
            )

    unowned_symbols = [
        (
            f"UNOWNED_CODE: {rel_path}::{symbol} não pertence a nenhuma "
            "capability em code_owners."
        )
        for rel_path, symbol in collect_public_symbols_in_files(
            repo_dir, sorted(normalized_set)
        )
        if not symbol_has_code_owner(
            capabilities, repo_dir.name, rel_path, symbol, strict_repo_match
        )
    ]

    return DriftReport(
        has_drift=bool(contract_drifts or unowned_symbols),
        contract_drifts=contract_drifts,
        unowned_symbols=unowned_symbols,
    )
