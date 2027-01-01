"""Testes unitários Red-phase para o parser Obsidian Markdown (CHG-021)."""

import importlib
from pathlib import Path
from typing import Any

import pytest

from harness_state import capability_manifest, mcp_server
from harness_state.models import ChangeProposal
from harness_state.runtimes.pydantic_validator import (
    PydanticValidatorConfig,
    PydanticValidatorRunner,
    ValidationVerdict,
)
from harness_state.spec import proposals


def load_obsidian_markdown_module() -> Any:
    """Carrega dinamicamente o módulo `harness_state.obsidian_markdown`."""
    return importlib.import_module("harness_state.obsidian_markdown")


def load_obsidian_sensor_module() -> Any:
    """Carrega dinamicamente o módulo `harness_state.sensors.obsidian_sensor`."""
    return importlib.import_module("harness_state.sensors.obsidian_sensor")


def load_judge_context_module() -> Any:
    """Carrega dinamicamente o módulo `harness_state.spec.judge_context`."""
    return importlib.import_module("harness_state.spec.judge_context")


def build_sample_change_proposal() -> ChangeProposal:
    """Cria uma instância mínima de `ChangeProposal` para testes do Judge."""
    return ChangeProposal(
        change_id="CHG-021",
        change_type="feature",
        status="DRAFT",
        primary_capability="spec-lifecycle",
    )


def build_validator_config() -> PydanticValidatorConfig:
    """Cria configuração local determinística para o `PydanticValidatorRunner`."""
    return PydanticValidatorConfig(
        primary_model="primary-m",
        fallback_model="fallback-m",
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
    )


