"""Carregamento Tree-sitter e parsing AST/imports multi-linguagem (Python, Go, TypeScript)."""

import importlib
import importlib.util
from collections import defaultdict
from pathlib import Path
from types import ModuleType
from typing import Any

__all__ = [
    "QUERIES_CATALOG_ROOT",
    "collect_referenced_identifiers",
    "decode_node_text",
    "extract_first_line_signature",
    "extract_go_method_symbol_name",
    "extract_import_targets_from_node",
    "extract_symbol_name_from_node",
    "extract_ts_arrow_name",
    "load_optional_module",
    "load_query_file_source",
    "load_tree_sitter_language",
    "match_module_by_suffix",
    "parse_go_import_block",
    "parse_python_import_line",
    "parse_ts_import_line",
    "resolve_internal_import_target",
    "resolve_python_internal_import",
]


QUERIES_CATALOG_ROOT = Path(__file__).resolve().parent.parent / "catalog" / "languages"

def load_optional_module(module_name: str) -> ModuleType | None:
    """Carrega módulo opcional via ``importlib.util.find_spec`` sem try/except em import."""
    if importlib.util.find_spec(module_name) is None:
        return None
    return importlib.import_module(module_name)

def load_tree_sitter_language(language: str, file_suffix: str) -> Any | None:
    """Instancia ``tree_sitter.Language`` para Python, Go ou TypeScript/TSX."""
    ts_mod = load_optional_module("tree_sitter")
    if ts_mod is None:
        return None
    if language == "python":
        py_mod = load_optional_module("tree_sitter_python")
        return ts_mod.Language(py_mod.language()) if py_mod is not None else None
    if language == "go":
        go_mod = load_optional_module("tree_sitter_go")
        return ts_mod.Language(go_mod.language()) if go_mod is not None else None
    if language == "typescript":
        ts_lang_mod = load_optional_module("tree_sitter_typescript")
        if ts_lang_mod is None:
            return None
        raw_lang = (
            ts_lang_mod.language_tsx()
            if file_suffix.lower() == ".tsx"
            else ts_lang_mod.language_typescript()
        )
        return ts_mod.Language(raw_lang)
    return None

def decode_node_text(node: Any) -> str:
    """Decodifica texto UTF-8 de um nó ``tree_sitter.Node``."""
    raw: bytes = getattr(node, "text", b"") or b""
    return raw.decode("utf-8", errors="replace")

def extract_first_line_signature(node: Any) -> str:
    """Extrai a assinatura compacta (primeira linha) de um nó de símbolo."""
    text = decode_node_text(node).strip()
    if not text:
        return ""
    first_line = text.splitlines()[0].strip()
    return first_line[:160]

def collect_referenced_identifiers(root_node: Any, self_name: str) -> dict[str, int]:
    """Conta identificadores referenciados dentro do corpo de um símbolo."""
    counts: dict[str, int] = defaultdict(int)
    stack: list[Any] = [root_node]
    while stack:
        current = stack.pop()
        node_type: str = getattr(current, "type", "")
        if node_type in ("identifier", "type_identifier", "field_identifier"):
            name = decode_node_text(current).strip()
            if name and name != self_name:
                counts[name] += 1
        children = getattr(current, "children", ())
        stack.extend(reversed(children))
    return counts

def extract_symbol_name_from_node(node: Any) -> str:
    """Extrai o nome declarado de uma função, classe, método ou declaração léxica."""
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return decode_node_text(name_node).strip()
    if node.type == "type_declaration":
        for child in node.named_children:
            spec_name = child.child_by_field_name("name")
            if spec_name is not None:
                return decode_node_text(spec_name).strip()
    if node.type in ("lexical_declaration", "variable_declaration"):
        return extract_ts_arrow_name(node)
    return ""

