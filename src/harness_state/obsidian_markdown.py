"""Parser AST unificado para documentos Obsidian Markdown usando `markdown-it-py`.

Extrai frontmatter YAML, seções hierárquicas, wikilinks/embeds, listas de tarefas,
callouts Obsidian e blocos de código ignorando sintaxe contida em code fences e
código inline.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.front_matter import front_matter_plugin
from mdit_py_plugins.tasklists import tasklists_plugin

LOGGER = logging.getLogger(__name__)

WIKILINK_PATTERN = re.compile(
    r"(!?)\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]"
)
EXACT_WIKILINK_PATTERN = re.compile(
    r"^(!?)\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]$"
)
CALLOUT_HEADER_PATTERN = re.compile(r"^\[!([A-Za-z0-9_-]+)\][+-]?\s*(.*)$")
TOP_LEVEL_FENCE_PATTERN = re.compile(r"^(?:```|~~~)", re.MULTILINE)

__all__ = [
    "CodeBlock",
    "MarkdownSection",
    "MarkdownTask",
    "ObsidianCallout",
    "ObsidianDocument",
    "ObsidianLink",
    "create_body_parser",
    "create_obsidian_parser",
    "extract_obsidian_frontmatter",
    "parse_obsidian_markdown",
    "parse_obsidian_wikilink",
    "slugify_heading",
    "strip_obsidian_wikilink",
]


@dataclass(frozen=True, slots=True)
class ObsidianLink:
    """Referência wikilink ou embed Obsidian extraída de conteúdo Markdown."""

    target: str
    heading: str = ""
    alias: str = ""
    is_embed: bool = False
    section: str = ""


@dataclass(frozen=True, slots=True)
class MarkdownTask:
    """Item de checklist Markdown (`- [ ]` ou `- [x]`) fora de blocos de código."""

    checked: bool
    text: str
    section: str = ""


@dataclass(frozen=True, slots=True)
class ObsidianCallout:
    """Callout Obsidian (`> [!KIND] título`) extraído fora de blocos de código."""

    kind: str
    title: str
    body: str
    section: str = ""


@dataclass(frozen=True, slots=True)
class CodeBlock:
    """Bloco de código fenced ou indentado preservando linguagem e seção."""

    language: str
    content: str
    section: str = ""


@dataclass(frozen=True, slots=True)
class MarkdownSection:
    """Seção hierárquica de heading Markdown com conteúdo direto e subseções."""

    level: int
    title: str
    slug: str
    content: str
    subsections: list[MarkdownSection] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ObsidianDocument:
    """Representação AST estruturada de um documento Obsidian Markdown."""

    frontmatter: dict[str, Any]
    body: str
    sections: list[MarkdownSection] = field(default_factory=list)
    wikilinks: list[ObsidianLink] = field(default_factory=list)
    tasks: list[MarkdownTask] = field(default_factory=list)
    callouts: list[ObsidianCallout] = field(default_factory=list)
    code_blocks: list[CodeBlock] = field(default_factory=list)


@dataclass(slots=True)
class SectionBuilder:
    """Acumulador mutável usado durante a construção da árvore de seções."""

    level: int
    title: str
    slug: str
    content_lines: list[str] = field(default_factory=list)
    subsections: list[SectionBuilder] = field(default_factory=list)


@dataclass(slots=True)
class ParseAccumulator:
    """Estado mutável linear do percorredor de tokens `markdown-it-py`."""

    root_sections: list[SectionBuilder] = field(default_factory=list)
    section_stack: list[SectionBuilder] = field(default_factory=list)
    wikilinks: list[ObsidianLink] = field(default_factory=list)
    tasks: list[MarkdownTask] = field(default_factory=list)
    callouts: list[ObsidianCallout] = field(default_factory=list)
    code_blocks: list[CodeBlock] = field(default_factory=list)
    in_task_item: bool = False


def create_obsidian_parser() -> MarkdownIt:
    """Cria parser `markdown-it-py` completo com frontmatter e tasklists."""
    return MarkdownIt("commonmark").use(front_matter_plugin).use(tasklists_plugin)


def create_body_parser() -> MarkdownIt:
    """Cria parser `markdown-it-py` para o corpo sem re-interpretar frontmatter."""
    return MarkdownIt("commonmark").use(tasklists_plugin)


def slugify_heading(title: str) -> str:
    """Gera slug URL-safe determinístico a partir do título de um heading.

    Args:
        title: Texto original do heading Markdown.

    Returns:
        Slug em minúsculas separado por hífens.
    """
    normalized = unicodedata.normalize("NFKD", title)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^\w\s-]", "", ascii_text.strip().lower())
    slug = re.sub(r"[-\s]+", "-", cleaned).strip("-")
    return slug or "section"


def parse_obsidian_wikilink(raw: str) -> ObsidianLink | None:
    """Parseia uma string Obsidian wikilink/embed em `ObsidianLink`.

    Suporta `[[target]]`, `[[target#heading]]`, `[[target|alias]]`,
    `[[target#heading|alias]]` e `![[embed]]`.

    Args:
        raw: Expressão candidata completa.

    Returns:
        Instância de `ObsidianLink` ou `None` quando não corresponder ao formato.
    """
    match = EXACT_WIKILINK_PATTERN.match(raw.strip())
    if not match:
        return None
    target = match.group(2).strip()
    if not target:
        return None
    return ObsidianLink(
        target=target,
        heading=(match.group(3) or "").strip(),
        alias=(match.group(4) or "").strip(),
        is_embed=bool(match.group(1)),
    )


def strip_obsidian_wikilink(value: str) -> str:
    """Remove delimitadores Obsidian `[[...]]`, `![[...]]`, âncoras e aliases.

    Args:
        value: Identificador bruto possivelmente formatado como wikilink.

    Returns:
        Apenas o alvo limpo do wikilink ou `value.strip()`.
    """
    cleaned = value.strip()
    link = parse_obsidian_wikilink(cleaned)
    if link is not None:
        return link.target
    return cleaned


def extract_obsidian_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extrai frontmatter YAML via token AST `front_matter` do `markdown-it-py`.

    Garante que delimitadores `---` dentro de blocos de código não sejam
    confundidos com frontmatter e trata erros YAML retornando `({}, text)`.

    Args:
        text: Conteúdo integral do documento Markdown.

    Returns:
        Tupla `(frontmatter_dict, corpo_sem_frontmatter)`.
    """
    if not text:
        return {}, text
    tokens = create_obsidian_parser().parse(text)
    if not tokens or tokens[0].type != "front_matter":
        return {}, text

    fm_token = tokens[0]
    yaml_block = fm_token.content
    if TOP_LEVEL_FENCE_PATTERN.search(yaml_block):
        return {}, text

    lines = text.splitlines()
    end_line = fm_token.map[1] if fm_token.map is not None else len(lines)
    body = "\n".join(lines[end_line:])
    try:
        parsed = yaml.safe_load(yaml_block)
    except yaml.YAMLError as exc:
        LOGGER.warning("Invalid YAML frontmatter ignored: %s", exc)
        return {}, text

    if isinstance(parsed, dict):
        return parsed, body
    return {}, body


