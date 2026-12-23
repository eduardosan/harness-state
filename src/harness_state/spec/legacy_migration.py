"""Conversor determinístico de Spec Hubs legados para Living Capabilities (SDD v2)."""

import re
import shutil
import subprocess
from dataclasses import dataclass, field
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
from harness_state.pyproject_packages import (
    normalize_dist_name,
    read_project_name,
    resolve_internal_dependencies,
    resolve_python_package_roots,
)
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)
from harness_state.spec.waves import CyclicDependencyError, detect_dag_cycles

SPEC_NUMBER_RE = re.compile(r"^SPEC-(\d+)", re.IGNORECASE)
SPEC_TITLE_RE = re.compile(r"^#\s*SPEC-\d+\s*:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
ACCEPTANCE_HEADING_RE = re.compile(
    r"^##\s+[\d.]*\s*Crit[ée]rios de Aceita[^\n]*$",
    re.MULTILINE | re.IGNORECASE,
)
H2_HEADING_RE = re.compile(r"^##\s+", re.MULTILINE)


@dataclass(slots=True)
class LegacySpecRecord:
    """Metadados normalizados extraídos de uma spec legada `specs/SPEC-*.md`."""

    spec_id: str
    number: str
    stem: str
    path: Path
    title: str
    capability: str
    body: str
    target_repos: list[str] = field(default_factory=list)
    prompts_raw: list[dict[str, Any]] = field(default_factory=list)
    prompt_names: list[str] = field(default_factory=list)


@dataclass(slots=True)
class GeneratedReqRecord:
    """Resumo de um requisito `REQ-*.md` gerado durante a migração."""

    req_id: str
    capability: str
    legacy_spec: str
    title: str
    gherkin_missing: bool
    path: Path


def default_req_prefix(capability_id: str) -> str:
    """Gera prefixo padrão a partir das iniciais de cada palavra do `capability_id`."""
    parts = [part for part in capability_id.split("-") if part]
    if not parts:
        return "REQ"
    return "".join(part[0].upper() for part in parts)


def normalize_repo_short(repo_ref: str) -> str:
    """Retorna apenas o nome curto de um slug `org/repo` ou nome simples."""
    return repo_ref.strip().split("/")[-1]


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


def extract_spec_title(frontmatter: dict[str, Any], body: str, fallback: str) -> str:
    """Extrai título do frontmatter ou do primeiro heading `# SPEC-XXX: <título>`."""
    fm_title = str(frontmatter.get("title") or "").strip()
    if fm_title:
        return fm_title
    match = SPEC_TITLE_RE.search(body)
    if match:
        return match.group(1).strip()
    return fallback


def normalize_single_prompt_entry(item: Any) -> tuple[dict[str, Any], str] | None:
    """Converte uma entrada bruta de prompt (dict ou str) em `(dict, name)`."""
    if isinstance(item, dict):
        name = str(item.get("name") or "").strip()
        return (dict(item), name) if name else None
    if isinstance(item, str) and item.strip():
        name = item.strip()
        return {"name": name}, name
    return None


def extract_spec_prompts(
    frontmatter: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Extrai prompts brutos (dicts) e nomes únicos do frontmatter de uma spec."""
    raw_prompts = frontmatter.get("prompts") or []
    if not isinstance(raw_prompts, list):
        return [], []
    prompt_dicts: list[dict[str, Any]] = []
    prompt_names: list[str] = []
    for item in raw_prompts:
        parsed = normalize_single_prompt_entry(item)
        if parsed is None:
            continue
        entry_dict, name = parsed
        prompt_dicts.append(entry_dict)
        if name not in prompt_names:
            prompt_names.append(name)
    return prompt_dicts, prompt_names


def extract_spec_target_repos(frontmatter: dict[str, Any]) -> list[str]:
    """Extrai nomes curtos dos repositórios listados em `target_repositories`."""
    raw_targets = frontmatter.get("target_repositories") or []
    if not isinstance(raw_targets, list):
        return []
    repos: list[str] = []
    for item in raw_targets:
        raw_repo = item.get("repo", "") if isinstance(item, dict) else str(item)
        short = normalize_repo_short(str(raw_repo))
        if short and short not in repos:
            repos.append(short)
    return repos


def load_legacy_specs(
    spec_hub_dir: Path,
    cap_lookup: dict[str, str],
) -> list[LegacySpecRecord]:
    """Carrega todas as specs `specs/SPEC-*.md` da raiz (excluindo `SPEC-TEMPLATE.md`)."""
    specs_dir = spec_hub_dir / "specs"
    if not specs_dir.is_dir():
        return []
    records: list[LegacySpecRecord] = []
    for spec_path in sorted(specs_dir.glob("SPEC-*.md")):
        if spec_path.name.upper() == "SPEC-TEMPLATE.MD":
            continue
        match = SPEC_NUMBER_RE.match(spec_path.stem)
        if match is None:
            continue
        number = match.group(1)
        spec_id = f"SPEC-{number}"
        raw_text = spec_path.read_text(encoding="utf-8")
        frontmatter, body = extract_yaml_frontmatter(raw_text)
        fm_cap = strip_wikilink(str(frontmatter.get("capability") or ""))
        capability = fm_cap or cap_lookup.get(spec_id.upper(), "")
        title = extract_spec_title(frontmatter, body, spec_path.stem)
        prompts_raw, prompt_names = extract_spec_prompts(frontmatter)
        target_repos = extract_spec_target_repos(frontmatter)
        records.append(
            LegacySpecRecord(
                spec_id=spec_id,
                number=number,
                stem=spec_path.stem,
                path=spec_path,
                title=title,
                capability=capability,
                body=body,
                target_repos=target_repos,
                prompts_raw=prompts_raw,
                prompt_names=prompt_names,
            )
        )
    return records


def extract_acceptance_section(body: str) -> tuple[str, bool]:
    """Extrai a seção de Critérios de Aceitação ou cai para o primeiro bloco `##`."""
    match = ACCEPTANCE_HEADING_RE.search(body)
    if match is not None:
        start = match.end()
        next_h2 = H2_HEADING_RE.search(body, pos=start)
        content = body[start : next_h2.start()] if next_h2 else body[start:]
        cleaned = content.strip()
        if cleaned:
            return cleaned, False

    first_h2 = H2_HEADING_RE.search(body)
    if first_h2 is not None:
        next_h2 = H2_HEADING_RE.search(body, pos=first_h2.end())
        fallback = body[first_h2.end() : next_h2.start()] if next_h2 else body[first_h2.end() :]
        return fallback.strip(), True
    return body.strip(), True


def build_requirement_markdown(
    spec: LegacySpecRecord,
    req_id: str,
    ecosystem: str,
) -> tuple[str, bool]:
    """Constrói o conteúdo Markdown + frontmatter YAML de um `REQ-*.md`."""
    section_text, gherkin_missing = extract_acceptance_section(spec.body)
    frontmatter: dict[str, Any] = {
        "type": "requirement",
        "req_id": req_id,
        "capability": f"[[{spec.capability}]]",
        "phase": 1,
        "status": "active",
        "legacy_spec": spec.spec_id,
        "title": spec.title,
        "contracts": [],
        "test_refs": [],
        "prompts": list(spec.prompt_names),
        "last_change": "[[CHG-001-living-capabilities-migration]]",
        "tags": ["requirement", ecosystem],
    }
    if gherkin_missing:
        frontmatter["gherkin_missing"] = True
    section_heading = "## Contexto" if gherkin_missing else "## Cenários Executáveis (Gherkin)"
    body = (
        f"# {req_id}: {spec.title}\n\n"
        f"> Migrado de [[{spec.stem}]] (`specs/archive/`)\n\n"
        f"{section_heading}\n\n"
        f"{section_text}\n"
    )
    return render_markdown_with_frontmatter(frontmatter, body), gherkin_missing


def collect_repo_dependency_maps(
    manifest: ManifestConfig,
    workspace_root: Path,
) -> tuple[dict[str, list[str]], list[str]]:
    """Calcula dependências internas via `pyproject.toml` e lista divergências com o manifest."""
    dist_to_repo: dict[str, str] = {}
    python_dirs: dict[str, Path] = {}
    for repo in manifest.repositories:
        repo_dir = workspace_root / repo.name
        if (repo_dir / "pyproject.toml").is_file():
            python_dirs[repo.name] = repo_dir
            dist_name = read_project_name(repo_dir) or repo.name
            dist_to_repo[normalize_dist_name(dist_name)] = repo.name

    direct_deps: dict[str, list[str]] = {}
    warnings: list[str] = []
    manifest_map = {r.name: r for r in manifest.repositories}
    for repo_name, repo_dir in sorted(python_dirs.items()):
        deps = resolve_internal_dependencies(repo_dir, dist_to_repo)
        direct_deps[repo_name] = deps
        manifest_deps = {
            normalize_repo_short(d) for d in manifest_map[repo_name].depends_on
        }
        py_deps = set(deps)
        if manifest_deps != py_deps:
            only_manifest = sorted(manifest_deps - py_deps)
            only_pyproject = sorted(py_deps - manifest_deps)
            warnings.append(
                f"Divergência depends_on em {repo_name}: "
                f"apenas manifest={only_manifest}, apenas pyproject={only_pyproject}."
            )
    return direct_deps, warnings


def compute_transitive_deps(
    start: str,
    direct_deps: dict[str, list[str]],
) -> set[str]:
    """Calcula o conjunto transitivo de dependências internas a partir de `start`."""
    visited: set[str] = set()
    stack = list(direct_deps.get(start, []))
    while stack:
        current = stack.pop()
        if current == start or current in visited:
            continue
        visited.add(current)
        stack.extend(direct_deps.get(current, []))
    return visited


def compute_capability_dag_from_pyproject(
    raw_caps: dict[str, dict[str, Any]],
    direct_deps: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Deriva `depends_on_capabilities` a partir das dependências transitivas dos `sdk_layer`."""
    primary_repo: dict[str, str] = {}
    for cap_id, data in raw_caps.items():
        ctx = data.get("context_map") or {}
        if isinstance(ctx, dict):
            primary_repo[cap_id] = normalize_repo_short(str(ctx.get("sdk_layer") or ""))
        else:
            primary_repo[cap_id] = ""

    dag: dict[str, list[str]] = {}
    for cap_id in sorted(raw_caps):
        repo_a = primary_repo.get(cap_id, "")
        if not repo_a or repo_a not in direct_deps:
            dag[cap_id] = []
            continue
        transitive = compute_transitive_deps(repo_a, direct_deps)
        deps = [
            other_cap
            for other_cap in sorted(raw_caps)
            if other_cap != cap_id and primary_repo.get(other_cap, "") in transitive
        ]
        dag[cap_id] = deps

    cycles = detect_dag_cycles(dag)
    if cycles:
        rendered = "; ".join(" -> ".join(cycle) for cycle in cycles)
        raise CyclicDependencyError(f"Ciclo detectado no DAG de capabilities: {rendered}")
    return dag


def collect_capability_candidate_repos(
    cap_data: dict[str, Any],
    cap_specs: list[LegacySpecRecord],
) -> list[str]:
    """Reúne nomes curtos únicos de repos do `context_map` e das specs da capability."""
    names: list[str] = []
    raw_candidates: list[Any] = []
    ctx = cap_data.get("context_map") or {}
    if isinstance(ctx, dict):
        raw_candidates.append(ctx.get("sdk_layer") or "")
        raw_candidates.extend(ctx.get("downstream_consumers") or [])
    for spec in cap_specs:
        raw_candidates.extend(spec.target_repos)
    for raw in raw_candidates:
        short = normalize_repo_short(str(raw))
        if short and short not in names:
            names.append(short)
    return names


def build_owners_for_repo(repo_meta: Any, workspace_root: Path) -> list[dict[str, Any]]:
    """Constrói entradas `code_owners` para um único repositório do manifest."""
    repo_dir = workspace_root / repo_meta.name
    is_python_pkg = (
        repo_meta.language.lower() == "python"
        and (repo_dir / "pyproject.toml").is_file()
    )
    if not is_python_pkg:
        return [{"repo": repo_meta.repo, "path": "", "symbols": []}]
    roots = resolve_python_package_roots(repo_dir)
    return [{"repo": repo_meta.repo, "path": f"{root}/", "symbols": []} for root in roots]


def build_capability_code_owners(
    cap_data: dict[str, Any],
    cap_specs: list[LegacySpecRecord],
    manifest: ManifestConfig,
    workspace_root: Path,
) -> list[dict[str, Any]]:
    """Constrói entradas `code_owners` usando raízes reais do `pyproject.toml`."""
    manifest_by_name = {repo.name: repo for repo in manifest.repositories}
    owners: list[dict[str, Any]] = []
    for name in collect_capability_candidate_repos(cap_data, cap_specs):
        repo_meta = manifest_by_name.get(name)
        if repo_meta is None:
            continue
        owners.extend(build_owners_for_repo(repo_meta, workspace_root))
    return owners


def deduplicate_prompt_dicts(cap_specs: list[LegacySpecRecord]) -> list[dict[str, Any]]:
    """Agrupa e deduplica declarações de prompts das specs de uma capability por `name`."""
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for spec in cap_specs:
        for item in spec.prompts_raw:
            name = str(item.get("name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                deduped.append(dict(item))
    return deduped


def build_capability_markdown(
    cap_id: str,
    cap_data: dict[str, Any],
    ecosystem: str,
    depends_on: list[str],
    code_owners: list[dict[str, Any]],
    cap_reqs: list[GeneratedReqRecord],
    cap_specs: list[LegacySpecRecord],
) -> str:
    """Constrói o conteúdo completo de `capabilities/<id>/<id>.md`."""
    name = str(cap_data.get("name") or cap_id)
    description = str(cap_data.get("description") or "").strip()
    ubiq = cap_data.get("ubiquitous_language") or {}
    frontmatter: dict[str, Any] = {
        "type": "capability",
        "capability_id": cap_id,
        "name": name,
        "product": ecosystem,
        "status": "active",
        "version": str(cap_data.get("version") or "1.0"),
        "phase": 1,
        "drift": False,
        "capability_hotspot": False,
        "subdomain_type": str(cap_data.get("subdomain_type") or ""),
        "scope": str(cap_data.get("scope") or "platform"),
        "supported_products": list(cap_data.get("supported_products") or []),
        "depends_on_capabilities": [f"[[{dep}]]" for dep in depends_on],
        "code_owners": code_owners,
        "contracts": [],
        "requirements": [f"[[{req.req_id}]]" for req in cap_reqs],
        "prompts": deduplicate_prompt_dicts(cap_specs),
        "context_map": dict(cap_data.get("context_map") or {}),
        "tags": ["capability", ecosystem],
    }

    sections = [f"# {name}"]
    if description:
        sections.append(description)
    if isinstance(ubiq, dict) and ubiq:
        ubiq_lines = [f"- **{term}:** {defn}" for term, defn in ubiq.items()]
        sections.append("## Linguagem Ubíqua\n\n" + "\n".join(ubiq_lines))
    dep_lines = (
        "\n".join(f"- [[{dep}]]" for dep in depends_on)
        if depends_on
        else "- Nenhuma dependência entre capabilities."
    )
    sections.append(f"## Dependências\n\n{dep_lines}")
    req_lines = "\n".join(f"- [[{req.req_id}]] — {req.title}" for req in cap_reqs)
    sections.append(f"## Requisitos\n\n{req_lines or '- Nenhum requisito migrado.'}")
    hist_lines = "\n".join(f"- [[{spec.stem}]] (`specs/archive/{spec.stem}.md`)" for spec in cap_specs)
    sections.append(f"## Histórico Legado\n\n{hist_lines or '- Nenhuma spec arquivada.'}")
    return render_markdown_with_frontmatter(frontmatter, "\n\n".join(sections) + "\n")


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
