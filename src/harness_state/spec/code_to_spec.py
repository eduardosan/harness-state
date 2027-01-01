"""Emenda governada Code → Spec a partir da AST real dos repositórios spokes."""

import ast
import subprocess
from pathlib import Path
from typing import Any

import yaml

from harness_state.capabilities import (
    load_all_capability_nodes,
    strip_wikilink,
)
from harness_state.contracts import (
    find_ast_symbol,
    load_ast_module_cached,
    match_import_from_alias,
    parse_contract_symbol,
    resolve_callable_for_class,
    resolve_import_from_module_path,
)
from harness_state.models import CapabilityNode
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift_for_files,
    collect_public_symbols_in_src,
    contract_relevant_for_repo,
    has_matching_repo_owner,
)
from harness_state.spec.lifecycle import (
    create_change_proposal,
    get_next_change_id,
    load_change_proposal,
)


def format_ast_arg(arg: ast.arg, drop_annotation: bool = False) -> str:
    """Formata um argumento AST preservando anotação de tipo quando presente."""
    if not drop_annotation and arg.annotation is not None:
        return f"{arg.arg}: {ast.unparse(arg.annotation)}"
    return arg.arg


def format_ast_default(default_expr: ast.expr | None) -> str:
    """Formata expressão de valor default AST para assinatura canônica."""
    if default_expr is None:
        return ""
    return f" = {ast.unparse(default_expr)}"


def format_positional_args(
    args_list: list[ast.arg],
    defaults_map: dict[int, ast.expr],
    offset: int,
    drop_first_self: bool,
) -> list[str]:
    """Formata lista de argumentos posicionais ou normais com seus defaults."""
    parts: list[str] = []
    for idx, arg in enumerate(args_list):
        if drop_first_self and idx == 0 and arg.arg in ("self", "cls"):
            continue
        default_expr = defaults_map.get(offset + idx)
        parts.append(f"{format_ast_arg(arg)}{format_ast_default(default_expr)}")
    return parts


def format_ast_signature(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    drop_self: bool = False,
) -> str:
    """Constrói assinatura Python canônica `"(a: int = 0) -> str"` a partir da AST."""
    arguments = func_node.args
    combined_pos = [*arguments.posonlyargs, *arguments.args]
    num_pos = len(combined_pos)
    num_defaults = len(arguments.defaults)
    defaults_map: dict[int, ast.expr] = {
        num_pos - num_defaults + idx: expr
        for idx, expr in enumerate(arguments.defaults)
    }

    parts = format_positional_args(
        arguments.posonlyargs,
        defaults_map,
        offset=0,
        drop_first_self=drop_self,
    )
    if arguments.posonlyargs:
        parts.append("/")
    parts.extend(
        format_positional_args(
            arguments.args,
            defaults_map,
            offset=len(arguments.posonlyargs),
            drop_first_self=drop_self and not arguments.posonlyargs,
        )
    )
    if arguments.vararg is not None:
        parts.append(f"*{format_ast_arg(arguments.vararg)}")
    elif arguments.kwonlyargs:
        parts.append("*")

    for idx, kw_arg in enumerate(arguments.kwonlyargs):
        kw_default = arguments.kw_defaults[idx]
        parts.append(f"{format_ast_arg(kw_arg)}{format_ast_default(kw_default)}")

    if arguments.kwarg is not None:
        parts.append(f"**{format_ast_arg(arguments.kwarg)}")

    params_str = ", ".join(parts)
    if func_node.returns is not None:
        return f"({params_str}) -> {ast.unparse(func_node.returns)}"
    return f"({params_str})"


def extract_ast_symbol_signature(file_path: Path, qualname: str) -> str | None:
    """Extrai a assinatura canônica real de uma função, método ou classe na AST.

    Args:
        file_path: Caminho do módulo Python.
        qualname: Nome qualificado (`fn`, `Cls` ou `Cls.method`).

    Returns:
        Assinatura formatada (ex.: `"(x: int) -> str"`) ou `None` se indisponível.
    """
    ast_cache: dict[Path, ast.Module | None] = {}
    tree = load_ast_module_cached(file_path, ast_cache)
    if tree is None:
        return None
    node = find_ast_symbol(tree, qualname)
    if node is None:
        return None
    if isinstance(node, ast.ClassDef):
        init_fn = resolve_callable_for_class(node)
        if init_fn is None:
            return "()"
        return format_ast_signature(init_fn, drop_self=True)
    return format_ast_signature(node, drop_self="." in qualname)