def current_section_title(acc: ParseAccumulator) -> str:
    """Retorna o título do heading ativo ou string vazia fora de seções."""
    return acc.section_stack[-1].title if acc.section_stack else ""


def extract_inline_plain_text(token: Token, skip_html: bool = False) -> str:
    """Extrai texto visível de um token `inline` preservando quebras suaves."""
    if not token.children:
        return token.content
    parts: list[str] = []
    for child in token.children:
        if skip_html and child.type == "html_inline":
            continue
        if child.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        else:
            parts.append(child.content)
    return "".join(parts)


def extract_wikilinks_from_inline(token: Token, section: str) -> list[ObsidianLink]:
    """Extrai wikilinks e embeds de um token `inline`, ignorando `code_inline`."""
    if not token.children:
        return [
            build_link_from_match(match, section)
            for match in WIKILINK_PATTERN.finditer(token.content)
        ]

    segments: list[str] = []
    buffer: list[str] = []
    for child in token.children:
        if child.type in {"code_inline", "html_inline"}:
            if buffer:
                segments.append("".join(buffer))
                buffer.clear()
            continue
        if child.type in {"softbreak", "hardbreak"}:
            buffer.append("\n")
        else:
            buffer.append(child.content)
    if buffer:
        segments.append("".join(buffer))

    links: list[ObsidianLink] = []
    for segment in segments:
        links.extend(
            build_link_from_match(match, section)
            for match in WIKILINK_PATTERN.finditer(segment)
        )
    return links