class PromptCapturingVerdictExecutor:
    """Executor stub que captura prompts enviados ao `VERIFIER`."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, model_name: str, prompt: str) -> ValidationVerdict:
        self.prompts.append(prompt)
        return ValidationVerdict(
            approved=True,
            score=95,
            summary=f"Verificado por {model_name}.",
        )


def write_spec_hub_fixture(
    spec_hub_dir: Path,
    change_markdown: str,
    change_name: str = "CHG-021.md",
    req_markdown: str | None = None,
) -> Path:
    """Cria estrutura mínima de `spec_hub_dir` com capability, REQ e Change."""
    cap_dir = spec_hub_dir / "capabilities" / "bug-lifecycle"
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "capability.yaml").write_text(
        "id: bug-lifecycle\nname: Bug Lifecycle\n",
        encoding="utf-8",
    )
    if req_markdown is not None:
        (cap_dir / "REQ-001.md").write_text(req_markdown, encoding="utf-8")

    active_dir = spec_hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    change_path = active_dir / change_name
    change_path.write_text(change_markdown, encoding="utf-8")
    return change_path


@pytest.mark.spec("REQ-SL-021-01")
def test_parse_obsidian_markdown_extracts_structured_elements() -> None:
    """Business Rule: Parser AST extrai frontmatter, seções, links, tarefas, callouts e código."""
    obsidian_markdown = load_obsidian_markdown_module()
    document = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "primary_capability: spec-lifecycle\n"
        "---\n\n"
        "# Change Proposal\n\n"
        "Introdução do documento.\n\n"
        "## §1 Contexto\n\n"
        "Veja [[capability#REQ-1|Alias]] e ![[REQ-001]].\n\n"
        "- [ ] Pendente\n"
        "- [x] Concluida\n\n"
        "> [!IMPORTANT] Regra Critica\n"
        "> Corpo do callout.\n\n"
        "```python\n"
        "def demo() -> int:\n"
        "    return 1\n"
        "```\n"
    )

    parsed = obsidian_markdown.parse_obsidian_markdown(document)

    assert parsed.frontmatter["type"] == "change"
    assert parsed.frontmatter["change_id"] == "CHG-021"
    assert not parsed.body.lstrip().startswith("---")
    assert "change_id: CHG-021" not in parsed.body

    assert len(parsed.sections) == 1
    top_section = parsed.sections[0]
    assert top_section.level == 1
    assert top_section.title == "Change Proposal"
    assert top_section.slug
    assert "Introdução do documento." in top_section.content
    assert len(top_section.subsections) == 1

    sub_section = top_section.subsections[0]
    assert sub_section.level == 2
    assert sub_section.title == "§1 Contexto"
    assert sub_section.slug
    assert "Veja" in sub_section.content

    assert len(parsed.wikilinks) == 2
    regular_link = next(link for link in parsed.wikilinks if not link.is_embed)
    embed_link = next(link for link in parsed.wikilinks if link.is_embed)
    assert regular_link.target == "capability"
    assert regular_link.heading == "REQ-1"
    assert regular_link.alias == "Alias"
    assert regular_link.section == "§1 Contexto"
    assert embed_link.target == "REQ-001"
    assert embed_link.section == "§1 Contexto"

    assert len(parsed.tasks) == 2
    unchecked = next(task for task in parsed.tasks if not task.checked)
    checked = next(task for task in parsed.tasks if task.checked)
    assert unchecked.text == "Pendente"
    assert unchecked.section == "§1 Contexto"
    assert checked.text == "Concluida"
    assert checked.section == "§1 Contexto"

    assert len(parsed.callouts) == 1
    callout = parsed.callouts[0]
    assert callout.kind.upper() == "IMPORTANT"
    assert callout.title == "Regra Critica"
    assert "Corpo do callout." in callout.body
    assert callout.section == "§1 Contexto"

    assert len(parsed.code_blocks) == 1
    block = parsed.code_blocks[0]
    assert block.language == "python"
    assert "def demo() -> int:" in block.content
    assert block.section == "§1 Contexto"


@pytest.mark.spec("REQ-SL-021-01")
def test_parse_obsidian_markdown_isolates_code_fences_and_inline_code() -> None:
    """Business Rule: Sintaxe dentro de code fences ou código inline é ignorada pelo parser."""
    obsidian_markdown = load_obsidian_markdown_module()
    document = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "---\n\n"
        "# Secao Real\n\n"
        "Texto com `[[inline-code]]`, `![[inline-embed]]` e [[link-real]].\n\n"
        "```markdown\n"
        "---\n"
        "fake: true\n"
        "---\n"
        "# falso heading\n"
        "[[falso-link]]\n"
        "![[falso-embed]]\n"
        "- [ ] falsa task\n"
        "> [!WARNING] falso callout\n"
        "```\n"
    )

    parsed = obsidian_markdown.parse_obsidian_markdown(document)

    assert parsed.frontmatter == {"type": "change", "change_id": "CHG-021"}
    section_titles = [section.title for section in parsed.sections]
    assert section_titles == ["Secao Real"]
    assert all(
        sub.title != "falso heading"
        for section in parsed.sections
        for sub in section.subsections
    )
    assert [link.target for link in parsed.wikilinks] == ["link-real"]
    assert parsed.tasks == []
    assert parsed.callouts == []
    assert len(parsed.code_blocks) == 1
    assert parsed.code_blocks[0].language == "markdown"
    assert "# falso heading" in parsed.code_blocks[0].content


@pytest.mark.spec("REQ-SL-021-01")
@pytest.mark.parametrize(
    ("raw", "expected_target", "expected_heading", "expected_alias", "is_embed"),
    [
        ("[[cap]]", "cap", "", "", False),
        ("[[cap#sec]]", "cap", "sec", "", False),
        ("[[cap|Alias]]", "cap", "", "Alias", False),
        ("[[cap#sec|Alias]]", "cap", "sec", "Alias", False),
        ("![[REQ-01]]", "REQ-01", "", "", True),
    ],
)
def test_parse_and_strip_obsidian_wikilink_variants(
    raw: str,
    expected_target: str,
    expected_heading: str,
    expected_alias: str,
    is_embed: bool,
) -> None:
    """Business Rule: Helpers de wikilink parseiam e normalizam âncoras, aliases e embeds."""
    obsidian_markdown = load_obsidian_markdown_module()

    link = obsidian_markdown.parse_obsidian_wikilink(raw)

    assert link.target == expected_target
    assert (link.heading or "") == expected_heading
    assert (link.alias or "") == expected_alias
    assert link.is_embed is is_embed
    assert obsidian_markdown.strip_obsidian_wikilink(raw) == expected_target


@pytest.mark.spec("REQ-CR-021-01")
def test_unified_wikilink_stripping_agrees_across_modules() -> None:
    """Business Rule: Wrappers legados concordam ao remover âncoras, aliases e embeds Obsidian."""
    assert capability_manifest.strip_wikilink("[[target#anchor|Alias]]") == "target"
    assert mcp_server.normalize_capability_id("[[target#anchor|Alias]]") == "target"
    assert capability_manifest.strip_wikilink("![[REQ-001]]") == "REQ-001"
    assert mcp_server.normalize_capability_id("![[REQ-001]]") == "REQ-001"


@pytest.mark.spec("REQ-CR-021-01")
def test_unified_frontmatter_extraction_ignores_code_fence_delimiters() -> None:
    """Business Rule: Extratores de frontmatter ignoram `---` contido em blocos de código."""
    valid_doc = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "---\n\n"
        "```markdown\n"
        "---\n"
        "fake: true\n"
        "---\n"
        "```\n"
    )
    unclosed_with_fence_doc = (
        "---\n"
        "type: change\n"
        "summary: exemplo\n"
        "```markdown\n"
        "---\n"
        "fake: true\n"
        "---\n"
        "```\n"
    )

    prop_fm, prop_body = proposals.extract_yaml_frontmatter(valid_doc)
    cap_fm, cap_body = capability_manifest.extract_markdown_frontmatter(valid_doc)
    assert prop_fm == cap_fm == {"type": "change", "change_id": "CHG-021"}
    assert prop_body == cap_body
    assert "fake: true" in prop_body

    prop_unclosed, prop_unclosed_body = proposals.extract_yaml_frontmatter(
        unclosed_with_fence_doc
    )
    cap_unclosed, cap_unclosed_body = capability_manifest.extract_markdown_frontmatter(
        unclosed_with_fence_doc
    )
    assert prop_unclosed == cap_unclosed == {}
    assert prop_unclosed_body == cap_unclosed_body


@pytest.mark.spec("REQ-CR-021-01")
def test_obsidian_sensor_passes_valid_change_document(tmp_path: Path) -> None:
    """Business Rule: Sensor Obsidian aprova documento válido ignorando links falsos em código."""
    obsidian_sensor = load_obsidian_sensor_module()
    change_md = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "---\n\n"
        "## §1 Contexto\n\n"
        "Depende de [[bug-lifecycle]] e ![[REQ-001]].\n\n"
        "```markdown\n"
        "[[falso-link]]\n"
        "![[REQ-999]]\n"
        "```\n\n"
        "## §3.5 Governança de Prompts\n\n"
        "Sem alterações de prompt.\n"
    )
    req_md = "---\nreq_id: REQ-001\n---\n\n# Requisito 001\n"
    change_path = write_spec_hub_fixture(tmp_path, change_md, req_markdown=req_md)

    report = obsidian_sensor.validate_obsidian_spec_document(
        change_path,
        tmp_path,
        required_sections=["§1 Contexto", "§3.5 Governança de Prompts"],
    )

    assert report.passed is True
    assert report.findings == []


@pytest.mark.spec("REQ-CR-021-01")
def test_obsidian_sensor_reports_orphan_links_embeds_and_missing_sections(
    tmp_path: Path,
) -> None:
    """Business Rule: Sensor Obsidian reprova wikilink órfão, embed órfão e seção ausente."""
    obsidian_sensor = load_obsidian_sensor_module()
    change_md = (
        "---\n"
        "type: change\n"
        "change_id: CHG-022\n"
        "---\n\n"
        "## §1 Contexto\n\n"
        "Referência inválida [[nao-existe]] e embed ![[REQ-999]].\n"
    )
    change_path = write_spec_hub_fixture(
        tmp_path,
        change_md,
        change_name="CHG-022.md",
    )

    report = obsidian_sensor.validate_obsidian_spec_document(
        change_path,
        tmp_path,
        required_sections=["§1 Contexto", "§3.5 Governança de Prompts"],
    )

    assert report.passed is False
    finding_kinds = {finding.kind for finding in report.findings}
    assert "ORPHAN_WIKILINK" in finding_kinds
    assert "ORPHAN_EMBED" in finding_kinds
    assert "MISSING_SECTION" in finding_kinds


@pytest.mark.spec("REQ-QG-021-01")
def test_build_structured_judge_spec_context_resolves_embeds_callouts_and_gherkin(
    tmp_path: Path,
) -> None:
    """Business Rule: Contexto do Judge resolve frontmatter, embeds REQ-*, callouts e Gherkin."""
    judge_context = load_judge_context_module()
    req_md = (
        "---\n"
        "req_id: REQ-001\n"
        "capability: bug-lifecycle\n"
        "---\n\n"
        "# Requisito de Rastreabilidade\n\n"
        "Todo bug deve ter teste fail-first.\n\n"
        "```gherkin\n"
        "Scenario: Bug sem teste\n"
        "  Given um bug reportado\n"
        "  When o gate roda\n"
        "  Then o PR é bloqueado\n"
        "```\n"
    )
    change_md = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "primary_capability: bug-lifecycle\n"
        "---\n\n"
        "## §1 Contexto\n\n"
        "![[REQ-001]]\n\n"
        "> [!IMPORTANT] Restricao\n"
        "> Nunca mascarar erros.\n"
    )
    change_path = write_spec_hub_fixture(tmp_path, change_md, req_markdown=req_md)

    context = judge_context.build_structured_judge_spec_context(change_path, tmp_path)

    assert "CHG-021" in context
    assert "bug-lifecycle" in context
    assert "Todo bug deve ter teste fail-first." in context
    assert "Restricao" in context
    assert "Nunca mascarar erros." in context
    assert "Scenario: Bug sem teste" in context
    assert "Given um bug reportado" in context


@pytest.mark.spec("REQ-QG-021-01")
def test_validator_verify_change_injects_structured_spec_context_before_diff(
    tmp_path: Path,
) -> None:
    """Business Rule: `verify_change` injeta contexto estruturado da spec antes do diff unificado."""
    req_md = (
        "---\n"
        "req_id: REQ-001\n"
        "capability: bug-lifecycle\n"
        "---\n\n"
        "Regra normativa resolvida do REQ-001.\n"
    )
    change_md = (
        "---\n"
        "type: change\n"
        "change_id: CHG-021\n"
        "primary_capability: bug-lifecycle\n"
        "---\n\n"
        "## §1 Contexto\n\n"
        "Veja [[REQ-001]].\n"
    )
    spec_hub_dir = tmp_path / "spec-hub"
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir(parents=True, exist_ok=True)
    change_path = write_spec_hub_fixture(spec_hub_dir, change_md, req_markdown=req_md)

    recorder = PromptCapturingVerdictExecutor()
    runner = PydanticValidatorRunner(
        config=build_validator_config(),
        verdict_executor=recorder,
    )

    verdict = runner.verify_change(
        build_sample_change_proposal(),
        "Brief base.",
        spoke_dir,
        diff="diff --git a/x.py b/x.py\n+x = 1",
        change_path=change_path,
        spec_hub_dir=spec_hub_dir,
    )

    assert verdict.approved is True
    assert len(recorder.prompts) == 1
    prompt = recorder.prompts[0]
    diff_marker_idx = prompt.index("Unified diff:")
    assert prompt.index("CHG-021") < diff_marker_idx
    assert prompt.index("Regra normativa resolvida do REQ-001.") < diff_marker_idx


@pytest.mark.spec("REQ-QG-021-01")
def test_validator_verify_change_without_change_path_is_backwards_compatible(
    tmp_path: Path,
) -> None:
    """Business Rule: `verify_change` sem `change_path` mantém compatibilidade retroativa."""
    recorder = PromptCapturingVerdictExecutor()
    runner = PydanticValidatorRunner(
        config=build_validator_config(),
        verdict_executor=recorder,
    )

    verdict = runner.verify_change(
        build_sample_change_proposal(),
        "Brief legado.",
        tmp_path,
        diff="diff --git a/x.py b/x.py\n+x = 1",
    )

    assert verdict.approved is True
    assert len(recorder.prompts) == 1
    prompt = recorder.prompts[0]
    assert prompt.index("Brief legado.") < prompt.index("Unified diff:")