def format_moved_contract_symbol(
    repo_part: str | None,
    new_rel_path: str,
    qualname: str,
) -> str:
    """Monta identificador canônico `<repo>:<rel>::<qualname>` para símbolo movido."""
    if repo_part:
        return f"{repo_part}:{new_rel_path}::{qualname}"
    return f"{new_rel_path}::{qualname}"


def step_reexport_hop(
    repo_root: Path,
    current_file: Path,
    current_qualname: str,
    ast_cache: dict[Path, ast.Module | None],
) -> tuple[Path, str] | None:
    """Avança um salto de re-export `ast.ImportFrom` retornando `(target_file, mapped_qualname)`."""
    tree = load_ast_module_cached(current_file, ast_cache)
    if tree is None:
        return None
    top_name, sep, suffix = current_qualname.partition(".")
    matches = match_import_from_alias(tree, top_name)
    if not matches:
        return None
    import_node, orig_name = matches[0]
    target_file = resolve_import_from_module_path(repo_root, current_file, import_node)
    if target_file is None:
        return None
    mapped_qualname = f"{orig_name}.{suffix}" if sep else orig_name
    return target_file.resolve(), mapped_qualname


def follow_reexport_to_defining_path(
    repo_dir: Path,
    rel_path: str,
    qualname: str,
    ast_cache: dict[Path, ast.Module | None],
    max_depth: int = 5,
) -> tuple[str, str] | None:
    """Segue re-exports explícitos `ast.ImportFrom` até o módulo definidor real."""
    if not qualname.strip("."):
        return None
    repo_root = repo_dir.resolve()
    current_file = (repo_root / rel_path).resolve()
    current_qualname = qualname
    visited: set[tuple[Path, str]] = set()
    for _ in range(max_depth):
        state = (current_file, current_qualname)
        if state in visited:
            return None
        visited.add(state)
        hop = step_reexport_hop(repo_root, current_file, current_qualname, ast_cache)
        if hop is None:
            return None
        current_file, current_qualname = hop
        sig = extract_ast_symbol_signature(current_file, current_qualname)
        if sig is not None:
            return current_file.relative_to(repo_root).as_posix(), sig
    return None


def find_moved_symbol_in_repo(
    repo_dir: Path,
    old_rel_path: str,
    qualname: str,
) -> tuple[str, str] | None:
    """Localiza novo `(rel_path, signature)` quando um símbolo contratado mudou de módulo."""
    ast_cache: dict[Path, ast.Module | None] = {}
    reexported = follow_reexport_to_defining_path(
        repo_dir, old_rel_path, qualname, ast_cache
    )
    if reexported is not None:
        return reexported

    top_name = qualname.split(".", 1)[0]
    candidates: list[tuple[str, str]] = []
    for candidate_rel, symbol_name in collect_public_symbols_in_src(repo_dir):
        if symbol_name != top_name or candidate_rel == old_rel_path:
            continue
        sig = extract_ast_symbol_signature(repo_dir / candidate_rel, qualname)
        if sig is not None:
            candidates.append((candidate_rel, sig))
    if len(candidates) == 1:
        return candidates[0]
    return None