def build_link_from_match(match: re.Match[str], section: str) -> ObsidianLink:
    """Constrói um `ObsidianLink` a partir de um match de `WIKILINK_PATTERN`."""
    return ObsidianLink(
        target=match.group(2).strip(),
        heading=(match.group(3) or "").strip(),
        alias=(match.group(4) or "").strip(),
        is_embed=bool(match.group(1)),
        section=section,
    )


def register_heading(
    acc: ParseAccumulator,
    level: int,
    title: str,
) -> None:
    """Insere um novo heading na pilha hierárquica de seções do documento."""
    while acc.section_stack and acc.section_stack[-1].level >= level:
        acc.section_stack.pop()
    builder = SectionBuilder(
        level=level,
        title=title,
        slug=slugify_heading(title),
    )
    if acc.section_stack:
        acc.section_stack[-1].subsections.append(builder)
    else:
        acc.root_sections.append(builder)
    acc.section_stack.append(builder)


def record_inline_content(acc: ParseAccumulator, token: Token) -> None:
    """Processa links, tarefa ativa e conteúdo de seção de um token `inline`."""
    section = current_section_title(acc)
    acc.wikilinks.extend(extract_wikilinks_from_inline(token, section))

    if acc.in_task_item:
        checked = is_task_inline_checked(token)
        task_text = extract_inline_plain_text(token, skip_html=True).strip()
        acc.tasks.append(MarkdownTask(checked=checked, text=task_text, section=section))
        acc.in_task_item = False
        if acc.section_stack and task_text:
            acc.section_stack[-1].content_lines.append(task_text)
        return

    plain_text = extract_inline_plain_text(token).strip()
    if acc.section_stack and plain_text:
        acc.section_stack[-1].content_lines.append(plain_text)


def is_task_inline_checked(token: Token) -> bool:
    """Identifica se o checkbox HTML gerado pelo `tasklists_plugin` está marcado."""
    if not token.children:
        return False
    return any(
        child.type == "html_inline" and "checked" in child.content
        for child in token.children
    )


def find_matching_blockquote_close(tokens: list[Token], start_idx: int) -> int:
    """Localiza o índice do `blockquote_close` correspondente a `start_idx`."""
    depth = 0
    for idx in range(start_idx, len(tokens)):
        token_type = tokens[idx].type
        if token_type == "blockquote_open":
            depth += 1
        elif token_type == "blockquote_close":
            depth -= 1
            if depth == 0:
                return idx
    return len(tokens) - 1


def extract_callout_from_slice(
    slice_tokens: list[Token],
    section: str,
) -> ObsidianCallout | None:
    """Extrai um `ObsidianCallout` quando o primeiro parágrafo inicia com `[!KIND]`."""
    inline_tokens = [tok for tok in slice_tokens if tok.type == "inline"]
    if not inline_tokens:
        return None
    first_text = extract_inline_plain_text(inline_tokens[0])
    first_lines = first_text.split("\n")
    header_match = CALLOUT_HEADER_PATTERN.match(first_lines[0].strip())
    if not header_match:
        return None

    kind = header_match.group(1).upper()
    title = header_match.group(2).strip()
    body_parts = [line.strip() for line in first_lines[1:] if line.strip()]
    for extra_tok in inline_tokens[1:]:
        extra_text = extract_inline_plain_text(extra_tok).strip()
        if extra_text:
            body_parts.append(extra_text)
    return ObsidianCallout(
        kind=kind,
        title=title,
        body="\n".join(body_parts),
        section=section,
    )


