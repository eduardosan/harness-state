"""Extrator e Inspetor de Capacidades de Negócio para Spec-Driven Development (SDD)."""

from pathlib import Path
from typing import Any

import yaml

from harness_state.capability_inspector import (
    BusinessCapability,
    CapabilityExtractor,
    CapabilityModel,
    DomainInspector,
    build_capabilities_cli_parser,
    load_all_capabilities,
    load_business_capability,
    main,
    print_map_all_report,
    save_business_capability,
)
from harness_state.capability_manifest import (
    WIKILINK_REGEX,
    ManifestConfig,
    ProductModel,
    RepoMetadata,
    extract_markdown_frontmatter,
    find_restricted_repos_in_manifest,
    find_restricted_wave_repos,
    is_restricted_repo,
    load_all_products,
    load_manifest,
    load_product,
    load_product_markdown,
    repo_matches_target,
    strip_wikilink,
)
from harness_state.models import (
    CapabilityNode,
    CodeOwnerRef,
    ContractSpec,
    RequirementSpec,
)

__all__ = [
    "WIKILINK_REGEX",
    "BusinessCapability",
    "CapabilityExtractor",
    "CapabilityModel",
    "DomainInspector",
    "ManifestConfig",
    "ProductModel",
    "RepoMetadata",
    "build_capabilities_cli_parser",
    "build_catalog",
    "code_owner_matches",
    "extract_markdown_frontmatter",
    "find_restricted_repos_in_manifest",
    "find_restricted_wave_repos",
    "generate_obsidian_base",
    "is_restricted_repo",
    "load_all_capabilities",
    "load_all_capability_nodes",
    "load_all_products",
    "load_all_requirements",
    "load_business_capability",
    "load_capability_markdown",
    "load_manifest",
    "load_product",
    "load_product_markdown",
    "load_requirement_markdown",
    "main",
    "parse_code_owners",
    "parse_contracts",
    "print_map_all_report",
    "repo_matches_target",
    "repo_names_match",
    "resolve_code_owner",
    "save_business_capability",
    "strip_wikilink",
]

DASHBOARD_BASE_TEMPLATE = """filters:
  and:
    - 'file.ext == "md"'
    - not:
        - 'file.inFolder("specs/archive")'

formulas:
  health_badge: 'if(drift, "⚠️ Drift", if(status == "verified", "✅ Verified", if(status == "active", "🟢 Active", if(status == "planned", "🔵 Planned", "📝 Draft"))))'
  hotspot_badge: 'if(capability_hotspot, "🔥 Hotspot", "—")'
  coverage_badge: 'if(test_refs, test_refs.length.toString() + " tests", "0 tests")'

properties:
  note.capability_id:
    displayName: Capability
  note.req_id:
    displayName: REQ-ID
  note.capability:
    displayName: Parent Capability
  note.change_id:
    displayName: Change ID
  note.change_type:
    displayName: Type
  note.primary_capability:
    displayName: Primary Capability
  note.status:
    displayName: Status
  note.phase:
    displayName: Phase
  note.version:
    displayName: Version
  note.depends_on_capabilities:
    displayName: Depends On
  note.escape_stage:
    displayName: Escape Stage
  formula.health_badge:
    displayName: Health
  formula.hotspot_badge:
    displayName: Hotspot
  formula.coverage_badge:
    displayName: Tests

views:
  - type: table
    name: "Business Capabilities"
    filters:
      and:
        - 'type == "capability"'
    sort:
      - property: phase
        direction: ASC
      - property: capability_id
        direction: ASC
    order:
      - file.name
      - capability_id
      - phase
      - status
      - version
      - formula.health_badge
      - formula.hotspot_badge
      - depends_on_capabilities

  - type: table
    name: "Requirements (REQ-IDs)"
    filters:
      and:
        - 'type == "requirement"'
    groupBy:
      property: capability
      direction: ASC
    sort:
      - property: phase
        direction: ASC
      - property: req_id
        direction: ASC
    order:
      - file.name
      - req_id
      - capability
      - phase
      - status
      - formula.coverage_badge

  - type: table
    name: "Active Changes & Bugs"
    filters:
      and:
        - 'type == "change"'
        - 'file.inFolder("changes/active")'
    sort:
      - property: change_id
        direction: ASC
    order:
      - file.name
      - change_id
      - change_type
      - primary_capability
      - status
      - escape_stage
"""

