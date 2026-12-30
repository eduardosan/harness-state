"""Testes do bloco canônico de diretrizes Superpowers (SPEC-PROMPT-01 / SDD)."""

from pathlib import Path

import pytest

from harness_state import installer
from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK
from harness_state.installer import install_agent_guidelines

SECTION_MARKERS = (
    "1. **Mandatory Skill Invocation:**",
    "2. **Federated Development Cycle:**",
    "3. **Bug Analysis (Mandatory RCA):**",
    "4. **Spec Location (SSOT):**",
    "5. **Managed Infrastructure (Restricted Remote Access):**",
    "6. **Mandatory Prompt Governance & Sync (Langfuse SSOT):**",
    "7. **No Writes to `main` & Mandatory PR Closure:**",
)


def test_block_delimitado_por_tags_de_managed_block() -> None:
    """Business Rule: o bloco é sempre envolvido pelas marcadores START/END.

    As tags `SUPERPOWERS-HARNESS:START/END` permitem ao instalador
    substituir a seção de forma idempotente em AGENTS.md e CLAUDE.md.
    """
    assert SUPERPOWERS_GUIDELINES_BLOCK.startswith("<!-- SUPERPOWERS-HARNESS:START -->")
    assert SUPERPOWERS_GUIDELINES_BLOCK.endswith("<!-- SUPERPOWERS-HARNESS:END -->")


def test_cada_secao_canonica_aparece_exatamente_uma_vez() -> None:
    """Business Rule: as 5 seções normativas existem uma única vez no bloco.

    Regressão contra a patologia de blocos duplicados anexados por
    migrações anteriores (itens 3/4 repetidos 4x no texto corrompido).
    """
    for marker in SECTION_MARKERS:
        assert SUPERPOWERS_GUIDELINES_BLOCK.count(marker) == 1, marker


def test_block_proibe_mascaramento_de_erros() -> None:
    """Business Rule: as diretrizes vedam try/except e || true como mascaramento.

    A norma de RCA obrigatória precisa estar presente no texto injetado —
    é a regra que governa o comportamento dos agentes no repositório-alvo.
    """
    assert "Error Masking Prohibition" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "except: pass" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "|| true" in SUPERPOWERS_GUIDELINES_BLOCK


def test_block_exige_rca_com_ishikawa_e_5_porques() -> None:
    """Business Rule: diagnóstico de falha exige Ishikawa e 5 Porquês antes do código."""
    assert "Ishikawa Diagram" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "5 Whys" in SUPERPOWERS_GUIDELINES_BLOCK


def test_block_redirecta_spec_para_ssot_federado() -> None:
    """Business Rule: design docs vão no hub federado, não em docs/superpowers.

    Onde o fluxo upstream sugeriria `docs/superpowers/specs/`, a diretriz
    exige `<project>-spec-hub/specs/SPEC-XXX.md` com numeração
    `SPEC-XXX-<slug>.md`.
    """
    assert "docs/superpowers/specs/" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "<project>-spec-hub/specs/SPEC-XXX.md" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "`SPEC-XXX-<slug>.md`" in SUPERPOWERS_GUIDELINES_BLOCK


def test_block_exige_mapeamento_e_sync_de_prompts_langfuse() -> None:
    """Business Rule: as diretrizes exigem mapeamento de prompts e sincronização no Langfuse.

    A regra garante que os agentes declarem prompts nas specs, salvem como
    draft durante a onda e sincronizem para production no fechamento.
    """
    assert "Mandatory Prompt Governance & Sync (Langfuse SSOT)" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "prompts:" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "`draft` in Langfuse" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "`production` in Langfuse" in SUPERPOWERS_GUIDELINES_BLOCK


def test_installer_reusa_a_mesma_constante_canonica() -> None:
    """Business Rule: installer e guidelines compartilham UMA única fonte da verdade.

    Duplicar o texto do bloco em dois módulos cria drift silencioso entre o
    que é instalável e o que é canônico; o re-export preserva a identidade.
    """
    assert installer.SUPERPOWERS_GUIDELINES_BLOCK is SUPERPOWERS_GUIDELINES_BLOCK


def test_install_agent_guidelines_cria_arquivos_idempotentemente(
    tmp_path: Path,
) -> None:
    """Business Rule: injeção em AGENTS.md/CLAUDE.md não duplica o bloco.

    A segunda execução não deve alterar os arquivos (upsert entre as tags
    START/END), preservando conteúdo pré-existente fora da seção gerenciada.
    """
    (tmp_path / "AGENTS.md").write_text("# Guia\n\ncorpo existente\n", encoding="utf-8")

    updated = install_agent_guidelines(tmp_path)
    assert "AGENTS.md" in updated
    assert "CLAUDE.md" in updated

    agents_text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_text.startswith("# Guia")
    assert "corpo existente" in agents_text
    assert agents_text.count("<!-- SUPERPOWERS-HARNESS:START -->") == 1

    second = install_agent_guidelines(tmp_path)
    assert second == []
    again = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert again == agents_text


@pytest.mark.spec("REQ-AR-01")
def test_guidelines_block_compact_mcp_first() -> None:
    """Business Rule: Bloco de diretrizes injetado deve ter no máximo 25 linhas, ser MCP-first e delegar papéis."""
    lines = SUPERPOWERS_GUIDELINES_BLOCK.splitlines()
    assert len(lines) <= 25, f"Esperado <= 25 linhas, encontrado {len(lines)}"
    assert "harness-mcp" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "workspace-sync" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "harness workspace sync" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "CODER" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "RCA_INVESTIGATOR" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "IDIOM_REVIEWER" in SUPERPOWERS_GUIDELINES_BLOCK


def test_block_proibe_escrever_na_main_e_exige_pr() -> None:
    """Business Rule: diretrizes proíbem escrever na main e exigem finalizar com PR."""
    assert "Never write/edit files, commit, push, or merge directly to `main`." in SUPERPOWERS_GUIDELINES_BLOCK
    assert "gh pr create" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "git push -u origin" in SUPERPOWERS_GUIDELINES_BLOCK
    assert "dedicated branch" in SUPERPOWERS_GUIDELINES_BLOCK
