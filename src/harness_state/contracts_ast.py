"""Extração AST de assinaturas Python, normalização PEP 484 e validação unitária de contratos."""

import ast
import logging
import re
from pathlib import Path

from harness_state.models import ContractSpec

LOGGER = logging.getLogger(__name__)

__all__ = [
    "compare_param_types",
    "compare_symbol_signature",
    "extract_actual_symbol_specs",
    "extract_ast_arg_names",
    "extract_ast_arg_specs",
    "extract_class_annotated_fields",
    "find_ast_symbol",
    "find_reexported_ast_symbol",
    "format_arg_type",
    "load_ast_module_cached",
    "match_import_from_alias",
    "normalize_type_annotation",
    "parse_contract_symbol",
    "parse_expected_signature",
    "parse_expected_signature_specs",
    "resolve_ast_symbol",
    "resolve_callable_for_class",
    "resolve_import_from_module_path",
    "validate_single_ast_contract",
]


def parse_contract_symbol(symbol: str) -> tuple[str | None, str, str]:
    """Extrai `(repo, rel_path, qualname)` de um símbolo de contrato.

    Aceita formatos `"<repo>:<rel_path>::<qualname>"` ou `"<rel_path>::<qualname>"`.

    Args:
        symbol: String de identificação do símbolo no contrato.

    Returns:
        Tupla `(repo_opcional, caminho_relativo, qualname)`.
    """
    cleaned = symbol.strip()
    if "::" not in cleaned:
        return None, cleaned, ""
    target_part, qualname = cleaned.split("::", 1)
    if ":" in target_part:
        repo_part, rel_path = target_part.split(":", 1)
        return repo_part.strip() or None, rel_path.strip(), qualname.strip()
    return None, target_part.strip(), qualname.strip()

def load_ast_module_cached(
    file_path: Path,
    ast_cache: dict[Path, ast.Module | None],
) -> ast.Module | None:
    """Carrega e faz cache da AST de um arquivo Python."""
    if file_path in ast_cache:
        return ast_cache[file_path]
    if not file_path.is_file():
        ast_cache[file_path] = None
        return None
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except (OSError, SyntaxError) as exc:
        LOGGER.debug("Skipping unparseable contract file %s: %s", file_path, exc)
        ast_cache[file_path] = None
        return None
    ast_cache[file_path] = tree
    return tree