def parse_code_owners(raw_owners: Any) -> list[CodeOwnerRef]:
    """Converte a lista bruta de `code_owners` em instâncias `CodeOwnerRef`.

    Args:
        raw_owners: Valor extraído do frontmatter YAML.

    Returns:
        Lista tipada de `CodeOwnerRef`.
    """
    if not isinstance(raw_owners, list):
        return []
    owners: list[CodeOwnerRef] = []
    for entry in raw_owners:
        if not isinstance(entry, dict):
            continue
        repo = str(entry.get("repo") or "").strip()
        path = str(entry.get("path") or "").strip()
        raw_symbols = entry.get("symbols", [])
        symbols = (
            [str(sym).strip() for sym in raw_symbols if str(sym).strip()]
            if isinstance(raw_symbols, list)
            else []
        )
        if repo and path:
            owners.append(CodeOwnerRef(repo=repo, path=path, symbols=symbols))
    return owners

def parse_contracts(raw_contracts: Any) -> list[ContractSpec]:
    """Converte a lista bruta de `contracts` em instâncias `ContractSpec`.

    Args:
        raw_contracts: Valor extraído do frontmatter YAML.

    Returns:
        Lista tipada de `ContractSpec`.
    """
    if not isinstance(raw_contracts, list):
        return []
    contracts: list[ContractSpec] = []
    for entry in raw_contracts:
        if not isinstance(entry, dict):
            continue
        symbol = str(entry.get("symbol") or "").strip()
        signature = str(entry.get("signature") or "").strip()
        if symbol:
            contracts.append(ContractSpec(symbol=symbol, signature=signature))
    return contracts

def load_capability_markdown(path: Path) -> CapabilityNode:
    """Carrega uma Living Capability Spec (`<id>.md`) com YAML frontmatter.

    Args:
        path: Caminho para o arquivo Markdown da capability.

    Returns:
        Instância tipada de `CapabilityNode`.

    Raises:
        FileNotFoundError: Se o arquivo não existir.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Capability Markdown não encontrada: {path}")

    frontmatter, _ = extract_markdown_frontmatter(path.read_text(encoding="utf-8"))
    raw_deps = frontmatter.get("depends_on_capabilities", [])
    deps = (
        [strip_wikilink(str(item)) for item in raw_deps if str(item).strip()]
        if isinstance(raw_deps, list)
        else []
    )
    raw_reqs = frontmatter.get("requirements", [])
    reqs = (
        [strip_wikilink(str(item)) for item in raw_reqs if str(item).strip()]
        if isinstance(raw_reqs, list)
        else []
    )

    return CapabilityNode(
        capability_id=str(frontmatter.get("capability_id") or path.stem),
        product=str(frontmatter.get("product") or ""),
        status=str(frontmatter.get("status") or "active"),
        version=str(frontmatter.get("version") or "0.1.0"),
        phase=int(frontmatter.get("phase") or 1),
        drift=bool(frontmatter.get("drift", False)),
        capability_hotspot=bool(frontmatter.get("capability_hotspot", False)),
        depends_on_capabilities=deps,
        code_owners=parse_code_owners(frontmatter.get("code_owners")),
        contracts=parse_contracts(frontmatter.get("contracts")),
        requirements=reqs,
    )

def load_requirement_markdown(path: Path) -> RequirementSpec:
    """Carrega um requisito (`REQ-*.md`) com YAML frontmatter.

    Args:
        path: Caminho para o arquivo Markdown do requisito.

    Returns:
        Instância tipada de `RequirementSpec`.

    Raises:
        FileNotFoundError: Se o arquivo não existir.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Requisito Markdown não encontrado: {path}")

    frontmatter, _ = extract_markdown_frontmatter(path.read_text(encoding="utf-8"))
    raw_contracts = frontmatter.get("contracts", [])
    contracts = (
        [str(item).strip() for item in raw_contracts if str(item).strip()]
        if isinstance(raw_contracts, list)
        else []
    )
    raw_tests = frontmatter.get("test_refs", [])
    test_refs = (
        [str(item).strip() for item in raw_tests if str(item).strip()]
        if isinstance(raw_tests, list)
        else []
    )

    return RequirementSpec(
        req_id=str(frontmatter.get("req_id") or path.stem),
        capability=strip_wikilink(str(frontmatter.get("capability") or "")),
        phase=int(frontmatter.get("phase") or 1),
        status=str(frontmatter.get("status") or "planned"),
        contracts=contracts,
        test_refs=test_refs,
        last_change=strip_wikilink(str(frontmatter.get("last_change") or "")),
    )

