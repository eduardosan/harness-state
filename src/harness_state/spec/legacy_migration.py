"""Conversor determinístico de Spec Hubs legados para Living Capabilities (SDD v2)."""

import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from harness_state.capabilities import (
    ManifestConfig,
    build_catalog,
    generate_obsidian_base,
    load_manifest,
    strip_wikilink,
)
from harness_state.client import resolve_hub_ecosystem
from harness_state.spec.legacy_repo_graph import (
    build_capability_code_owners,
    build_owners_for_repo,
    collect_capability_candidate_repos,
    collect_repo_dependency_maps,
    compute_capability_dag_from_pyproject,
    compute_transitive_deps,
)
from harness_state.spec.legacy_spec_codec import (
    ACCEPTANCE_HEADING_RE,
    H2_HEADING_RE,
    SPEC_NUMBER_RE,
    SPEC_TITLE_RE,
    GeneratedReqRecord,
    LegacySpecRecord,
    build_capability_markdown,
    build_requirement_markdown,
    deduplicate_prompt_dicts,
    extract_acceptance_section,
    extract_spec_prompts,
    extract_spec_target_repos,
    extract_spec_title,
    load_legacy_specs,
    normalize_repo_short,
    normalize_single_prompt_entry,
)
from harness_state.spec.lifecycle import (
    render_markdown_with_frontmatter,
)

__all__ = [
    "ACCEPTANCE_HEADING_RE",
    "H2_HEADING_RE",
    "SPEC_NUMBER_RE",
    "SPEC_TITLE_RE",
    "GeneratedReqRecord",
    "LegacySpecRecord",
    "archive_legacy_specs",
    "build_capability_code_owners",
    "build_capability_markdown",
    "build_capability_spec_lookup",
    "build_owners_for_repo",
    "build_requirement_markdown",
    "collect_capability_candidate_repos",
    "collect_repo_dependency_maps",
    "compute_capability_dag_from_pyproject",
    "compute_transitive_deps",
    "convert_products_yaml_to_md",
    "deduplicate_prompt_dicts",
    "default_req_prefix",
    "extract_acceptance_section",
    "extract_spec_prompts",
    "extract_spec_target_repos",
    "extract_spec_title",
    "load_legacy_specs",
    "load_raw_legacy_capabilities",
    "migrate_legacy_spec_hub",
    "normalize_repo_short",
    "normalize_single_prompt_entry",
    "plan_migration_artifacts",
    "write_migration_change_record",
]

def default_req_prefix(capability_id: str) -> str:
    """Gera prefixo padrão a partir das iniciais de cada palavra do `capability_id`."""
    parts = [part for part in capability_id.split("-") if part]
    if not parts:
        return "REQ"
    return "".join(part[0].upper() for part in parts)

