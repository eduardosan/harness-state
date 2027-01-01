"""Consolidação de Living Capabilities e aplicação de emendas AST no fechamento de mudanças."""

import re
from pathlib import Path
from typing import Any

import yaml

from harness_state.capabilities import strip_wikilink
from harness_state.models import ChangeProposal
from harness_state.spec.proposals import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)

__all__ = [
    "AST_AMENDMENT_BLOCK_RE",
    "apply_ast_amendments_to_capability",
    "apply_consolidation_to_affected_capabilities",
    "extract_ast_amendments_from_markdown",
    "group_ast_amendments_by_capability",
    "materialize_added_requirement_file",
    "replace_moved_capability_contract",
    "update_capability_file_on_consolidation",
    "update_requirement_contracts_for_moved_symbols",
    "update_requirement_file_on_consolidation",
    "upsert_capability_code_owner",
    "upsert_capability_contract",
]


AST_AMENDMENT_BLOCK_RE = re.compile(
    r"##\s+Emenda AST \(Code\s*→\s*Spec\).*?```ya?ml\s*\n(.*?)```",
    re.DOTALL,
)

def update_capability_file_on_consolidation(
    cap_file: Path,
    req_ids: list[str],
) -> bool:
    """Atualiza status e vínculos de requisitos de uma Living Capability na consolidação."""
    if not cap_file.is_file():
        return False
    frontmatter, body = extract_yaml_frontmatter(cap_file.read_text(encoding="utf-8"))
    if not frontmatter:
        return False
    frontmatter["status"] = "active"
    raw_reqs = frontmatter.get("requirements", [])
    existing_reqs = (
        [strip_wikilink(str(r)) for r in raw_reqs if str(r).strip()]
        if isinstance(raw_reqs, list)
        else []
    )
    merged = list(dict.fromkeys([*existing_reqs, *req_ids]))
    frontmatter["requirements"] = [f"[[{req}]]" for req in merged]
    cap_file.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
    return True

def update_requirement_file_on_consolidation(
    req_file: Path,
    change_stem: str,
) -> bool:
    """Promove status de `REQ-*.md` para `active` e registra `last_change`."""
    if not req_file.is_file():
        return False
    frontmatter, body = extract_yaml_frontmatter(req_file.read_text(encoding="utf-8"))
    if not frontmatter:
        return False
    if frontmatter.get("status") == "planned":
        frontmatter["status"] = "active"
    frontmatter["last_change"] = f"[[{change_stem}]]"
    req_file.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
    return True

def materialize_added_requirement_file(
    req_file: Path,
    req_id: str,
    capability_id: str,
    cap_file: Path,
) -> bool:
    """Materializa o arquivo `REQ-*.md` de um requisito adicionado (`ADD_REQ`).

    Args:
        req_file: Caminho destino do requisito na capability consolidada.
        req_id: Identificador do requisito (ex.: `REQ-LC-99`).
        capability_id: Capability proprietária do requisito.
        cap_file: Arquivo da Living Capability, fonte do `phase` herdado.

    Returns:
        True quando o arquivo foi criado; False quando já existia ou a
        capability consolidada ainda não existe.
    """
    if req_file.is_file() or not cap_file.is_file():
        return False
    cap_frontmatter, _ = extract_yaml_frontmatter(cap_file.read_text(encoding="utf-8"))
    raw_phase = cap_frontmatter.get("phase", 1)
    phase = raw_phase if isinstance(raw_phase, int) else 1
    frontmatter: dict[str, Any] = {
        "type": "requirement",
        "req_id": req_id,
        "capability": f"[[{strip_wikilink(capability_id)}]]",
        "phase": phase,
        "status": "planned",
        "contracts": [],
        "test_refs": [],
    }
    req_file.parent.mkdir(parents=True, exist_ok=True)
    req_file.write_text(
        render_markdown_with_frontmatter(frontmatter, f"# {req_id}\n"),
        encoding="utf-8",
    )
    return True

def extract_ast_amendments_from_markdown(body: str) -> list[dict[str, str]]:
    """Extrai emendas AST estruturadas (`contracts`) da seção `## Emenda AST (Code → Spec)`."""
    amendments: list[dict[str, str]] = []
    for match in AST_AMENDMENT_BLOCK_RE.finditer(body):
        try:
            parsed = yaml.safe_load(match.group(1))
        except yaml.YAMLError:
            continue
        if not isinstance(parsed, dict):
            continue
        raw_contracts = parsed.get("contracts", [])
        if not isinstance(raw_contracts, list):
            continue
        for item in raw_contracts:
            if isinstance(item, dict) and item.get("symbol") and item.get("new_signature"):
                amendments.append({str(k): str(v) for k, v in item.items()})
    return amendments