def extract_ts_arrow_name(node: Any) -> str:
    """Extrai nome de constante TypeScript associada a função/arrow function."""
    for child in node.named_children:
        if child.type != "variable_declarator":
            continue
        val_node = child.child_by_field_name("value")
        name_node = child.child_by_field_name("name")
        if val_node is None or name_node is None:
            continue
        if val_node.type in ("arrow_function", "function_expression"):
            return decode_node_text(name_node).strip()
    return ""

def extract_go_method_symbol_name(node: Any) -> str:
    """Extrai identificador ``Receiver.Method`` ou ``Method`` para métodos Go."""
    name_node = node.child_by_field_name("name")
    return decode_node_text(name_node).strip() if name_node is not None else ""

def extract_import_targets_from_node(node: Any, language: str) -> list[str]:
    """Extrai nomes de módulos importados de um nó de import CST."""
    text = decode_node_text(node).strip()
    if language == "python":
        return parse_python_import_line(text)
    if language == "go":
        return parse_go_import_block(text)
    return parse_ts_import_line(text)

def parse_python_import_line(text: str) -> list[str]:
    """Extrai módulos raiz de declarações ``import`` / ``from ... import`` em Python."""
    stripped = text.strip()
    if stripped.startswith("from "):
        parts = stripped.split()
        if len(parts) >= 2:
            return [parts[1].lstrip(".") or parts[1]]
    if stripped.startswith("import "):
        body = stripped[7:]
        results: list[str] = []
        for item in body.split(","):
            token = item.strip().split(" as ")[0].strip()
            if token:
                results.append(token)
        return results
    return []

def parse_go_import_block(text: str) -> list[str]:
    """Extrai caminhos entre aspas de blocos ``import`` em Go."""
    imports: list[str] = []
    for line in text.splitlines():
        start = line.find('"')
        end = line.rfind('"')
        if start != -1 and end > start:
            imports.append(line[start + 1 : end])
    return imports

def parse_ts_import_line(text: str) -> list[str]:
    """Extrai especificadores de módulo de ``import ... from '...'`` em TypeScript."""
    for quote in ('"', "'"):
        idx = text.rfind(f"from {quote}")
        if idx == -1:
            continue
        sub = text[idx + 6 :]
        end = sub.find(quote)
        if end != -1:
            return [sub[:end]]
    return []

def load_query_file_source(language: str) -> str:
    """Carrega o arquivo declarativo ``queries/symbols.scm`` do catálogo da linguagem."""
    query_path = QUERIES_CATALOG_ROOT / language / "queries" / "symbols.scm"
    return query_path.read_text(encoding="utf-8") if query_path.is_file() else ""

def match_module_by_suffix(
    suffix: str,
    source_module: str,
    known_modules: set[str],
) -> str | None:
    """Encontra módulo interno distinto de ``source_module`` terminado por ``suffix``."""
    for candidate in sorted(known_modules):
        if candidate != source_module and candidate.endswith(suffix):
            return candidate
    return None

def resolve_python_internal_import(
    imp: str,
    source_module: str,
    known_modules: set[str],
) -> str | None:
    """Resolve import Python para módulo interno correspondente."""
    for candidate in sorted(known_modules):
        if candidate == source_module:
            continue
        if candidate == imp or candidate.endswith(f".{imp}") or imp.endswith(f".{candidate}"):
            return candidate
    return None

def resolve_internal_import_target(
    imp: str,
    source_module: str,
    known_modules: set[str],
    language: str,
) -> str | None:
    """Resolve um import externo para um identificador de módulo interno do pacote."""
    if imp in known_modules and imp != source_module:
        return imp
    if language == "python":
        return resolve_python_internal_import(imp, source_module, known_modules)
    if language == "typescript" and imp.startswith("."):
        return match_module_by_suffix(imp.rsplit("/", 1)[-1], source_module, known_modules)
    if language == "go":
        return match_module_by_suffix(imp.rsplit("/", 1)[-1], source_module, known_modules)
    return None