def load_raw_legacy_capabilities(spec_hub_dir: Path) -> dict[str, dict[str, Any]]:
    """Carrega todos os `capabilities/<id>/capability.yaml` como dicionários crus."""
    caps_root = spec_hub_dir / "capabilities"
    if not caps_root.is_dir():
        return {}
    loaded: dict[str, dict[str, Any]] = {}
    for cap_yaml in sorted(caps_root.glob("*/capability.yaml")):
        raw = yaml.safe_load(cap_yaml.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cap_id = str(raw.get("capability_id") or cap_yaml.parent.name).strip()
            loaded[cap_id] = raw
    return loaded

def build_capability_spec_lookup(
    raw_caps: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Constrói mapa `SPEC-XXX -> capability_id` a partir das listas `specs` legadas."""
    lookup: dict[str, str] = {}
    for cap_id, data in raw_caps.items():
        for entry in data.get("specs") or []:
            if not isinstance(entry, dict):
                continue
            spec_id = str(entry.get("spec_id") or entry.get("id") or "").strip().upper()
            if spec_id and spec_id not in lookup:
                lookup[spec_id] = cap_id
    return lookup

def convert_products_yaml_to_md(spec_hub_dir: Path) -> list[str]:
    """Gera `products/<id>.md` para cada `products/<id>.yaml`, preservando os `.yaml`."""
    products_dir = spec_hub_dir / "products"
    if not products_dir.is_dir():
        return []
    created: list[str] = []
    for yaml_path in sorted(products_dir.glob("*.yaml")):
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            continue
        product_id = str(raw.get("product_id") or yaml_path.stem).strip()
        name = str(raw.get("name") or product_id).strip()
        caps = [strip_wikilink(str(c)) for c in raw.get("capabilities") or [] if str(c).strip()]
        frontmatter: dict[str, Any] = {
            "type": "product",
            "product_id": product_id,
            "name": name,
            "client_segment": str(raw.get("client_segment") or ""),
            "repositories": list(raw.get("repositories") or []),
            "capabilities": [f"[[{cap}]]" for cap in caps],
            "tags": ["product"],
        }
        body = f"# {name}\n\n{str(raw.get('description') or '').strip()}\n"
        md_path = products_dir / f"{product_id}.md"
        md_path.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
        created.append(md_path.relative_to(spec_hub_dir).as_posix())
    return created

def archive_legacy_specs(spec_hub_dir: Path, specs: list[LegacySpecRecord]) -> None:
    """Move specs legadas para `specs/archive/` (via `git mv` quando houver Git)."""
    archive_dir = spec_hub_dir / "specs" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    has_git = (spec_hub_dir / ".git").exists()
    for spec in specs:
        dest = archive_dir / spec.path.name
        if has_git:
            proc = subprocess.run(
                ["git", "-C", str(spec_hub_dir), "mv", str(spec.path), str(dest)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                continue
        shutil.move(str(spec.path), str(dest))
    legacy_harness_dir = spec_hub_dir / "specs" / ".harness"
    if legacy_harness_dir.is_dir():
        shutil.rmtree(legacy_harness_dir)

def write_migration_change_record(
    spec_hub_dir: Path,
    cap_ids: list[str],
    reqs: list[GeneratedReqRecord],
) -> Path:
    """Grava `changes/archive/CHG-001-living-capabilities-migration.md` consolidado."""
    reqs_by_cap: dict[str, list[str]] = {cap_id: [] for cap_id in cap_ids}
    for req in reqs:
        reqs_by_cap.setdefault(req.capability, []).append(req.req_id)

    primary_cap = (
        "customer-relationship-management"
        if "customer-relationship-management" in cap_ids
        else (cap_ids[0] if cap_ids else "")
    )
    frontmatter: dict[str, Any] = {
        "type": "change",
        "change_id": "CHG-001",
        "change_type": "feature",
        "status": "CONSOLIDATED",
        "primary_capability": primary_cap,
        "affected_capabilities": [
            {
                "capability": f"[[{cap_id}]]",
                "role": "upstream-contract",
                "requirements": [f"[[{req_id}]]" for req_id in reqs_by_cap.get(cap_id, [])],
            }
            for cap_id in cap_ids
        ],
        "execution_waves": [],
        "tags": ["change", "migration"],
    }
    rows = [
        f"| {req.legacy_spec} | [[{req.req_id}]] | [[{req.capability}]] | {'sim' if req.gherkin_missing else 'não'} |"
        for req in reqs
    ]
    body = (
        "# CHG-001: Migração para Living Capabilities (SDD v2)\n\n"
        "## Mapeamento Legado → REQ\n\n"
        "| Spec Legada | REQ | Capability | `gherkin_missing` |\n"
        "|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n"
    )
    archive_dir = spec_hub_dir / "changes" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    record_path = archive_dir / "CHG-001-living-capabilities-migration.md"
    record_path.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
    return record_path

def plan_migration_artifacts(
    spec_hub_dir: Path,
    workspace_root: Path,
    req_prefixes: dict[str, str],
) -> tuple[
    str,
    ManifestConfig,
    dict[str, dict[str, Any]],
    list[LegacySpecRecord],
    list[str],
    dict[str, list[str]],
    dict[str, list[dict[str, Any]]],
    list[GeneratedReqRecord],
    list[str],
]:
    """Calcula todo o plano de migração sem gravar arquivos em disco."""
    ecosystem = resolve_hub_ecosystem(spec_hub_dir)
    manifest = load_manifest(spec_hub_dir / "manifest.yaml")
    raw_caps = load_raw_legacy_capabilities(spec_hub_dir)
    cap_lookup = build_capability_spec_lookup(raw_caps)
    specs = load_legacy_specs(spec_hub_dir, cap_lookup)
    unmapped = [spec.spec_id for spec in specs if not spec.capability or spec.capability not in raw_caps]
    direct_deps, warnings = collect_repo_dependency_maps(manifest, workspace_root)
    dag = compute_capability_dag_from_pyproject(raw_caps, direct_deps)

    owners_by_cap: dict[str, list[dict[str, Any]]] = {}
    specs_by_cap: dict[str, list[LegacySpecRecord]] = {cap_id: [] for cap_id in raw_caps}
    for spec in specs:
        if spec.capability in specs_by_cap:
            specs_by_cap[spec.capability].append(spec)
    for cap_id, cap_data in raw_caps.items():
        owners_by_cap[cap_id] = build_capability_code_owners(
            cap_data, specs_by_cap[cap_id], manifest, workspace_root
        )

    reqs: list[GeneratedReqRecord] = []
    for spec in specs:
        if spec.capability not in raw_caps:
            continue
        prefix = req_prefixes.get(spec.capability) or default_req_prefix(spec.capability)
        req_id = f"REQ-{prefix}-{spec.number}"
        _, gherkin_missing = extract_acceptance_section(spec.body)
        req_path = spec_hub_dir / "capabilities" / spec.capability / f"{req_id}.md"
        reqs.append(
            GeneratedReqRecord(
                req_id=req_id,
                capability=spec.capability,
                legacy_spec=spec.spec_id,
                title=spec.title,
                gherkin_missing=gherkin_missing,
                path=req_path,
            )
        )
    return ecosystem, manifest, raw_caps, specs, unmapped, dag, owners_by_cap, reqs, warnings

def migrate_legacy_spec_hub(
    spec_hub_dir: Path,
    workspace_root: Path,
    req_prefixes: dict[str, str] | None = None,
    remove_legacy: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Converte um `<project>-spec-hub` legado para Living Capability Specs (SDD v2).

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        workspace_root: Diretório pai onde os spokes Python estão clonados.
        req_prefixes: Mapa opcional `capability_id -> PREFIX`.
        remove_legacy: Quando True, remove `capabilities/*/capability.yaml` após conversão.
        dry_run: Quando True, não altera arquivos em disco e retorna apenas o relatório.

    Returns:
        Relatório estruturado contendo mapeamento de specs, DAG, `code_owners` e avisos.

    Raises:
        ValueError: Se houver specs sem capability fora de `--dry-run`.
    """
    prefixes = dict(req_prefixes or {})
    (
        ecosystem,
        _manifest,
        raw_caps,
        specs,
        unmapped,
        dag,
        owners_by_cap,
        reqs,
        warnings,
    ) = plan_migration_artifacts(spec_hub_dir, workspace_root, prefixes)

    if unmapped and not dry_run:
        raise ValueError(f"Specs sem capability válida detectadas: {unmapped}")

    report: dict[str, Any] = {
        "ecosystem": ecosystem,
        "dry_run": dry_run,
        "capabilities": sorted(raw_caps),
        "capability_dag": dag,
        "specs_mapped": [
            {
                "legacy_spec": req.legacy_spec,
                "req_id": req.req_id,
                "capability": req.capability,
                "gherkin_missing": req.gherkin_missing,
            }
            for req in reqs
        ],
        "specs_without_capability": unmapped,
        "code_owners": owners_by_cap,
        "warnings": warnings,
    }
    if dry_run:
        return report

    spec_by_id = {spec.spec_id: spec for spec in specs}
    reqs_by_cap: dict[str, list[GeneratedReqRecord]] = {cap_id: [] for cap_id in raw_caps}
    for req in reqs:
        spec_record = spec_by_id[req.legacy_spec]
        req_md, _ = build_requirement_markdown(spec_record, req.req_id, ecosystem)
        req.path.parent.mkdir(parents=True, exist_ok=True)
        req.path.write_text(req_md, encoding="utf-8")
        reqs_by_cap[req.capability].append(req)

    specs_by_cap: dict[str, list[LegacySpecRecord]] = {cap_id: [] for cap_id in raw_caps}
    for spec in specs:
        if spec.capability in specs_by_cap:
            specs_by_cap[spec.capability].append(spec)

    for cap_id in sorted(raw_caps):
        cap_md = build_capability_markdown(
            cap_id=cap_id,
            cap_data=raw_caps[cap_id],
            ecosystem=ecosystem,
            depends_on=dag.get(cap_id, []),
            code_owners=owners_by_cap.get(cap_id, []),
            cap_reqs=reqs_by_cap.get(cap_id, []),
            cap_specs=specs_by_cap.get(cap_id, []),
        )
        cap_file = spec_hub_dir / "capabilities" / cap_id / f"{cap_id}.md"
        cap_file.write_text(cap_md, encoding="utf-8")
        if remove_legacy:
            legacy_yaml = spec_hub_dir / "capabilities" / cap_id / "capability.yaml"
            if legacy_yaml.is_file():
                legacy_yaml.unlink()

    report["products_created"] = convert_products_yaml_to_md(spec_hub_dir)
    archive_legacy_specs(spec_hub_dir, specs)
    chg_path = write_migration_change_record(spec_hub_dir, sorted(raw_caps), reqs)
    report["change_record"] = chg_path.relative_to(spec_hub_dir).as_posix()
    build_catalog(spec_hub_dir, write_file=True)
    generate_obsidian_base(spec_hub_dir)
    return report