def process_blockquote_token(
    tokens: list[Token],
    start_idx: int,
    acc: ParseAccumulator,
) -> int:
    """Processa um bloco `blockquote`, registrando callouts, links e conteúdo."""
    end_idx = find_matching_blockquote_close(tokens, start_idx)
    slice_tokens = tokens[start_idx + 1 : end_idx]
    section = current_section_title(acc)
    callout = extract_callout_from_slice(slice_tokens, section)
    if callout is not None:
        acc.callouts.append(callout)
    for tok in slice_tokens:
        if tok.type == "inline":
            acc.wikilinks.extend(extract_wikilinks_from_inline(tok, section))
            plain = extract_inline_plain_text(tok).strip()
            if acc.section_stack and plain:
                acc.section_stack[-1].content_lines.append(plain)
        elif tok.type in {"fence", "code_block"}:
            record_code_block(acc, tok)
    return end_idx + 1


def record_code_block(acc: ParseAccumulator, token: Token) -> None:
    """Registra um token `fence` ou `code_block` sem interpretar seu conteúdo."""
    info = token.info.strip()
    language = info.split()[0] if info else ""
    acc.code_blocks.append(
        CodeBlock(
            language=language,
            content=token.content,
            section=current_section_title(acc),
        )
    )


def freeze_section(builder: SectionBuilder) -> MarkdownSection:
    """Converte um `SectionBuilder` mutável em `MarkdownSection` congelado."""
    return MarkdownSection(
        level=builder.level,
        title=builder.title,
        slug=builder.slug,
        content="\n".join(builder.content_lines).strip(),
        subsections=[freeze_section(child) for child in builder.subsections],
    )


def dispatch_body_token(
    tokens: list[Token],
    idx: int,
    acc: ParseAccumulator,
) -> int:
    """Processa o token na posição `idx` e retorna o próximo índice a visitar."""
    token = tokens[idx]
    if token.type == "heading_open":
        level = int(token.tag[1:]) if token.tag.startswith("h") else 1
        has_inline = idx + 1 < len(tokens) and tokens[idx + 1].type == "inline"
        title = (
            extract_inline_plain_text(tokens[idx + 1]).strip() if has_inline else ""
        )
        register_heading(acc, level, title)
        return idx + 3
    if token.type == "blockquote_open":
        return process_blockquote_token(tokens, idx, acc)
    if token.type == "list_item_open":
        item_class = str(token.attrs.get("class") or "")
        acc.in_task_item = "task-list-item" in item_class
        return idx + 1
    if token.type in {"fence", "code_block"}:
        record_code_block(acc, token)
        return idx + 1
    if token.type == "inline":
        record_inline_content(acc, token)
    return idx + 1


def parse_obsidian_markdown(text: str) -> ObsidianDocument:
    """Parseia um documento Obsidian Markdown em estrutura AST tipada.

    Args:
        text: Conteúdo Markdown bruto.

    Returns:
        Instância de `ObsidianDocument` com frontmatter, seções, links, tarefas,
        callouts e blocos de código isolados.
    """
    frontmatter, body = extract_obsidian_frontmatter(text)
    tokens = create_body_parser().parse(body) if body else []
    acc = ParseAccumulator()
    idx = 0
    total = len(tokens)

    while idx < total:
        idx = dispatch_body_token(tokens, idx, acc)

    return ObsidianDocument(
        frontmatter=frontmatter,
        body=body,
        sections=[freeze_section(sec) for sec in acc.root_sections],
        wikilinks=acc.wikilinks,
        tasks=acc.tasks,
        callouts=acc.callouts,
        code_blocks=acc.code_blocks,
    )