def build_single_contract_amendment(
    repo_dir: Path,
    cap_id: str,
    contract_symbol: str,
    contract_signature: str,
    normalized_filter: set[str] | None,
    contract_is_relevant: bool,
) -> dict[str, str] | None:
    """Constrói uma emenda `CONTRACT_DRIFT` ou `CONTRACT_MOVED` para um contrato."""
    repo_part, rel_path, qualname = parse_contract_symbol(contract_symbol)
    norm_rel = rel_path.replace("\\", "/").lstrip("./")
    if normalized_filter is not None and norm_rel not in normalized_filter:
        return None
    if not contract_is_relevant:
        return None
    actual_sig = extract_ast_symbol_signature(repo_dir / rel_path, qualname)
    if actual_sig is None:
        moved = find_moved_symbol_in_repo(repo_dir, norm_rel, qualname)
        if moved is None:
            return None
        new_rel_path, moved_sig = moved
        return {
            "kind": "CONTRACT_MOVED",
            "capability_id": cap_id,
            "symbol": format_moved_contract_symbol(repo_part, new_rel_path, qualname),
            "old_symbol": contract_symbol,
            "old_signature": contract_signature,
            "new_signature": moved_sig,
            "file_path": new_rel_path,
        }
    if actual_sig == contract_signature.strip():
        return None
    return {
        "kind": "CONTRACT_DRIFT",
        "capability_id": cap_id,
        "symbol": contract_symbol,
        "old_signature": contract_signature,
        "new_signature": actual_sig,
        "file_path": norm_rel,
    }


def collect_contract_drift_amendments(
    repo_dir: Path,
    capabilities: list[CapabilityNode],
    changed_files: list[str] | None,
) -> list[dict[str, str]]:
    """Extrai emendas reais para contratos existentes que divergiram ou mudaram de módulo."""
    normalized_filter = (
        {item.replace("\\", "/").lstrip("./") for item in changed_files}
        if changed_files is not None
        else None
    )
    strict_match = has_matching_repo_owner(capabilities, repo_dir)
    amendments: list[dict[str, str]] = []
    for cap in capabilities:
        for contract in cap.contracts:
            amendment = build_single_contract_amendment(
                repo_dir=repo_dir,
                cap_id=cap.capability_id,
                contract_symbol=contract.symbol,
                contract_signature=contract.signature,
                normalized_filter=normalized_filter,
                contract_is_relevant=contract_relevant_for_repo(
                    contract, repo_dir, strict_match
                ),
            )
            if amendment is not None:
                amendments.append(amendment)
    return amendments


def parse_unowned_entry(entry: str) -> tuple[str, str]:
    """Extrai `(rel_path, symbol_name)` de uma mensagem `UNOWNED_CODE`."""
    cleaned = entry.removeprefix("UNOWNED_CODE:").strip()
    token = cleaned.split(" ", 1)[0]
    if "::" not in token:
        return token, ""
    rel_path, symbol = token.split("::", 1)
    return rel_path.strip(), symbol.strip()


def build_code_to_spec_amendments(
    repo_dir: Path,
    capabilities: list[CapabilityNode],
    changed_files: list[str] | None = None,
) -> list[dict[str, str]]:
    """Detecta `CONTRACT_DRIFT` e `UNOWNED_CODE` produzindo emendas AST estruturadas.

    Args:
        repo_dir: Diretório raiz do repositório spoke.
        capabilities: Living Capabilities carregadas do spec-hub.
        changed_files: Lista opcional de caminhos relativos POSIX para modo *boy scout*.

    Returns:
        Lista de dicionários `{kind, capability_id, symbol, old_signature, new_signature, file_path}`.
    """
    amendments = collect_contract_drift_amendments(repo_dir, capabilities, changed_files)
    drift_report = check_spec_code_drift_for_files(
        repo_dir,
        capabilities,
        changed_files=changed_files,
        active_change=None,
    )
    for raw_unowned in drift_report.unowned_symbols:
        rel_path, symbol = parse_unowned_entry(raw_unowned)
        if not rel_path or not symbol:
            continue
        actual_sig = extract_ast_symbol_signature(repo_dir / rel_path, symbol) or "()"
        amendments.append(
            {
                "kind": "UNOWNED_CODE",
                "capability_id": "",
                "symbol": f"{repo_dir.name}:{rel_path}::{symbol}",
                "old_signature": "",
                "new_signature": actual_sig,
                "file_path": rel_path,
            }
        )
    return amendments