def load_all_capability_nodes(
    spec_hub_dir: Path,
) -> list[tuple[CapabilityNode, Path]]:
    """Carrega todas as Living Capability Specs (`capabilities/<id>/<id>.md`).

    Args:
        spec_hub_dir: Raiz do repositório `<project>-spec-hub`.

    Returns:
        Lista ordenada de tuplas `(CapabilityNode, Path)`.
    """
    capabilities_root = spec_hub_dir / "capabilities"
    if not capabilities_root.is_dir():
        return []

    nodes: list[tuple[CapabilityNode, Path]] = []
    for cap_dir in sorted(capabilities_root.iterdir()):
        if not cap_dir.is_dir():
            continue
        candidate = cap_dir / f"{cap_dir.name}.md"
        if not candidate.is_file():
            continue
        frontmatter, _ = extract_markdown_frontmatter(
            candidate.read_text(encoding="utf-8")
        )
        if frontmatter.get("type") == "capability" or frontmatter.get("capability_id"):
            nodes.append((load_capability_markdown(candidate), candidate))
    return nodes

def load_all_requirements(
    spec_hub_dir: Path,
) -> list[tuple[RequirementSpec, Path]]:
    """Carrega todos os requisitos (`capabilities/*/REQ-*.md`).

    Args:
        spec_hub_dir: Raiz do repositório `<project>-spec-hub`.

    Returns:
        Lista ordenada de tuplas `(RequirementSpec, Path)`.
    """
    capabilities_root = spec_hub_dir / "capabilities"
    if not capabilities_root.is_dir():
        return []

    reqs: list[tuple[RequirementSpec, Path]] = []
    for req_path in sorted(capabilities_root.glob("*/REQ-*.md")):
        reqs.append((load_requirement_markdown(req_path), req_path))
    return reqs

def repo_names_match(owner_repo: str, query_repo: str) -> bool:
    """Compara identificadores de repositório aceitando slug completo ou nome curto.

    Args:
        owner_repo: Repositório declarado em `code_owners`.
        query_repo: Repositório consultado.

    Returns:
        True se corresponderem por slug completo ou nome curto (case-insensitive).
    """
    left = owner_repo.strip().lower()
    right = query_repo.strip().lower()
    if left == right:
        return True
    return left.split("/")[-1] == right.split("/")[-1]

def code_owner_matches(
    owner: CodeOwnerRef,
    repo: str,
    rel_path: str,
    symbol: str | None,
) -> bool:
    """Verifica se uma entrada `CodeOwnerRef` cobre o arquivo e símbolo informados.

    Args:
        owner: Referência de ownership da capability.
        repo: Nome ou slug do repositório.
        rel_path: Caminho relativo do arquivo no repositório.
        symbol: Símbolo público opcional (classe ou função).

    Returns:
        True quando o `CodeOwnerRef` cobre o artefato informado.
    """
    if not repo_names_match(owner.repo, repo):
        return False

    normalized_owner = owner.path.replace("\\", "/").lstrip("./")
    normalized_query = rel_path.replace("\\", "/").lstrip("./")
    if not normalized_owner:
        path_match = True
    elif normalized_owner.endswith("/"):
        path_match = normalized_query.startswith(normalized_owner)
    else:
        path_match = normalized_query == normalized_owner

    if not path_match:
        return False
    if symbol is None or not owner.symbols:
        return True
    return symbol in owner.symbols

