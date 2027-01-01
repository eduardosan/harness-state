"""Sensor determinístico de integridade para documentos Obsidian do Spec Hub."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness_state.obsidian_markdown import (
    MarkdownSection,
    parse_obsidian_markdown,
    strip_obsidian_wikilink,
)

PREFIXED_ID_PREFIXES = ("REQ-", "CHG-", "BUG-", "SPEC-")

__all__ = [
    "PREFIXED_ID_PREFIXES",
    "ObsidianValidationFinding",
    "ObsidianValidationReport",
    "flatten_section_titles",
    "resolve_obsidian_link_target",
    "validate_obsidian_spec_document",
]


@dataclass(frozen=True, slots=True)
class ObsidianValidationFinding:
    """Achado determinístico de integridade estrutural em documento Obsidian."""

    kind: str
    message: str
    target: str = ""


@dataclass(frozen=True, slots=True)
class ObsidianValidationReport:
    """Relatório consolidado da validação determinística de um documento Obsidian."""

    passed: bool
    findings: list[ObsidianValidationFinding] = field(default_factory=list)


def is_within_spec_hub(candidate: Path, resolved_hub: Path) -> bool:
    """Garante que o arquivo candidato permaneça contido dentro de `spec_hub_dir`."""
    return candidate.is_file() and candidate.resolve().is_relative_to(resolved_hub)


def match_glob_candidate(
    base_dir: Path,
    pattern: str,
    target: str,
    resolved_hub: Path,
) -> Path | None:
    """Retorna o primeiro arquivo correspondente ao padrão priorizando stem exato."""
    if not base_dir.is_dir():
        return None
    candidates = sorted(
        path
        for path in base_dir.glob(pattern)
        if is_within_spec_hub(path, resolved_hub)
    )
    for candidate in candidates:
        if candidate.stem == target:
            return candidate
    for candidate in candidates:
        if candidate.stem.startswith(f"{target}-"):
            return candidate
    for candidate in candidates:
        if candidate.stem.startswith(target):
            return candidate
    return None


def resolve_obsidian_link_target(target: str, spec_hub_dir: Path) -> Path | None:
    """Resolve o caminho real de um alvo wikilink/embed dentro do `spec_hub_dir`.

    Args:
        target: Nome ou identificador do alvo (com ou sem delimitadores Obsidian).
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.

    Returns:
        Caminho resolvido do arquivo alvo ou `None` quando não encontrado.
    """
    cleaned = strip_obsidian_wikilink(target).strip()
    if not cleaned or not spec_hub_dir.is_dir():
        return None
    resolved_hub = spec_hub_dir.resolve()

    direct_candidates = (
        spec_hub_dir / "capabilities" / cleaned / f"{cleaned}.md",
        spec_hub_dir / "capabilities" / cleaned / "capability.yaml",
        spec_hub_dir / "products" / f"{cleaned}.md",
    )
    for candidate in direct_candidates:
        if is_within_spec_hub(candidate, resolved_hub):
            return candidate

    glob_probes = (
        (spec_hub_dir / "capabilities", f"**/{cleaned}.md"),
        (spec_hub_dir / "changes" / "active", f"{cleaned}*.md"),
        (spec_hub_dir / "changes" / "archive", f"{cleaned}*.md"),
        (spec_hub_dir / "specs", f"**/{cleaned}*.md"),
    )
    for base_dir, pattern in glob_probes:
        found = match_glob_candidate(base_dir, pattern, cleaned, resolved_hub)
        if found is not None:
            return found

    if cleaned.upper().startswith(PREFIXED_ID_PREFIXES):
        return match_glob_candidate(
            spec_hub_dir / "capabilities",
            f"**/{cleaned}*.md",
            cleaned,
            resolved_hub,
        )
    return None


def flatten_section_titles(sections: Sequence[MarkdownSection]) -> list[str]:
    """Coleta recursivamente todos os títulos de seções e subseções."""
    titles: list[str] = []
    for section in sections:
        titles.append(section.title)
        titles.extend(flatten_section_titles(section.subsections))
    return titles


def validate_obsidian_spec_document(
    doc_path: Path,
    spec_hub_dir: Path,
    required_sections: Sequence[str] = (),
) -> ObsidianValidationReport:
    """Valida links, embeds e seções obrigatórias de um documento Obsidian do Spec Hub.

    Args:
        doc_path: Caminho do documento Markdown a validar.
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.
        required_sections: Títulos ou trechos obrigatórios de seções.

    Returns:
        `ObsidianValidationReport` com `passed` e lista de achados encontrados.
    """
    content = doc_path.read_text(encoding="utf-8")
    parsed = parse_obsidian_markdown(content)
    findings: list[ObsidianValidationFinding] = []

    for link in parsed.wikilinks:
        if resolve_obsidian_link_target(link.target, spec_hub_dir) is None:
            kind = "ORPHAN_EMBED" if link.is_embed else "ORPHAN_WIKILINK"
            findings.append(
                ObsidianValidationFinding(
                    kind=kind,
                    message=f"Referência '{link.target}' não resolvida no spec-hub.",
                    target=link.target,
                )
            )

    section_titles_lower = [
        title.lower() for title in flatten_section_titles(parsed.sections)
    ]
    for required in required_sections:
        needle = required.strip().lower()
        if needle and not any(needle in title for title in section_titles_lower):
            findings.append(
                ObsidianValidationFinding(
                    kind="MISSING_SECTION",
                    message=f"Seção obrigatória ausente: '{required}'.",
                    target=required,
                )
            )

    return ObsidianValidationReport(passed=not findings, findings=findings)
