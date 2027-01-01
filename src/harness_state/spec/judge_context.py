"""Construtor de contexto estruturado de specs Obsidian para o agente Judge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness_state.obsidian_markdown import (
    CodeBlock,
    MarkdownTask,
    ObsidianCallout,
    ObsidianDocument,
    parse_obsidian_markdown,
)
from harness_state.sensors.obsidian_sensor import resolve_obsidian_link_target

FRONTMATTER_SUMMARY_KEYS = (
    "change_id",
    "change_type",
    "status",
    "primary_capability",
)

__all__ = [
    "FRONTMATTER_SUMMARY_KEYS",
    "build_structured_judge_spec_context",
    "format_frontmatter_summary",
    "format_resolved_references",
]


def format_frontmatter_summary(frontmatter: dict[str, Any]) -> str:
    """Formata os campos principais do frontmatter para leitura objetiva pelo Judge."""
    lines: list[str] = []
    for key in FRONTMATTER_SUMMARY_KEYS:
        value = frontmatter.get(key)
        if value is not None and str(value).strip():
            lines.append(f"- {key}: {value}")
    if not lines:
        return ""
    return "## Spec Metadata\n" + "\n".join(lines)


def format_resolved_references(
    doc: ObsidianDocument,
    spec_hub_dir: Path | None,
) -> tuple[str, list[CodeBlock]]:
    """Resolve wikilinks e embeds para arquivos Markdown dentro do `spec_hub_dir`."""
    if spec_hub_dir is None or not spec_hub_dir.is_dir():
        return "", []

    seen: set[str] = set()
    ref_blocks: list[str] = []
    extra_gherkin: list[CodeBlock] = []
    for link in doc.wikilinks:
        if link.target in seen:
            continue
        seen.add(link.target)
        resolved = resolve_obsidian_link_target(link.target, spec_hub_dir)
        if resolved is None or resolved.suffix.lower() != ".md":
            continue
        ref_doc = parse_obsidian_markdown(resolved.read_text(encoding="utf-8"))
        ref_body = ref_doc.body.strip()
        if ref_body:
            ref_blocks.append(f"### {link.target} ({resolved.name})\n{ref_body}")
        extra_gherkin.extend(
            block
            for block in ref_doc.code_blocks
            if block.language.lower() == "gherkin"
        )

    if not ref_blocks:
        return "", extra_gherkin
    return "## Resolved References\n" + "\n\n".join(ref_blocks), extra_gherkin


def format_callouts(callouts: list[ObsidianCallout]) -> str:
    """Formata callouts normativos extraídos do documento de mudança."""
    if not callouts:
        return ""
    lines = [
        f"- [{callout.kind}] {callout.title}: {callout.body}".strip()
        for callout in callouts
    ]
    return "## Normative Callouts\n" + "\n".join(lines)


def format_tasks(tasks: list[MarkdownTask]) -> str:
    """Formata checklist de tarefas do documento de mudança."""
    if not tasks:
        return ""
    lines = [
        f"- [{'x' if task.checked else ' '}] {task.text}"
        for task in tasks
    ]
    return "## Spec Tasks\n" + "\n".join(lines)


def format_gherkin_scenarios(blocks: list[CodeBlock]) -> str:
    """Formata blocos Gherkin deduplicados preservando ordem de aparição."""
    seen: set[str] = set()
    rendered: list[str] = []
    for block in blocks:
        if block.language.lower() != "gherkin":
            continue
        content = block.content.strip()
        if content and content not in seen:
            seen.add(content)
            rendered.append(f"```gherkin\n{content}\n```")
    if not rendered:
        return ""
    return "## Gherkin Scenarios\n" + "\n\n".join(rendered)


def build_structured_judge_spec_context(
    change_path: Path,
    spec_hub_dir: Path | None = None,
) -> str:
    """Monta contexto estruturado de uma Change Proposal para o agente Judge.

    Args:
        change_path: Caminho para o arquivo `CHG-*.md` ou `BUG-*.md`.
        spec_hub_dir: Raiz opcional do `<project>-spec-hub` para resolução de links.

    Returns:
        Texto Markdown estruturado contendo metadados, referências resolvidas,
        callouts, tarefas e cenários Gherkin.
    """
    doc = parse_obsidian_markdown(change_path.read_text(encoding="utf-8"))
    parts: list[str] = []

    metadata_block = format_frontmatter_summary(doc.frontmatter)
    if metadata_block:
        parts.append(metadata_block)

    refs_block, ref_gherkin = format_resolved_references(doc, spec_hub_dir)
    if refs_block:
        parts.append(refs_block)

    callouts_block = format_callouts(doc.callouts)
    if callouts_block:
        parts.append(callouts_block)

    tasks_block = format_tasks(doc.tasks)
    if tasks_block:
        parts.append(tasks_block)

    gherkin_block = format_gherkin_scenarios([*doc.code_blocks, *ref_gherkin])
    if gherkin_block:
        parts.append(gherkin_block)

    return "\n\n".join(parts)