def upsert_capability_contract(
    contracts: list[dict[str, Any]],
    symbol: str,
    new_signature: str,
) -> bool:
    """Atualiza assinatura de contrato existente ou insere novo contrato."""
    for entry in contracts:
        if isinstance(entry, dict) and str(entry.get("symbol", "")).strip() == symbol:
            if str(entry.get("signature", "")).strip() == new_signature:
                return False
            entry["signature"] = new_signature
            return True
    contracts.append({"symbol": symbol, "signature": new_signature})
    return True

def upsert_capability_code_owner(
    code_owners: list[dict[str, Any]],
    symbol: str,
    file_path: str,
) -> bool:
    """Garante registro de `code_owners` para símbolos oriundos de `UNOWNED_CODE`."""
    if "::" not in symbol:
        return False
    target_part, qualname = symbol.split("::", 1)
    repo_part = target_part.split(":", 1)[0].strip() if ":" in target_part else ""
    top_symbol = qualname.split(".", 1)[0].strip()
    norm_path = file_path.replace("\\", "/").lstrip("./").strip()
    if not norm_path or not top_symbol:
        return False

    for owner in code_owners:
        if not isinstance(owner, dict):
            continue
        owner_path = str(owner.get("path", "")).replace("\\", "/").lstrip("./").strip()
        if owner_path != norm_path:
            continue
        symbols = owner.setdefault("symbols", [])
        if isinstance(symbols, list) and top_symbol not in symbols:
            symbols.append(top_symbol)
            return True
        return False

    code_owners.append(
        {"repo": repo_part, "path": norm_path, "symbols": [top_symbol]}
    )
    return True

def replace_moved_capability_contract(
    contracts: list[dict[str, Any]],
    old_symbol: str,
    new_symbol: str,
    new_signature: str,
) -> bool:
    """Substitui in-place um contrato renomeado/movido evitando entradas duplicadas."""
    old_index = next(
        (
            idx
            for idx, entry in enumerate(contracts)
            if isinstance(entry, dict)
            and str(entry.get("symbol", "")).strip() == old_symbol
        ),
        None,
    )
    new_index = next(
        (
            idx
            for idx, entry in enumerate(contracts)
            if isinstance(entry, dict)
            and str(entry.get("symbol", "")).strip() == new_symbol
        ),
        None,
    )
    if old_index is None:
        return upsert_capability_contract(contracts, new_symbol, new_signature)
    if new_index is not None and new_index != old_index:
        contracts.pop(old_index)
        target_idx = new_index - 1 if old_index < new_index else new_index
        contracts[target_idx]["signature"] = new_signature
        return True
    contracts[old_index]["symbol"] = new_symbol
    contracts[old_index]["signature"] = new_signature
    return True

def rewrite_contract_symbol_list(
    raw_contracts: list[Any],
    moved_map: dict[str, str],
) -> tuple[list[str], bool]:
    """Substitui símbolos movidos em uma lista `contracts:` preservando ordem e unicidade."""
    rewritten: list[str] = []
    changed = False
    for item in raw_contracts:
        symbol_str = str(item).strip()
        replacement = moved_map.get(symbol_str, symbol_str)
        if replacement != symbol_str:
            changed = True
        if replacement and replacement not in rewritten:
            rewritten.append(replacement)
    return rewritten, changed

def update_requirement_contracts_for_moved_symbols(
    cap_dir: Path,
    moved_map: dict[str, str],
) -> list[Path]:
    """Propaga renomeação de símbolos de contratos movidos para os `REQ-*.md`."""
    if not moved_map or not cap_dir.is_dir():
        return []
    updated_files: list[Path] = []
    for req_file in sorted(cap_dir.glob("REQ-*.md")):
        frontmatter, body = extract_yaml_frontmatter(
            req_file.read_text(encoding="utf-8")
        )
        raw_contracts = frontmatter.get("contracts")
        if not isinstance(raw_contracts, list):
            continue
        rewritten, changed = rewrite_contract_symbol_list(raw_contracts, moved_map)
        if not changed:
            continue
        frontmatter["contracts"] = rewritten
        req_file.write_text(
            render_markdown_with_frontmatter(frontmatter, body),
            encoding="utf-8",
        )
        updated_files.append(req_file)
    return updated_files

