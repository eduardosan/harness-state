"""Parsing de specs legadas e renderização Markdown de capabilities/requirements."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.capabilities import strip_wikilink
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)

__all__ = [
    "ACCEPTANCE_HEADING_RE",
    "H2_HEADING_RE",
    "SPEC_NUMBER_RE",
    "SPEC_TITLE_RE",
    "GeneratedReqRecord",
    "LegacySpecRecord",
    "build_capability_markdown",
    "build_requirement_markdown",
    "deduplicate_prompt_dicts",
    "extract_acceptance_section",
    "extract_spec_prompts",
    "extract_spec_target_repos",
    "extract_spec_title",
    "load_legacy_specs",
    "normalize_repo_short",
    "normalize_single_prompt_entry",
]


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

def normalize_repo_short(repo_ref: str) -> str:
    """Retorna apenas o nome curto de um slug `org/repo` ou nome simples."""
    return repo_ref.strip().split("/")[-1]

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

def extract_spec_title(frontmatter: dict[str, Any], body: str, fallback: str) -> str:
    """Extrai título do frontmatter ou do primeiro heading `# SPEC-XXX: <título>`."""
    fm_title = str(frontmatter.get("title") or "").strip()
    if fm_title:
        return fm_title
    match = SPEC_TITLE_RE.search(body)
    if match:
        return match.group(1).strip()
    return fallback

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

def normalize_single_prompt_entry(item: Any) -> tuple[dict[str, Any], str] | None:
    """Converte uma entrada bruta de prompt (dict ou str) em `(dict, name)`."""
    if isinstance(item, dict):
        name = str(item.get("name") or "").strip()
        return (dict(item), name) if name else None
    if isinstance(item, str) and item.strip():
        name = item.strip()
        return {"name": name}, name
    return None
