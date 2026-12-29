"""Reconciliação reversa de blocos H2/H3 spoke-para-hub e marcação de subtarefas."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from harness_state.spec.lifecycle import extract_yaml_frontmatter

__all__ = [
    "SpecSyncOutcome",
    "find_matching_spoke_contract_h3",
    "find_matching_spoke_scope_h3",
    "format_pr_reference",
    "is_matching_subtask_line",
    "mark_single_subtask_line",
    "mark_subtask_completed_in_spec_file",
    "mark_subtask_completed_in_spec_text",
    "reconcile_contracts_h2_block",
    "reconcile_gherkin_h2_block",
    "reconcile_scope_h2_block",
    "reconcile_single_hub_h2_block",
    "sync_spoke_spec_to_hub",
]


def is_matching_subtask_line(
    line: str,
    task_id: str,
    repo: str,
) -> bool:
    """Verifica se uma linha de checklist corresponde à subtarefa informada.

    Args:
        line: Linha de texto da especificação.
        task_id: Identificador da tarefa (ex: `task-2` ou `2`).
        repo: Slug do repositório (ex: `eduardosan/harness-state`).

    Returns:
        True se a linha corresponder à subtarefa.
    """
    stripped = line.strip()
    if not stripped.startswith(("- [ ]", "- [x]", "- [X]")):
        return False

    short_id = task_id.removeprefix("task-").strip()
    if short_id and re.search(
        rf"\*\*Sub-tarefa\s*{re.escape(short_id)}\b", stripped, re.IGNORECASE
    ):
        return True

    if repo:
        clean_repo = repo.strip()
        short_repo = clean_repo.split("/")[-1]
        if f"`{clean_repo}`" in stripped or f"`{short_repo}`" in stripped:
            return True

    return False

def mark_subtask_completed_in_spec_file(
    spec_file: Path,
    task_id: str = "",
    repo: str = "",
    pr_number: int | None = None,
    pr_url: str | None = None,
) -> bool:
    """Atualiza o arquivo Markdown da spec marcando a subtarefa como `[x]`.

    Args:
        spec_file: Caminho do arquivo de especificação.
        task_id: Identificador da subtarefa (ex: `task-1`).
        repo: Nome ou slug do repositório alvo.
        pr_number: Número opcional do Pull Request.
        pr_url: URL opcional do Pull Request.

    Returns:
        True se o arquivo existia e foi modificado, False caso contrário.
    """
    if not spec_file.is_file():
        return False

    original_text = spec_file.read_text(encoding="utf-8")
    updated_text = mark_subtask_completed_in_spec_text(
        content=original_text,
        task_id=task_id,
        repo=repo,
        pr_number=pr_number,
        pr_url=pr_url,
    )

    if updated_text != original_text:
        spec_file.write_text(updated_text, encoding="utf-8")
        return True

    return False

def mark_subtask_completed_in_spec_text(
    content: str,
    task_id: str = "",
    repo: str = "",
    pr_number: int | None = None,
    pr_url: str | None = None,
) -> str:
    """Marca o checkbox da subtarefa como `[x]` no corpo Markdown da spec.

    Args:
        content: Conteúdo completo do arquivo Markdown da especificação.
        task_id: Identificador da subtarefa (ex: `task-1`).
        repo: Nome ou slug do repositório alvo.
        pr_number: Número opcional do Pull Request.
        pr_url: URL opcional do Pull Request.

    Returns:
        Conteúdo atualizado com a subtarefa marcada como concluída.
    """
    lines = content.splitlines(keepends=True)
    new_lines: list[str] = []
    marked = False

    for line in lines:
        if not marked and is_matching_subtask_line(line, task_id, repo):
            new_lines.append(mark_single_subtask_line(line, pr_number, pr_url))
            marked = True
        else:
            new_lines.append(line)

    return "".join(new_lines)

@dataclass
class SpecSyncOutcome:
    """Resultado da sincronização reversa de uma sub-spec para o spec-hub."""

    success: bool
    spec_id: str
    repo: str
    updated_sections: list[str]
    message: str

def sync_spoke_spec_to_hub(
    spoke_spec_path: Path,
    hub_spec_path: Path,
) -> SpecSyncOutcome:
    """Sincroniza alterações da sub-spec de um spoke de volta para a spec do spec-hub.

    Args:
        spoke_spec_path: Caminho da sub-spec salva no repositório spoke.
        hub_spec_path: Caminho da spec principal no spec-hub.

    Returns:
        Instância de SpecSyncOutcome detalhando o resultado da reconciliação.
    """
    if not spoke_spec_path.is_file():
        return SpecSyncOutcome(
            success=False,
            spec_id="",
            repo="",
            updated_sections=[],
            message=f"Arquivo de sub-spec não encontrado: {spoke_spec_path}",
        )
    if not hub_spec_path.is_file():
        return SpecSyncOutcome(
            success=False,
            spec_id="",
            repo="",
            updated_sections=[],
            message=f"Arquivo da spec do hub não encontrado: {hub_spec_path}",
        )

    spoke_text = spoke_spec_path.read_text(encoding="utf-8")
    spoke_frontmatter, spoke_body = extract_yaml_frontmatter(spoke_text)

    hub_text = hub_spec_path.read_text(encoding="utf-8")
    hub_frontmatter, hub_body = extract_yaml_frontmatter(hub_text)

    spec_id = str(
        spoke_frontmatter.get("spec_id") or hub_frontmatter.get("spec_id") or ""
    )
    repo_name = str(spoke_frontmatter.get("repo") or "")
    short_repo = repo_name.split("/")[-1]
    updated_sections: list[str] = []

    spoke_sections = {
        sec.strip().splitlines()[0].strip(): sec.strip()
        for sec in re.split(r"\n(?=##\s+)", "\n" + spoke_body)
        if sec.strip().startswith("## ")
    }

    hub_h2_blocks = re.split(r"\n(?=##\s+)", "\n" + hub_body)
    new_hub_h2_blocks = [
        reconcile_single_hub_h2_block(
            block.strip(), spoke_sections, repo_name, short_repo, updated_sections
        )
        for block in hub_h2_blocks
        if block.strip()
    ]

    hub_frontmatter_yaml = yaml.safe_dump(
        hub_frontmatter, sort_keys=False, allow_unicode=True
    ).strip()
    new_hub_body = "\n\n".join(new_hub_h2_blocks).strip()
    new_hub_content = f"---\n{hub_frontmatter_yaml}\n---\n\n{new_hub_body}\n"

    hub_spec_path.write_text(new_hub_content, encoding="utf-8")

    return SpecSyncOutcome(
        success=True,
        spec_id=spec_id,
        repo=repo_name,
        updated_sections=updated_sections,
        message=f"Spec {spec_id} reconciliada com sucesso no spec-hub.",
    )

def find_matching_spoke_contract_h3(
    h_sub_title: str,
    spoke_h3s: list[str],
    short_repo: str,
) -> str | None:
    """Encontra a subseção H3 de contrato correspondente no spoke.

    Args:
        h_sub_title: Primeira linha em minúsculas da subseção do hub.
        spoke_h3s: Subseções H3 de contrato do spoke.
        short_repo: Nome simples do repositório spoke.

    Returns:
        Texto da subseção H3 correspondente no spoke ou None.
    """
    for s_sub in spoke_h3s:
        s_title = s_sub.splitlines()[0].lower()
        prefix_match = (
            s_title.split(":")[0].strip() == h_sub_title.split(":")[0].strip()
            if ":" in s_title and ":" in h_sub_title
            else False
        )
        term_match = short_repo.lower() in s_title and short_repo.lower() in h_sub_title
        if prefix_match or term_match:
            return s_sub
    return None

def reconcile_contracts_h2_block(
    block_stripped: str,
    spoke_sections: dict[str, str],
    short_repo: str,
    updated_sections: list[str],
) -> str:
    """Reconcilia a seção H2 de Contratos de Interface entre spoke e hub.

    Args:
        block_stripped: Bloco H2 atual no spec-hub.
        spoke_sections: Mapa de seções H2 da sub-spec do spoke.
        short_repo: Nome simples do repositório spoke.
        updated_sections: Lista mutável de nomes de seções atualizadas.

    Returns:
        Bloco H2 reconciliado.
    """
    spoke_contracts_match = next(
        (v for k, v in spoke_sections.items() if "contrato" in k.lower()),
        None,
    )
    if not spoke_contracts_match:
        return block_stripped

    spoke_h3s = [
        s.strip()
        for s in re.split(r"\n(?=###\s+)", spoke_contracts_match)
        if s.strip().startswith("### ")
    ]
    hub_h3s = re.split(r"\n(?=###\s+)", block_stripped)
    new_hub_h3s: list[str] = [hub_h3s[0].strip()]

    for h_sub in hub_h3s[1:]:
        h_sub_stripped = h_sub.strip()
        h_sub_title = h_sub_stripped.splitlines()[0].lower()
        matched_spoke_sub = find_matching_spoke_contract_h3(
            h_sub_title, spoke_h3s, short_repo
        )
        new_hub_h3s.append(matched_spoke_sub or h_sub_stripped)

    new_contract_block = "\n\n".join(new_hub_h3s)
    if new_contract_block != block_stripped:
        updated_sections.append("Contratos de Interface")
    return new_contract_block

def find_matching_spoke_scope_h3(
    spoke_h3s: list[str],
    repo_name: str,
    short_repo: str,
) -> str | None:
    """Encontra a subseção H3 de escopo correspondente ao repositório spoke.

    Args:
        spoke_h3s: Lista de subseções H3 da sub-spec do spoke.
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.

    Returns:
        Texto da subseção H3 correspondente ou None.
    """
    for s in spoke_h3s:
        s_title = s.splitlines()[0].lower()
        if short_repo.lower() in s_title or repo_name.lower() in s_title:
            return s
    return None

def reconcile_scope_h2_block(
    block_stripped: str,
    spoke_sections: dict[str, str],
    repo_name: str,
    short_repo: str,
    updated_sections: list[str],
) -> str:
    """Reconcilia a seção H2 de Escopo entre a sub-spec do spoke e a spec do hub.

    Args:
        block_stripped: Bloco H2 atual no spec-hub.
        spoke_sections: Mapa de seções H2 da sub-spec do spoke.
        repo_name: Slug completo do repositório spoke.
        short_repo: Nome simples do repositório spoke.
        updated_sections: Lista mutável de nomes de seções atualizadas.

    Returns:
        Bloco H2 reconciliado.
    """
    spoke_scope_match = next(
        (
            v
            for k, v in spoke_sections.items()
            if "escopo" in k.lower() or "repositórios" in k.lower()
        ),
        None,
    )
    if not spoke_scope_match:
        return block_stripped

    spoke_h3s = [
        s.strip()
        for s in re.split(r"\n(?=###\s+)", spoke_scope_match)
        if s.strip().startswith("### ")
    ]
    matching_spoke_h3 = find_matching_spoke_scope_h3(spoke_h3s, repo_name, short_repo)
    hub_h3s = re.split(r"\n(?=###\s+)", block_stripped)
    new_hub_h3s: list[str] = [hub_h3s[0].strip()]

    for h_sub in hub_h3s[1:]:
        h_sub_stripped = h_sub.strip()
        h_sub_title = h_sub_stripped.splitlines()[0].lower()
        if short_repo.lower() in h_sub_title or repo_name.lower() in h_sub_title:
            new_hub_h3s.append(matching_spoke_h3 or h_sub_stripped)
        else:
            new_hub_h3s.append(h_sub_stripped)

    new_scope_block = "\n\n".join(new_hub_h3s)
    if new_scope_block != block_stripped:
        updated_sections.append("Escopo e Repositórios Afetados")
    return new_scope_block

def format_pr_reference(pr_number: int | None, pr_url: str | None) -> str:
    """Formata o link markdown do Pull Request para anotação na spec.

    Args:
        pr_number: Número do Pull Request.
        pr_url: URL pública do Pull Request.

    Returns:
        String formatada (ex: ` [PR #123](url)` ou ` [PR #123]` ou string vazia).
    """
    if pr_number is None:
        return ""
    if pr_url:
        return f" [PR #{pr_number}]({pr_url})"
    return f" [PR #{pr_number}]"

def mark_single_subtask_line(
    line: str,
    pr_number: int | None,
    pr_url: str | None,
) -> str:
    """Converte um item `- [ ]` em `- [x]` e adiciona referência de PR se ausente.

    Args:
        line: Linha de texto correspondente à subtarefa.
        pr_number: Número opcional do PR a ser vinculado.
        pr_url: URL opcional do PR a ser vinculada.

    Returns:
        Linha atualizada com `[x]` e eventual link de PR.
    """
    updated_line = re.sub(r"^(\s*-\s*\[)[ xX](\])", r"\g<1>x\2", line)
    if pr_number is None:
        return updated_line

    if f"PR #{pr_number}" in updated_line:
        return updated_line

    pr_ref = format_pr_reference(pr_number, pr_url)
    return f"{updated_line.rstrip()}{pr_ref}\n" if line.endswith("\n") else f"{updated_line.rstrip()}{pr_ref}"

def reconcile_gherkin_h2_block(
    block_stripped: str,
    spoke_sections: dict[str, str],
    updated_sections: list[str],
) -> str:
    """Reconcilia a seção H2 de Critérios de Aceitação (Gherkin) entre spoke e hub.

    Args:
        block_stripped: Bloco H2 atual no spec-hub.
        spoke_sections: Mapa de seções H2 da sub-spec do spoke.
        updated_sections: Lista mutável de nomes de seções atualizadas.

    Returns:
        Bloco H2 reconciliado.
    """
    spoke_gherkin_match = next(
        (
            v
            for k, v in spoke_sections.items()
            if "critérios" in k.lower() or "gherkin" in k.lower()
        ),
        None,
    )
    if not spoke_gherkin_match:
        return block_stripped

    spoke_by_title = {
        s.strip().splitlines()[0].lower(): s.strip()
        for s in re.split(r"\n(?=###\s+)", spoke_gherkin_match)
        if s.strip().startswith("### ")
    }
    hub_scenarios = re.split(r"\n(?=###\s+)", block_stripped)
    new_hub_scenarios: list[str] = [hub_scenarios[0].strip()]
    hub_scenario_titles = {hs.splitlines()[0].lower() for hs in hub_scenarios[1:]}

    for h_scn in hub_scenarios[1:]:
        h_scn_stripped = h_scn.strip()
        h_title = h_scn_stripped.splitlines()[0].lower()
        new_hub_scenarios.append(spoke_by_title.get(h_title, h_scn_stripped))

    for s_title, s_scn in spoke_by_title.items():
        if s_title not in hub_scenario_titles:
            new_hub_scenarios.append(s_scn)

    new_gherkin_block = "\n\n".join(new_hub_scenarios)
    if (
        new_gherkin_block != block_stripped
        and "Critérios de Aceitação (Gherkin)" not in updated_sections
    ):
        updated_sections.append("Critérios de Aceitação (Gherkin)")
    return new_gherkin_block

def reconcile_single_hub_h2_block(
    block_stripped: str,
    spoke_sections: dict[str, str],
    repo_name: str,
    short_repo: str,
    updated_sections: list[str],
) -> str:
    """Reconcilia um único bloco H2 da spec do hub com as seções do spoke.

    Args:
        block_stripped: Bloco H2 atual no spec-hub.
        spoke_sections: Mapa de seções H2 da sub-spec do spoke.
        repo_name: Slug completo do repositório spoke.
        short_repo: Nome simples do repositório spoke.
        updated_sections: Lista mutável de seções atualizadas.

    Returns:
        Bloco H2 reconciliado.
    """
    first_line_lower = block_stripped.splitlines()[0].strip().lower()
    if "escopo" in first_line_lower or "repositórios" in first_line_lower:
        return reconcile_scope_h2_block(
            block_stripped, spoke_sections, repo_name, short_repo, updated_sections
        )
    if "contrato" in first_line_lower:
        return reconcile_contracts_h2_block(
            block_stripped, spoke_sections, short_repo, updated_sections
        )
    if "critérios" in first_line_lower or "gherkin" in first_line_lower:
        return reconcile_gherkin_h2_block(
            block_stripped, spoke_sections, updated_sections
        )
    return block_stripped