def apply_single_amendment_item(
    contracts: list[dict[str, Any]],
    code_owners: list[dict[str, Any]],
    item: dict[str, str],
    moved_map: dict[str, str],
) -> bool:
    """Aplica uma única emenda AST nas coleções `contracts` e `code_owners`."""
    symbol = item.get("symbol", "").strip()
    old_symbol = item.get("old_symbol", "").strip()
    new_sig = item.get("new_signature", "").strip()
    modified = False
    if old_symbol and symbol and old_symbol != symbol and new_sig:
        modified = replace_moved_capability_contract(
            contracts, old_symbol, symbol, new_sig
        )
        moved_map[old_symbol] = symbol
    elif symbol and new_sig:
        modified = upsert_capability_contract(contracts, symbol, new_sig)
    if item.get("kind") == "UNOWNED_CODE":
        file_path = item.get("file_path", "").strip()
        if upsert_capability_code_owner(code_owners, symbol, file_path):
            modified = True
    return modified

def apply_ast_amendments_to_capability(
    cap_file: Path,
    amendments: list[dict[str, str]],
) -> bool:
    """Aplica emendas AST (`CONTRACT_DRIFT`, `CONTRACT_MOVED` e `UNOWNED_CODE`) na capability."""
    if not amendments or not cap_file.is_file():
        return False
    frontmatter, body = extract_yaml_frontmatter(cap_file.read_text(encoding="utf-8"))
    if not frontmatter:
        return False

    contracts = frontmatter.setdefault("contracts", [])
    code_owners = frontmatter.setdefault("code_owners", [])
    if not isinstance(contracts, list) or not isinstance(code_owners, list):
        return False

    modified = False
    moved_map: dict[str, str] = {}
    for item in amendments:
        if apply_single_amendment_item(contracts, code_owners, item, moved_map):
            modified = True

    if modified:
        cap_file.write_text(
            render_markdown_with_frontmatter(frontmatter, body),
            encoding="utf-8",
        )
    req_updates = update_requirement_contracts_for_moved_symbols(
        cap_file.parent, moved_map
    )
    return modified or bool(req_updates)

def group_ast_amendments_by_capability(
    body: str,
    primary_capability: str,
) -> dict[str, list[dict[str, str]]]:
    """Agrupa emendas AST do corpo do Change Proposal por `capability_id`."""
    grouped: dict[str, list[dict[str, str]]] = {}
    for item in extract_ast_amendments_from_markdown(body):
        target_cap = strip_wikilink(item.get("capability_id") or "") or primary_capability
        if target_cap:
            grouped.setdefault(target_cap, []).append(item)
    return grouped

def apply_consolidation_to_affected_capabilities(
    proposal: ChangeProposal,
    spec_hub_dir: Path,
    change_stem: str,
    amendments_by_cap: dict[str, list[dict[str, str]]],
) -> list[Path]:
    """Atualiza capabilities afetadas, requisitos e emendas AST no spec-hub."""
    updated_paths: list[Path] = []
    for affected in proposal.affected_capabilities:
        cap_dir = spec_hub_dir / "capabilities" / affected.capability
        cap_file = cap_dir / f"{affected.capability}.md"
        if update_capability_file_on_consolidation(cap_file, affected.requirements):
            updated_paths.append(cap_file)
        cap_amendments = amendments_by_cap.pop(affected.capability, [])
        if (
            cap_amendments
            and apply_ast_amendments_to_capability(cap_file, cap_amendments)
            and cap_file not in updated_paths
        ):
            updated_paths.append(cap_file)
        for req_id in affected.requirements:
            req_file = cap_dir / f"{req_id}.md"
            created = materialize_added_requirement_file(
                req_file, req_id, affected.capability, cap_file
            )
            updated = update_requirement_file_on_consolidation(req_file, change_stem)
            if created or updated:
                updated_paths.append(req_file)

    for extra_cap, cap_amendments in amendments_by_cap.items():
        cap_file = spec_hub_dir / "capabilities" / extra_cap / f"{extra_cap}.md"
        if apply_ast_amendments_to_capability(cap_file, cap_amendments):
            updated_paths.append(cap_file)
    return updated_paths