def resolve_code_owner(
    capabilities: list[CapabilityNode],
    repo: str,
    rel_path: str,
    symbol: str | None = None,
) -> list[CapabilityNode]:
    """Resolve quais capabilities são donas de um arquivo/símbolo em um repositório.

    Args:
        capabilities: Lista de `CapabilityNode` carregadas.
        repo: Nome curto ou slug completo do repositório.
        rel_path: Caminho relativo do arquivo.
        symbol: Nome opcional de classe ou função pública.

    Returns:
        Lista de `CapabilityNode` que declaram ownership sobre o alvo.
    """
    matched: list[CapabilityNode] = []
    for cap in capabilities:
        if any(
            code_owner_matches(owner, repo, rel_path, symbol)
            for owner in cap.code_owners
        ):
            matched.append(cap)
    return matched

def build_catalog(
    spec_hub_dir: Path,
    write_file: bool = True,
) -> dict[str, Any]:
    """Constrói deterministicamente o `catalog.yaml` com `capability_dag` e `repo_dag`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        write_file: Quando True, persiste `catalog.yaml` na raiz do spec-hub.

    Returns:
        Dicionário completo do catálogo gerado.
    """
    manifest_path = spec_hub_dir / "manifest.yaml"
    manifest_cfg = (
        load_manifest(manifest_path)
        if manifest_path.is_file()
        else ManifestConfig(version="1.0", project="default", repositories=[])
    )
    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    req_specs = [req for req, _ in load_all_requirements(spec_hub_dir)]

    reqs_by_cap: dict[str, list[RequirementSpec]] = {}
    for req in req_specs:
        reqs_by_cap.setdefault(req.capability, []).append(req)

    capability_dag = {
        cap.capability_id: list(cap.depends_on_capabilities) for cap in cap_nodes
    }
    repo_dag = {
        repo_meta.name: list(repo_meta.depends_on)
        for repo_meta in manifest_cfg.repositories
    }

    cap_entries: list[dict[str, Any]] = []
    for cap in cap_nodes:
        cap_reqs = reqs_by_cap.get(cap.capability_id, [])
        test_refs_count = sum(len(req.test_refs) for req in cap_reqs)
        cap_entries.append(
            {
                "capability_id": cap.capability_id,
                "product": cap.product,
                "phase": cap.phase,
                "status": cap.status,
                "version": cap.version,
                "drift": cap.drift,
                "capability_hotspot": cap.capability_hotspot,
                "depends_on_capabilities": list(cap.depends_on_capabilities),
                "requirements_count": len(cap_reqs),
                "test_refs_count": test_refs_count,
            }
        )

    from harness_state.baseline_marker import (
        SUPPORTED_BASELINE_LANGUAGES,
        has_complete_baseline_marker,
        normalize_baseline_language,
    )

    workspace_root = spec_hub_dir.resolve().parent
    repo_baselines: dict[str, str] = {}
    for repo_meta in manifest_cfg.repositories:
        if repo_meta.role == "hub":
            repo_baselines[repo_meta.name] = "not_applicable"
            continue
        if is_restricted_repo(repo_meta):
            repo_baselines[repo_meta.name] = "skipped_restricted"
            continue
        norm_lang = normalize_baseline_language(repo_meta.language)
        if norm_lang not in SUPPORTED_BASELINE_LANGUAGES:
            repo_baselines[repo_meta.name] = "not_applicable"
            continue
        repo_dir = workspace_root / repo_meta.name
        repo_baselines[repo_meta.name] = (
            "complete"
            if repo_dir.is_dir() and has_complete_baseline_marker(repo_dir)
            else "pending"
        )

    catalog: dict[str, Any] = {
        "version": "2.0",
        "project": manifest_cfg.project,
        "capability_dag": capability_dag,
        "repo_dag": repo_dag,
        "repo_baselines": repo_baselines,
        "capabilities": cap_entries,
    }

    if write_file:
        out_path = spec_hub_dir / "catalog.yaml"
        out_path.write_text(
            yaml.safe_dump(catalog, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
    return catalog

def generate_obsidian_base(
    spec_hub_dir: Path,
    out_path: Path | None = None,
) -> Path:
    """Gera o arquivo `Dashboard.base` compatível com Obsidian Bases.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        out_path: Caminho alternativo opcional para gravação.

    Returns:
        Caminho do arquivo `.base` gravado.
    """
    target_path = out_path or (spec_hub_dir / "Dashboard.base")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(DASHBOARD_BASE_TEMPLATE, encoding="utf-8")
    return target_path

if __name__ == "__main__":
    main()