def ensure_spec_hub_amendment_branch(spec_hub_dir: Path, change_id: str) -> str:
    """Cria/seleciona branch `change/<id-lower>` no spec-hub sem tocar em `main`."""
    branch_name = f"change/{change_id.lower()}"
    if not (spec_hub_dir / ".git").exists():
        return ""
    proc = subprocess.run(
        ["git", "checkout", "-B", branch_name],
        cwd=spec_hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return ""
    return branch_name


def render_amendment_markdown_section(amendments: list[dict[str, str]]) -> str:
    """Serializa emendas AST como seção Markdown com bloco YAML estruturado."""
    if not amendments:
        return (
            "\n## Emenda AST (Code → Spec)\n\n"
            "Nenhuma divergência de contrato ou símbolo órfão detectada.\n"
        )
    yaml_payload = yaml.safe_dump(
        {"contracts": amendments}, sort_keys=False, allow_unicode=True
    ).strip()
    return (
        "\n## Emenda AST (Code → Spec)\n\n"
        "```yaml\n"
        f"{yaml_payload}\n"
        "```\n"
    )


def resolve_amendment_capability(
    explicit_capability: str | None,
    amendments: list[dict[str, str]],
    capabilities: list[CapabilityNode],
) -> str:
    """Determina a capability alvo para a emenda Code → Spec."""
    if explicit_capability and strip_wikilink(explicit_capability):
        return strip_wikilink(explicit_capability)
    for item in amendments:
        if item.get("capability_id"):
            return item["capability_id"]
    if capabilities:
        return capabilities[0].capability_id
    return "unassigned"


def sync_code_to_spec(
    repo_dir: Path,
    spec_hub_dir: Path,
    capability_id: str | None = None,
    summary: str = "",
    change_path: Path | None = None,
    changed_files: list[str] | None = None,
    req_ids: list[str] | None = None,
    create_branch: bool = False,
) -> dict[str, Any]:
    """Gera ou atualiza um Change Proposal com emendas reais extraídas da AST.

    Args:
        repo_dir: Diretório raiz do repositório spoke.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        capability_id: Capability principal opcional (auto-inferida se omitida).
        summary: Resumo textual da emenda.
        change_path: Change Proposal existente opcional para anexar a emenda.
        changed_files: Escopo opcional de arquivos alterados (*boy scout*).
        req_ids: Lista opcional de `REQ-IDs` vinculados.
        create_branch: Quando True e o hub é Git, cria/usa `change/<change_id>`.

    Returns:
        Dicionário `{change_path, change_id, delta_action, amendments, branch}`.
    """
    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    amendments = build_code_to_spec_amendments(
        repo_dir, capabilities, changed_files=changed_files
    )
    section_md = render_amendment_markdown_section(amendments)

    if change_path is not None and change_path.is_file():
        proposal = load_change_proposal(change_path)
        branch = (
            ensure_spec_hub_amendment_branch(spec_hub_dir, proposal.change_id)
            if create_branch
            else ""
        )
        existing_text = change_path.read_text(encoding="utf-8").rstrip()
        change_path.write_text(f"{existing_text}\n{section_md}", encoding="utf-8")
        return {
            "change_path": str(change_path),
            "change_id": proposal.change_id,
            "delta_action": "AMEND_SPEC",
            "amendments": amendments,
            "branch": branch,
        }

    resolved_cap = resolve_amendment_capability(
        capability_id, amendments, capabilities
    )
    resolved_summary = (
        summary.strip()
        or f"Emenda AST Code → Spec em {repo_dir.name} ({len(amendments)} item(ns))"
    )
    planned_id = get_next_change_id(spec_hub_dir, change_type="feature")
    branch = (
        ensure_spec_hub_amendment_branch(spec_hub_dir, planned_id)
        if create_branch
        else ""
    )
    created_path = create_change_proposal(
        title=resolved_summary,
        primary_capability=resolved_cap,
        spec_hub_dir=spec_hub_dir,
        intent=resolved_summary,
        delta_action="AMEND_SPEC",
        target_req_ids=req_ids or [],
        change_id=planned_id,
    )
    proposal = load_change_proposal(created_path)
    current_text = created_path.read_text(encoding="utf-8").rstrip()
    created_path.write_text(f"{current_text}\n{section_md}", encoding="utf-8")
    return {
        "change_path": str(created_path),
        "change_id": proposal.change_id,
        "delta_action": "AMEND_SPEC",
        "amendments": amendments,
        "branch": branch,
    }
