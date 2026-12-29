"""Descoberta de testes e extração AST de marcadores @pytest.mark.spec."""

import ast
import logging
from pathlib import Path

from harness_state.capabilities import strip_wikilink
from harness_state.sensors.source_symbol_scanner import should_skip_path

LOGGER = logging.getLogger(__name__)

__all__ = [
    "collect_spec_markers_in_file",
    "extract_class_spec_markers",
    "extract_spec_marker_ids",
    "is_pytest_mark_spec_attr",
    "iter_test_files",
    "record_class_spec_markers",
    "record_function_markers",
]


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
    except (OSError, SyntaxError) as exc:
        LOGGER.debug("Skipping unparseable test file %s: %s", test_file, exc)
        return {}

    rel_posix = test_file.relative_to(repo_dir).as_posix()
    collected: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            record_function_markers(node, f"{rel_posix}::{node.name}", collected)
        elif isinstance(node, ast.ClassDef):
            record_class_spec_markers(node, rel_posix, collected)
    return collected
