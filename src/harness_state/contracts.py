"""Módulo de validação de contratos OpenAPI e verificação cruzada multi-repo."""

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness_state.models import ContractSpec


@dataclass
class ContractValidationResult:
    """Resultado estruturado da validação de contratos."""

    valid: bool = True
    errors: list[str] = field(default_factory=list)
    endpoints: list[str] = field(default_factory=list)
    schemas: list[str] = field(default_factory=list)


HTTP_METHODS = ("get", "post", "put", "delete", "patch")


def validate_openapi_info(info: object, errors: list[str]) -> None:
    """Valida a seção 'info' de uma especificação OpenAPI.

    Args:
        info: Objeto correspondente à chave 'info'.
        errors: Lista mutável onde erros encontrados são registrados.
    """
    if not isinstance(info, dict):
        errors.append("Seção 'info' ausente ou inválida.")
        return
    if not info.get("title"):
        errors.append("Campo 'info.title' obrigatório ausente.")
    if not info.get("version"):
        errors.append("Campo 'info.version' obrigatório ausente.")


def validate_endpoint_methods(
    endpoint_path: str,
    endpoint_obj: dict[object, object],
    errors: list[str],
) -> None:
    """Valida os métodos HTTP declarados em um endpoint OpenAPI.

    Args:
        endpoint_path: Caminho do endpoint (ex: '/items').
        endpoint_obj: Dicionário de métodos do endpoint.
        errors: Lista mutável onde erros encontrados são adicionados.
    """
    for method, method_obj in endpoint_obj.items():
        if str(method).lower() not in HTTP_METHODS:
            continue
        if isinstance(method_obj, dict) and "responses" not in method_obj:
            errors.append(
                f"Método {str(method).upper()} em {endpoint_path} "
                "não possui 'responses'."
            )


def validate_openapi_paths(paths: object, errors: list[str]) -> list[str]:
    """Valida a seção 'paths' de uma especificação OpenAPI e extrai os endpoints.

    Args:
        paths: Objeto correspondente à chave 'paths'.
        errors: Lista mutável onde erros encontrados são registrados.

    Returns:
        Lista de endpoints encontrados.
    """
    if paths is None:
        return []
    if not isinstance(paths, dict):
        errors.append("Seção 'paths' deve ser um dicionário.")
        return []

    endpoints: list[str] = []
    for endpoint_path, endpoint_obj in paths.items():
        path_str = str(endpoint_path)
        endpoints.append(path_str)
        if not isinstance(endpoint_obj, dict):
            continue
        validate_endpoint_methods(path_str, endpoint_obj, errors)
    return endpoints


def extract_openapi_schemas(components: object) -> list[str]:
    """Extrai a lista de nomes de schemas da seção 'components'.

    Args:
        components: Objeto correspondente à chave 'components'.

    Returns:
        Lista de nomes de schemas declarados.
    """
    if not isinstance(components, dict):
        return []
    schema_dict = components.get("schemas")
    if not isinstance(schema_dict, dict):
        return []
    return list(schema_dict.keys())


def validate_openapi_spec(spec_input: str | Path) -> ContractValidationResult:
    """Valida um arquivo ou string contendo especificação OpenAPI 3.x.

    Args:
        spec_input: Caminho do arquivo ou string contendo o YAML/JSON OpenAPI.

    Returns:
        Instância de ContractValidationResult indicando conformidade.
    """
    if isinstance(spec_input, Path):
        if not spec_input.is_file():
            return ContractValidationResult(
                valid=False,
                errors=[f"Arquivo de contrato não encontrado: {spec_input}"],
            )
        raw_text = spec_input.read_text(encoding="utf-8")
    else:
        raw_text = str(spec_input)

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        return ContractValidationResult(
            valid=False,
            errors=[f"Erro de sintaxe YAML/JSON: {exc}"],
        )

    if not isinstance(data, dict):
        return ContractValidationResult(
            valid=False,
            errors=["Especificação OpenAPI deve ser um dicionário/objeto raiz."],
        )

    errors: list[str] = []
    openapi_version = data.get("openapi")
    if not openapi_version or not str(openapi_version).startswith("3."):
        errors.append("Versão 'openapi' 3.x obrigatória não encontrada.")

    validate_openapi_info(data.get("info"), errors)
    endpoints = validate_openapi_paths(data.get("paths"), errors)
    schemas = extract_openapi_schemas(data.get("components"))

    return ContractValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        endpoints=endpoints,
        schemas=schemas,
    )


