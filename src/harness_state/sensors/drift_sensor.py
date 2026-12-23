"""Sensor determinístico de Traceability (`@pytest.mark.spec`) e AST Drift."""

import ast
import subprocess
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
from harness_state.pyproject_packages import resolve_python_package_roots

IGNORED_SCAN_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"})


def should_skip_path(path: Path, base_dir: Path) -> bool:
    """Indica se um caminho reside em diretório ignorado de scan."""
    rel_parts = path.relative_to(base_dir).parts
    return any(part in IGNORED_SCAN_DIRS for part in rel_parts)


def is_pytest_mark_spec_attr(func_expr: ast.expr) -> bool:
    """Verifica se uma expressão AST representa `pytest.mark.spec` ou `mark.spec`."""
    if not isinstance(func_expr, ast.Attribute) or func_expr.attr != "spec":
        return False
    value = func_expr.value
    if isinstance(value, ast.Attribute) and value.attr == "mark":
        return True
    return isinstance(value, ast.Name) and value.id == "mark"


def extract_spec_marker_ids(decorator: ast.expr) -> list[str]:
    """Extrai REQ-IDs declarados em um decorador `@pytest.mark.spec(...)`."""
    if not isinstance(decorator, ast.Call):
        return []
    if not is_pytest_mark_spec_attr(decorator.func):
        return []
    req_ids: list[str] = []
    for arg in decorator.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            cleaned = strip_wikilink(arg.value)
            if cleaned:
                req_ids.append(cleaned)
    return req_ids


def record_function_markers(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    test_ref: str,
    collected: dict[str, list[str]],
) -> None:
    """Registra marcadores `@pytest.mark.spec` de uma função ou método de teste."""
    if not func_node.name.startswith("test_"):
        return
    for decorator in func_node.decorator_list:
        for req_id in extract_spec_marker_ids(decorator):
            refs = collected.setdefault(req_id, [])
            if test_ref not in refs:
                refs.append(test_ref)


def extract_class_spec_markers(class_node: ast.ClassDef) -> list[str]:
    """Extrai REQ-IDs declarados em `@pytest.mark.spec(...)` no nível da classe."""
    markers: list[str] = []
    for decorator in class_node.decorator_list:
        for req_id in extract_spec_marker_ids(decorator):
            if req_id not in markers:
                markers.append(req_id)
    return markers


def record_class_spec_markers(
    class_node: ast.ClassDef,
    rel_posix: str,
    collected: dict[str, list[str]],
) -> None:
    """Registra marcadores `@pytest.mark.spec` de métodos e da própria classe de teste."""
    class_markers = extract_class_spec_markers(class_node)
    for child in class_node.body:
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        ref = f"{rel_posix}::{class_node.name}.{child.name}"
        record_function_markers(child, ref, collected)
        if not child.name.startswith("test_"):
            continue
        for req_id in class_markers:
            refs = collected.setdefault(req_id, [])
            if ref not in refs:
                refs.append(ref)


def collect_spec_markers_in_file(
    test_file: Path,
    repo_dir: Path,
) -> dict[str, list[str]]:
    """Coleta todos os `@pytest.mark.spec("REQ-...")` de um arquivo de teste Python.

    Suporta decoradores em funções, métodos e classes de teste (propagados aos
    métodos `test_*` da classe).

    Args:
        test_file: Caminho absoluto do arquivo de teste.
        repo_dir: Raiz do repositório para compor `test_ref` relativo.

    Returns:
        Dicionário `{req_id: ["tests/.../test_x.py::test_fn"]}`.
    """
    try:
        tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=str(test_file))
    except (OSError, SyntaxError):
        return {}

    rel_posix = test_file.relative_to(repo_dir).as_posix()
    collected: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            record_function_markers(node, f"{rel_posix}::{node.name}", collected)
        elif isinstance(node, ast.ClassDef):
            record_class_spec_markers(node, rel_posix, collected)
    return collected