def find_ast_symbol(
    tree: ast.Module,
    qualname: str,
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    """Localiza função, classe ou método (`Class.method`) na AST do módulo."""
    parts = [p for p in qualname.split(".") if p]
    if not parts:
        return None
    current_body: list[ast.stmt] = tree.body
    found: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None = None
    for idx, part in enumerate(parts):
        match = next(
            (
                node
                for node in current_body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == part
            ),
            None,
        )
        if match is None:
            return None
        found = match
        if idx < len(parts) - 1:
            if not isinstance(match, ast.ClassDef):
                return None
            current_body = match.body
    return found

def match_import_from_alias(
    tree: ast.Module,
    symbol_name: str,
) -> list[tuple[ast.ImportFrom, str]]:
    """Encontra declarações `from ... import ...` que expõem `symbol_name` no módulo."""
    matches: list[tuple[ast.ImportFrom, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            exported_name = alias.asname or alias.name
            if exported_name == symbol_name:
                matches.append((node, alias.name))
    return matches

def is_path_within_repo(candidate: Path, repo_root: Path) -> bool:
    """Garante que um caminho resolvido permanece dentro do diretório raiz do repo."""
    try:
        candidate.resolve().relative_to(repo_root)
    except ValueError:
        return False
    return True

def resolve_module_candidate_file(
    base_dir: Path,
    module_parts: list[str],
    repo_root: Path,
) -> Path | None:
    """Resolve `<base>/<parts>.py` ou `<base>/<parts>/__init__.py` dentro de `repo_root`."""
    target_base = base_dir.joinpath(*module_parts) if module_parts else base_dir
    for candidate in (target_base.with_suffix(".py"), target_base / "__init__.py"):
        if candidate.is_file() and is_path_within_repo(candidate, repo_root):
            return candidate
    return None

def resolve_import_from_module_path(
    repo_dir: Path,
    current_file: Path,
    import_node: ast.ImportFrom,
) -> Path | None:
    """Resolve o arquivo Python alvo de um `ast.ImportFrom` dentro de `repo_dir`."""
    repo_root = repo_dir.resolve()
    module_parts = import_node.module.split(".") if import_node.module else []
    if import_node.level > 0:
        anchor = current_file.resolve().parent
        for _ in range(import_node.level - 1):
            anchor = anchor.parent
        return resolve_module_candidate_file(anchor, module_parts, repo_root)
    if not module_parts:
        return None
    for base_dir in (repo_root / "src", repo_root):
        found = resolve_module_candidate_file(base_dir, module_parts, repo_root)
        if found is not None:
            return found
    return None

def resolve_single_reexport_target(
    import_node: ast.ImportFrom,
    orig_name: str,
    suffix: str,
    current_file: Path,
    repo_dir: Path,
    ast_cache: dict[Path, ast.Module | None],
    seen: set[tuple[Path, str]],
    max_depth: int,
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    """Inspeciona um único alvo `ImportFrom` em busca do símbolo (direto ou aninhado)."""
    target_file = resolve_import_from_module_path(repo_dir, current_file, import_node)
    if target_file is None:
        return None
    target_tree = load_ast_module_cached(target_file, ast_cache)
    if target_tree is None:
        return None
    mapped_qualname = f"{orig_name}.{suffix}" if suffix else orig_name
    direct = find_ast_symbol(target_tree, mapped_qualname)
    if direct is not None:
        return direct
    return find_reexported_ast_symbol(
        target_tree,
        mapped_qualname,
        target_file,
        repo_dir,
        ast_cache,
        visited=seen,
        max_depth=max_depth - 1,
    )

def find_reexported_ast_symbol(
    tree: ast.Module,
    qualname: str,
    current_file: Path,
    repo_dir: Path,
    ast_cache: dict[Path, ast.Module | None],
    visited: set[tuple[Path, str]] | None = None,
    max_depth: int = 5,
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    """Segue re-exports explícitos `ast.ImportFrom` protegendo contra ciclos."""
    parts = [part for part in qualname.split(".") if part]
    state_key = (current_file.resolve(), qualname)
    seen = visited if visited is not None else set()
    if max_depth <= 0 or not parts or state_key in seen:
        return None
    seen.add(state_key)

    top_name = parts[0]
    suffix = ".".join(parts[1:])
    for import_node, orig_name in match_import_from_alias(tree, top_name):
        found = resolve_single_reexport_target(
            import_node,
            orig_name,
            suffix,
            current_file,
            repo_dir,
            ast_cache,
            seen,
            max_depth,
        )
        if found is not None:
            return found
    return None

def resolve_ast_symbol(
    tree: ast.Module,
    qualname: str,
    current_file: Path,
    repo_dir: Path,
    ast_cache: dict[Path, ast.Module | None],
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None:
    """Resolve símbolo direto na AST ou via re-export explícito de fachada."""
    direct = find_ast_symbol(tree, qualname)
    if direct is not None:
        return direct
    return find_reexported_ast_symbol(tree, qualname, current_file, repo_dir, ast_cache)

def normalize_type_annotation(ann_text: str | None) -> str | None:
    """Normaliza anotações de tipo para comparação AST determinística."""
    if ann_text is None:
        return None
    cleaned = ann_text.strip()
    if not cleaned:
        return None
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s*\|\s*", " | ", cleaned)
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
    cleaned = re.sub(r"\[\s+", "[", cleaned)
    cleaned = re.sub(r"\s+\]", "]", cleaned)
    return cleaned

def format_arg_type(arg: ast.arg) -> str | None:
    """Extrai e normaliza a anotação de tipo de um argumento AST."""
    if arg.annotation is None:
        return None
    return normalize_type_annotation(ast.unparse(arg.annotation))

def extract_ast_arg_names(args: ast.arguments, drop_self: bool = False) -> list[str]:
    """Extrai nomes ordenados de parâmetros de uma função/método AST."""
    return [name for name, _ann in extract_ast_arg_specs(args, drop_self=drop_self)]

def extract_ast_arg_specs(
    args: ast.arguments, drop_self: bool = False
) -> list[tuple[str, str | None]]:
    """Extrai pares `(nome, tipo_normalizado)` de uma assinatura AST."""
    specs: list[tuple[str, str | None]] = [
        (arg.arg, format_arg_type(arg)) for arg in args.posonlyargs
    ]
    specs.extend((arg.arg, format_arg_type(arg)) for arg in args.args)
    if args.vararg is not None:
        specs.append((f"*{args.vararg.arg}", format_arg_type(args.vararg)))
    specs.extend((arg.arg, format_arg_type(arg)) for arg in args.kwonlyargs)
    if args.kwarg is not None:
        specs.append((f"**{args.kwarg.arg}", format_arg_type(args.kwarg)))
    if drop_self and specs and specs[0][0] in ("self", "cls"):
        return specs[1:]
    return specs

def extract_class_annotated_fields(
    cls_node: ast.ClassDef,
) -> list[tuple[str, str | None]]:
    """Extrai campos anotados de classes Pydantic/`@dataclass` sem `__init__`."""
    fields: list[tuple[str, str | None]] = []
    for item in cls_node.body:
        if not isinstance(item, ast.AnnAssign):
            continue
        if not isinstance(item.target, ast.Name):
            continue
        field_name = item.target.id
        if field_name == "model_config" or field_name.startswith("_"):
            continue
        ann_str = normalize_type_annotation(ast.unparse(item.annotation))
        if ann_str and ann_str.startswith("ClassVar"):
            continue
        fields.append((field_name, ann_str))
    return fields

def parse_expected_signature_specs(
    signature: str,
) -> tuple[list[tuple[str, str | None]], str | None] | None:
    """Parseia assinatura esperada retornando `(param_specs, return_annotation)`."""
    cleaned = signature.strip()
    if not cleaned:
        return None
    if not cleaned.startswith("("):
        cleaned = f"({cleaned})"
    try:
        stub_module = ast.parse(f"def signature_stub{cleaned}:\n    pass\n")
    except SyntaxError as exc:
        LOGGER.debug("Unable to parse expected contract signature %r: %s", cleaned, exc)
        return None
    func_node = stub_module.body[0]
    if not isinstance(func_node, ast.FunctionDef):
        return None
    param_specs = extract_ast_arg_specs(func_node.args, drop_self=False)
    ret_ann = (
        normalize_type_annotation(ast.unparse(func_node.returns))
        if func_node.returns is not None
        else None
    )
    return param_specs, ret_ann

def parse_expected_signature(signature: str) -> tuple[list[str], str | None] | None:
    """Parseia uma assinatura esperada `"(a: int) -> str"` via AST."""
    parsed = parse_expected_signature_specs(signature)
    if parsed is None:
        return None
    param_specs, ret_ann = parsed
    return [name for name, _ann in param_specs], ret_ann

def resolve_callable_for_class(
    cls_node: ast.ClassDef,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """Encontra o método `__init__` de uma classe AST, se declarado."""
    for item in cls_node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__":
            return item
    return None

def compare_param_types(
    expected_specs: list[tuple[str, str | None]],
    actual_specs: list[tuple[str, str | None]],
) -> list[str]:
    """Compara anotações de tipo quando ambos os lados declaram o tipo."""
    mismatches: list[str] = []
    for (exp_name, exp_type), (_act_name, act_type) in zip(
        expected_specs, actual_specs, strict=True
    ):
        if exp_type is not None and act_type is not None and exp_type != act_type:
            mismatches.append(
                f"tipo do parâmetro {exp_name!r} diverge "
                f"(esperado {exp_type!r}, encontrado {act_type!r})"
            )
    return mismatches

def extract_actual_symbol_specs(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    is_method: bool,
) -> tuple[list[tuple[str, str | None]], str | None] | None:
    """Extrai `(param_specs, retorno)` de função, método ou classe AST."""
    if not isinstance(node, ast.ClassDef):
        actual_specs = extract_ast_arg_specs(node.args, drop_self=is_method)
        actual_return = (
            normalize_type_annotation(ast.unparse(node.returns))
            if node.returns is not None
            else None
        )
        return actual_specs, actual_return

    target_fn = resolve_callable_for_class(node)
    if target_fn is None:
        field_specs = extract_class_annotated_fields(node)
        return (field_specs, None) if field_specs else None

    actual_specs = extract_ast_arg_specs(target_fn.args, drop_self=True)
    actual_return = (
        normalize_type_annotation(ast.unparse(target_fn.returns))
        if target_fn.returns is not None
        else None
    )
    return actual_specs, actual_return

def compare_symbol_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    expected_sig: str,
    is_method: bool,
) -> list[str]:
    """Compara parâmetros, tipos e retorno de um símbolo AST contra a assinatura esperada."""
    parsed_expected = parse_expected_signature_specs(expected_sig)
    if parsed_expected is None:
        return []
    expected_specs, expected_return = parsed_expected
    expected_params = [name for name, _ann in expected_specs]

    extracted = extract_actual_symbol_specs(node, is_method=is_method)
    if extracted is None:
        if isinstance(node, ast.ClassDef) and expected_params:
            return [f"classe {node.name} sem __init__ compatível com {expected_sig}"]
        return []

    actual_specs, actual_return = extracted
    actual_params = [name for name, _ann in actual_specs]
    mismatches: list[str] = []
    if actual_params != expected_params:
        mismatches.append(
            f"parâmetros divergem (esperado {expected_params}, encontrado {actual_params})"
        )
    else:
        mismatches.extend(compare_param_types(expected_specs, actual_specs))
    if expected_return is not None and actual_return != expected_return:
        mismatches.append(
            f"retorno diverge (esperado {expected_return!r}, encontrado {actual_return!r})"
        )
    return mismatches

def validate_single_ast_contract(
    contract: ContractSpec,
    repo_dir: Path,
    ast_cache: dict[Path, ast.Module | None],
) -> str | None:
    """Valida um único `ContractSpec` contra a AST real do repositório."""
    _, rel_path, qualname = parse_contract_symbol(contract.symbol)
    if not rel_path or not qualname:
        return f"Símbolo de contrato inválido: {contract.symbol}"

    target_file = repo_dir / rel_path
    tree = load_ast_module_cached(target_file, ast_cache)
    if tree is None:
        return f"Arquivo ausente ou AST inválida para contrato: {contract.symbol}"

    node = resolve_ast_symbol(tree, qualname, target_file, repo_dir, ast_cache)
    if node is None:
        return f"Símbolo ausente na AST: {contract.symbol}"

    is_method = "." in qualname
    mismatches = compare_symbol_signature(node, contract.signature, is_method=is_method)
    if mismatches:
        return f"Assinatura divergente em {contract.symbol}: {'; '.join(mismatches)}"
    return None
