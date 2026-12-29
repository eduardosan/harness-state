"""Varredura AST de símbolos públicos em src/ e escopo de arquivos Python alterados no Git."""

import ast
import logging
import subprocess
from pathlib import Path

from harness_state.pyproject_packages import resolve_python_package_roots

LOGGER = logging.getLogger(__name__)

__all__ = [
    "IGNORED_SCAN_DIRS",
    "collect_public_symbols_in_dir",
    "collect_public_symbols_in_files",
    "collect_public_symbols_in_src",
    "get_git_changed_python_files",
    "is_scannable_src_python",
    "normalize_relative_posix",
    "should_skip_path",
]


IGNORED_SCAN_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"})

def should_skip_path(path: Path, base_dir: Path) -> bool:
    """Indica se um caminho reside em diretório ignorado de scan."""
    rel_parts = path.relative_to(base_dir).parts
    return any(part in IGNORED_SCAN_DIRS for part in rel_parts)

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
    except OSError as exc:
        LOGGER.warning(
            "Failed to list git-changed Python files in %s: %s", repo_dir, exc
        )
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
        except (OSError, SyntaxError) as exc:
            LOGGER.debug("Skipping unparseable Python file %s: %s", py_file, exc)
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
        except (OSError, SyntaxError) as exc:
            LOGGER.debug("Skipping unparseable Python file %s: %s", py_file, exc)
            continue
        for node in tree.body:
            if isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not node.name.startswith("_"):
                symbols.append((rel_posix, node.name))
    return symbols