def extract_openapi_blocks(markdown_text: str) -> list[str]:
    """Extrai blocos de código com schemas OpenAPI de um documento Markdown.

    Args:
        markdown_text: Texto completo do documento Markdown.

    Returns:
        Lista de strings, cada uma contendo um bloco OpenAPI identificado.
    """
    pattern = re.compile(
        r"```(?:ya?ml|json)?\s*\n(openapi:\s*['\"]?3\..*?)```", re.DOTALL
    )
    blocks: list[str] = []
    for match in pattern.finditer(markdown_text):
        blocks.append(match.group(1))
    return blocks


def cross_validate_spec_contracts(
    markdown_spec: str, code_diffs: str
) -> ContractValidationResult:
    """Executa a validação cruzada de contratos a partir da spec e dos diffs.

    Args:
        markdown_spec: Conteúdo da especificação original.
        code_diffs: Diffs unificados dos repositórios spokes envolvidos.

    Returns:
        Instância consolidada de ContractValidationResult.
    """
    blocks = extract_openapi_blocks(markdown_spec)
    if not blocks:
        return ContractValidationResult(valid=True)

    all_errors: list[str] = []
    all_endpoints: list[str] = []
    all_schemas: list[str] = []

    for block in blocks:
        res = validate_openapi_spec(block)
        if not res.valid:
            all_errors.extend(res.errors)
        all_endpoints.extend(res.endpoints)
        all_schemas.extend(res.schemas)

    return ContractValidationResult(
        valid=len(all_errors) == 0,
        errors=all_errors,
        endpoints=sorted(set(all_endpoints)),
        schemas=sorted(set(all_schemas)),
    )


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
    except (OSError, SyntaxError):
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


def extract_ast_arg_names(args: ast.arguments, drop_self: bool = False) -> list[str]:
    """Extrai nomes ordenados de parâmetros de uma função/método AST."""
    return [name for name, _ann in extract_ast_arg_specs(args, drop_self=drop_self)]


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
    except SyntaxError:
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

    node = find_ast_symbol(tree, qualname)
    if node is None:
        return f"Símbolo ausente na AST: {contract.symbol}"

    is_method = "." in qualname
    mismatches = compare_symbol_signature(node, contract.signature, is_method=is_method)
    if mismatches:
        return f"Assinatura divergente em {contract.symbol}: {'; '.join(mismatches)}"
    return None


def verify_contracts_against_ast(
    contracts: list[ContractSpec],
    repo_dir: Path,
) -> ContractValidationResult:
    """Valida uma lista de contratos públicos contra a AST real do repositório.

    Args:
        contracts: Lista de `ContractSpec` declarados nas Living Capabilities.
        repo_dir: Diretório raiz do repositório alvo.

    Returns:
        `ContractValidationResult` com `valid`, `errors` e `schemas` verificados.
    """
    errors: list[str] = []
    verified: list[str] = []
    ast_cache: dict[Path, ast.Module | None] = {}
    for contract in contracts:
        err = validate_single_ast_contract(contract, repo_dir, ast_cache)
        if err is not None:
            errors.append(err)
        else:
            verified.append(contract.symbol)
    return ContractValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        schemas=verified,
    )


def run_contracts_cli() -> None:
    """CLI para validação de contratos a partir de arquivos."""
    parser = argparse.ArgumentParser(
        description="Validador de Contratos OpenAPI e Cross-Repo SDD"
    )
    parser.add_argument(
        "--spec",
        required=True,
        help="Caminho do arquivo Markdown da spec",
    )
    parser.add_argument(
        "--diffs",
        default=None,
        help="Caminho do arquivo de diffs consolidado",
    )
    parser.add_argument(
        "--out-file",
        default=None,
        help="Caminho para gravação do JSON de resultado",
    )
    args = parser.parse_args()

    spec_path = Path(args.spec)
    if not spec_path.is_file():
        print(f"Erro: Arquivo {spec_path} não encontrado.", file=sys.stderr)
        sys.exit(1)

    spec_content = spec_path.read_text(encoding="utf-8")
    diffs_content = ""
    if args.diffs and Path(args.diffs).is_file():
        diffs_content = Path(args.diffs).read_text(encoding="utf-8")

    result = cross_validate_spec_contracts(spec_content, diffs_content)

    payload = {
        "valid": result.valid,
        "errors": result.errors,
        "endpoints": result.endpoints,
        "schemas": result.schemas,
    }

    if args.out_file:
        Path(args.out_file).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(json.dumps(payload, indent=2))
    if not result.valid:
        sys.exit(1)


if __name__ == "__main__":
    run_contracts_cli()