def iter_test_files(repo_dir: Path) -> list[Path]:
    """Lista arquivos de teste Python (`test_*.py` / `*_test.py`) de forma ordenada."""
    scan_root = repo_dir / "tests" if (repo_dir / "tests").is_dir() else repo_dir
    if not scan_root.is_dir():
        return []
    files: list[Path] = []
    for candidate in sorted(scan_root.rglob("*.py")):
        if should_skip_path(candidate, repo_dir):
            continue
        if candidate.name.startswith("test_") or candidate.name.endswith("_test.py"):
            files.append(candidate)
    return files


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


def collect_public_symbols_in_dir(
    root_dir: Path,
    repo_dir: Path,
) -> list[tuple[str, str]]:
    """Extrai `(rel_path, symbol_name)` públicos de todos os módulos sob `root_dir`."""
    if not root_dir.is_dir():
        return []
    found: list[tuple[str, str]] = []
    for py_file in sorted(root_dir.rglob("*.py")):
        if py_file.name == "__init__.py" or should_skip_path(py_file, repo_dir):
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, SyntaxError):
            continue
        rel_posix = py_file.relative_to(repo_dir).as_posix()
        for node in tree.body:
            if isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not node.name.startswith("_"):
                found.append((rel_posix, node.name))
    return found


def collect_public_symbols_in_src(repo_dir: Path) -> list[tuple[str, str]]:
    """Lista `(rel_path, symbol_name)` de símbolos públicos nas raízes Python do repo."""
    symbols: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for root in resolve_python_package_roots(repo_dir):
        for entry in collect_public_symbols_in_dir(repo_dir / root, repo_dir):
            if entry not in seen:
                seen.add(entry)
                symbols.append(entry)
    return symbols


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


def normalize_relative_posix(path_value: str) -> str:
    """Normaliza caminhos relativos para formato POSIX sem prefixo `./`."""
    return path_value.replace("\\", "/").lstrip("./").strip()


def is_scannable_src_python(
    rel_posix: str,
    roots: tuple[str, ...] = ("src",),
) -> bool:
    """Indica se um caminho relativo é um módulo Python dentro das raízes de código."""
    if not rel_posix.endswith(".py") or Path(rel_posix).name == "__init__.py":
        return False
    normalized_roots = tuple(r.replace("\\", "/").strip("/") for r in roots if r.strip("/"))
    return any(rel_posix.startswith(f"{root}/") for root in normalized_roots)


def get_git_changed_python_files(
    repo_dir: Path,
    base_ref: str | None = None,
    staged_only: bool = False,
) -> list[str]:
    """Lista arquivos Python alterados nas raízes do pacote via `git diff --name-only`.

    Args:
        repo_dir: Diretório raiz do repositório Git alvo.
        base_ref: Referência base opcional (ex.: `origin/main`).
        staged_only: Quando True, inspeciona apenas arquivos staged (`--cached`).

    Returns:
        Lista ordenada e deduplicada de caminhos relativos POSIX escaneáveis.
    """
    if staged_only:
        cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"]
    elif base_ref:
        cmd = ["git", "diff", "--name-only", "--diff-filter=ACM", f"{base_ref}...HEAD"]
    else:
        cmd = ["git", "diff", "--name-only", "--diff-filter=ACM", "HEAD"]

    try:
        proc = subprocess.run(
            cmd,
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []

    if proc.returncode != 0:
        return []

    roots = tuple(resolve_python_package_roots(repo_dir)) or ("src",)
    selected: list[str] = []
    for raw_line in proc.stdout.splitlines():
        normalized = normalize_relative_posix(raw_line)
        if is_scannable_src_python(normalized, roots=roots) and normalized not in selected:
            selected.append(normalized)
    return sorted(selected)


def collect_public_symbols_in_files(
    repo_dir: Path,
    rel_files: list[str],
) -> list[tuple[str, str]]:
    """Lista `(rel_path, symbol_name)` públicos apenas para os arquivos informados."""
    roots = tuple(resolve_python_package_roots(repo_dir)) or ("src",)
    symbols: list[tuple[str, str]] = []
    for raw_rel in rel_files:
        rel_posix = normalize_relative_posix(raw_rel)
        if not is_scannable_src_python(rel_posix, roots=roots):
            continue
        py_file = repo_dir / rel_posix
        if not py_file.is_file() or should_skip_path(py_file, repo_dir):
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not node.name.startswith("_"):
                symbols.append((rel_posix, node.name))
    return symbols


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
