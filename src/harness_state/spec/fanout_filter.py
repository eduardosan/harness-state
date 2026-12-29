"""Filtragem de seções Markdown, contratos, Gherkin e prompts por repositório spoke."""

import re
from typing import Any

from harness_state.models import SubTask

__all__ = [
    "build_contract_repo_keywords",
    "build_gherkin_repo_keywords",
    "build_repo_spec_frontmatter",
    "extract_other_repos",
    "extract_repos_from_markdown",
    "filter_contract_subsections",
    "filter_fanout_prompts_for_repo",
    "filter_gherkin_scenarios",
    "filter_relevant_spec_sections",
    "filter_rollout_subsections",
    "filter_scope_subsections",
    "filter_single_spec_section",
    "is_contract_subsection_relevant",
    "is_gherkin_scenario_relevant",
    "is_global_section",
    "is_prompt_for_fanout_repo",
]


def filter_rollout_subsections(
    rollout_section: str,
    repo_name: str,
    short_repo: str,
) -> str:
    """Filtra passos do plano de rollout pertinentes ao repositório alvo.

    Args:
        rollout_section: Texto integral da seção H2 de rollout.
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.

    Returns:
        Texto do rollout contendo os passos do repositório.
    """
    lines = rollout_section.strip().splitlines()
    header_lines: list[str] = []
    filtered_lines: list[str] = []

    for line in lines:
        line_lower = line.lower()
        is_bullet = (
            line.strip().startswith("-")
            or line.strip().startswith("*")
            or (len(line.strip()) > 2 and line.strip()[:2].isdigit())
        )
        if line.startswith("## ") or not is_bullet:
            header_lines.append(line)
        elif short_repo.lower() in line_lower or repo_name.lower() in line_lower:
            filtered_lines.append(line)

    if filtered_lines:
        return "\n".join(header_lines + [""] + filtered_lines)
    return rollout_section.strip()

def filter_scope_subsections(
    scope_section: str,
    repo_name: str,
    short_repo: str,
    task_ids: set[str],
) -> str:
    """Filtra subseções H3 de escopo exclusivas do repositório alvo.

    Args:
        scope_section: Texto integral da seção H2 de escopo.
        repo_name: Slug completo do repositório (ex: paralax-ia/paralax-evo-crm).
        short_repo: Nome simples do repositório (ex: paralax-evo-crm).
        task_ids: Identificadores de tarefas pertinentes ao repositório.

    Returns:
        Seção de escopo contendo apenas o intro e as subseções do repositório.
    """
    subsections = re.split(r"\n(?=###\s+)", scope_section.strip())
    matched_subs: list[str] = [subsections[0]]

    for sub in subsections[1:]:
        sub_stripped = sub.strip()
        if not sub_stripped:
            continue
        sub_title = sub_stripped.splitlines()[0].lower()
        has_repo = short_repo.lower() in sub_title or repo_name.lower() in sub_title
        has_task = (
            any(tid.lower() in sub_title for tid in task_ids) if task_ids else False
        )
        if has_repo or has_task:
            matched_subs.append(sub_stripped)

    if len(matched_subs) > 1:
        return "\n\n".join(matched_subs)
    return subsections[0].strip()

def filter_single_spec_section(
    sec_stripped: str,
    repo_name: str,
    short_repo: str,
    task_ids: set[str],
    other_repos: set[str],
) -> str:
    """Filtra uma única seção H2 do corpo da spec para o repositório alvo.

    Args:
        sec_stripped: Texto da seção H2 sem espaços nas bordas.
        repo_name: Nome do repositório alvo.
        short_repo: Nome simples do repositório.
        task_ids: Identificadores de subtarefas do repositório.
        other_repos: Conjunto de outros repositórios alvos.

    Returns:
        Seção filtrada ou string vazia se irrelevante.
    """
    first_line = sec_stripped.splitlines()[0].lower()

    if is_global_section(first_line):
        return sec_stripped
    if "escopo" in first_line or "repositórios" in first_line:
        return filter_scope_subsections(sec_stripped, repo_name, short_repo, task_ids)
    if "contrato" in first_line:
        return filter_contract_subsections(
            sec_stripped, repo_name, short_repo, task_ids, other_repos
        )
    if "critérios" in first_line or "gherkin" in first_line:
        return filter_gherkin_scenarios(
            sec_stripped, repo_name, short_repo, task_ids, other_repos
        )
    if "rollout" in first_line:
        return filter_rollout_subsections(sec_stripped, repo_name, short_repo)
    if short_repo.lower() in sec_stripped.lower():
        return sec_stripped
    return ""

def is_global_section(first_line: str) -> bool:
    """Verifica se a seção markdown de nível H2 é de contexto ou princípio global.

    Args:
        first_line: Primeira linha do cabeçalho H2 em caixa baixa.

    Returns:
        True se a seção deve ser preservada como contexto compartilhado.
    """
    global_tokens = [
        "contexto",
        "motivação",
        "princípio",
        "12-factor",
        "estrutura do funil",
        "arquitetura",
        "visão geral",
        "objetivo",
    ]
    return any(token in first_line for token in global_tokens)

def build_contract_repo_keywords(repo_name: str, short_repo: str) -> list[str]:
    """Monta lista de palavras-chave de contrato para o repositório alvo.

    Args:
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.

    Returns:
        Lista de palavras-chave em minúsculas.
    """
    repo_keywords: list[str] = [short_repo.lower(), repo_name.lower()]
    if "crm" in short_repo.lower():
        repo_keywords.extend(
            ["evo/crm", "crmapiclient", "pipelineitem", "pipelinestage"]
        )
    elif "support" in short_repo.lower():
        repo_keywords.extend(
            ["support/", "pipeline_rules", "after_agent", "pipeline_callback"]
        )
    elif "argocd" in short_repo.lower():
        repo_keywords.extend(["argocd/", "deployment.yaml", "manifesto"])
    return repo_keywords

def filter_contract_subsections(
    contracts_section: str,
    repo_name: str,
    short_repo: str,
    task_ids: set[str],
    other_repos: set[str],
) -> str:
    """Filtra subseções H3 da seção de contratos pertinentes ao repositório.

    Args:
        contracts_section: Texto integral da seção H2 de contratos.
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.
        task_ids: Identificadores de tarefas do repositório.
        other_repos: Conjunto de outros repositórios alvos.

    Returns:
        Seção de contratos contendo apenas as subseções pertinentes.
    """
    subsections = re.split(r"\n(?=###\s+)", contracts_section.strip())
    matched_subs: list[str] = [subsections[0]]
    repo_keywords = build_contract_repo_keywords(repo_name, short_repo)

    for sub in subsections[1:]:
        sub_stripped = sub.strip()
        if sub_stripped and is_contract_subsection_relevant(
            sub_stripped, short_repo, repo_keywords, other_repos
        ):
            matched_subs.append(sub_stripped)

    if len(matched_subs) > 1:
        return "\n\n".join(matched_subs)
    return ""

def is_contract_subsection_relevant(
    sub_stripped: str,
    short_repo: str,
    repo_keywords: list[str],
    other_repos: set[str],
) -> bool:
    """Avalia se uma subseção de contrato é pertinente ao repositório alvo.

    Args:
        sub_stripped: Texto da subseção de contrato sem espaços nas bordas.
        short_repo: Nome simples do repositório.
        repo_keywords: Palavras-chave do repositório.
        other_repos: Conjunto de outros repositórios alvos.

    Returns:
        True se a subseção deve ser incluída.
    """
    sub_lower = sub_stripped.lower()
    sub_title = sub_stripped.splitlines()[0].lower()

    mentions_other_repo = any(other in sub_title for other in other_repos)
    mentions_current_repo = any(kw in sub_title for kw in repo_keywords)

    if mentions_other_repo and not mentions_current_repo:
        return False

    if mentions_current_repo:
        return True

    in_body = any(kw in sub_lower for kw in repo_keywords)
    mentions_other_body = any(other in sub_lower for other in other_repos)

    if "api rest do crm" in sub_title and (
        "crm" in short_repo.lower() or "support" in short_repo.lower()
    ):
        return True
    return in_body and (not mentions_other_body or mentions_current_repo)

def build_gherkin_repo_keywords(repo_name: str, short_repo: str) -> list[str]:
    """Monta lista de palavras-chave Gherkin para o repositório alvo.

    Args:
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.

    Returns:
        Lista de palavras-chave em minúsculas.
    """
    repo_keywords: list[str] = [short_repo.lower(), repo_name.lower()]
    if "crm" in short_repo.lower():
        repo_keywords.extend(
            ["crm", "sdk", "crmapiclient", "pipelineitem", "pipelinestage"]
        )
    elif "support" in short_repo.lower():
        repo_keywords.extend(
            [
                "agente",
                "bot",
                "support",
                "llm",
                "lead",
                "after_agent",
                "pipeline_rules",
            ]
        )
    elif "argocd" in short_repo.lower():
        repo_keywords.extend(
            ["argocd", "manifesto", "deployment", "env_vars", "k8s", "cluster"]
        )
    return repo_keywords

def filter_gherkin_scenarios(
    gherkin_section: str,
    repo_name: str,
    short_repo: str,
    task_ids: set[str],
    other_repos: set[str],
) -> str:
    """Filtra cenários Gherkin pertinentes ao repositório alvo.

    Args:
        gherkin_section: Texto integral da seção H2 de critérios de aceitação.
        repo_name: Slug completo do repositório.
        short_repo: Nome simples do repositório.
        task_ids: Identificadores de tarefas do repositório.
        other_repos: Conjunto de outros repositórios alvos.

    Returns:
        Seção de critérios de aceitação com os cenários pertinentes.
    """
    scenarios = re.split(
        r"\n(?=###\s+Cenário|\n###\s+Scenario|\n###\s+)",
        gherkin_section.strip(),
    )
    matched_scenarios: list[str] = [scenarios[0]]
    repo_keywords = build_gherkin_repo_keywords(repo_name, short_repo)

    for scn in scenarios[1:]:
        scn_stripped = scn.strip()
        if scn_stripped and is_gherkin_scenario_relevant(
            scn_stripped, repo_keywords, other_repos
        ):
            matched_scenarios.append(scn_stripped)

    if len(matched_scenarios) > 1:
        return "\n\n".join(matched_scenarios)
    return gherkin_section.strip()

def is_gherkin_scenario_relevant(
    scn_stripped: str,
    repo_keywords: list[str],
    other_repos: set[str],
) -> bool:
    """Avalia se um cenário Gherkin é pertinente ao repositório alvo.

    Args:
        scn_stripped: Texto do cenário Gherkin sem espaços nas bordas.
        repo_keywords: Palavras-chave do repositório.
        other_repos: Conjunto de outros repositórios alvos.

    Returns:
        True se o cenário deve ser mantido.
    """
    scn_lower = scn_stripped.lower()
    scn_title = scn_stripped.splitlines()[0].lower()

    is_cross_cutting = (
        "configuração" in scn_lower and "git" in scn_lower
    ) or "12-factor" in scn_lower

    if is_cross_cutting:
        return True

    title_mentions_other = any(other in scn_title for other in other_repos)
    title_mentions_current = any(kw in scn_title for kw in repo_keywords)

    if title_mentions_other and not title_mentions_current:
        return False

    mentions_other = any(other in scn_lower for other in other_repos)
    mentions_current = any(kw in scn_lower for kw in repo_keywords)
    return mentions_current or not mentions_other

def build_repo_spec_frontmatter(
    spec_id: str,
    task_title: str,
    repo_name: str,
    primary_task_id: str,
    primary_wave: int,
    primary_branch: str,
    tasks_metadata: list[dict[str, Any]],
    products: Any,
    capability: str,
    prompts: Any,
    short_repo: str,
    all_target_repos: set[str] | None,
) -> dict[str, Any]:
    """Constrói o dicionário de frontmatter para a sub-spec de um spoke.

    Args:
        spec_id: Identificador da especificação.
        task_title: Título composto da tarefa.
        repo_name: Slug do repositório.
        primary_task_id: Identificador da tarefa principal.
        primary_wave: Onda de execução principal.
        primary_branch: Branch de trabalho principal.
        tasks_metadata: Metadados das tarefas da sub-spec.
        products: Produtos associados.
        capability: Business Capability associada.
        prompts: Lista de prompts da especificação.
        short_repo: Nome simples do repositório.
        all_target_repos: Conjunto de repositórios da spec.

    Returns:
        Dicionário formatado de frontmatter.
    """
    prod_list = [products] if isinstance(products, str) else list(products)
    frontmatter: dict[str, Any] = {
        "spec_id": spec_id,
        "title": task_title,
        "parent_spec": spec_id,
        "repo": repo_name,
        "task_id": primary_task_id,
        "wave": primary_wave,
        "branch": primary_branch,
        "tasks": tasks_metadata,
        "product": prod_list,
        "capability": capability,
        "status": "IN_PROGRESS",
    }
    if prompts:
        filtered = filter_fanout_prompts_for_repo(
            prompts=prompts,
            repo_name=repo_name,
            short_repo=short_repo,
            all_target_repos=all_target_repos,
        )
        if filtered:
            frontmatter["prompts"] = filtered
    return frontmatter

def filter_fanout_prompts_for_repo(
    prompts: list[Any],
    repo_name: str,
    short_repo: str,
    all_target_repos: set[str] | list[Any] | None,
) -> list[Any]:
    """Filtra prompts no fanout mantendo apenas os pertinentes ao repositório alvo.

    Args:
        prompts: Lista de prompts brutos da spec pai.
        repo_name: Nome completo do repositório
            (ex: paralax-ia/customer-support-vehicles).
        short_repo: Nome curto do repositório (ex: customer-support-vehicles).
        all_target_repos: Conjunto ou lista de todos os repositórios alvos da spec.

    Returns:
        Lista filtrada contendo apenas prompts pertinentes à sub-spec.
    """
    clean_repo = short_repo.replace("-", "_")
    target_count = len(all_target_repos) if all_target_repos is not None else 1
    return [
        p
        for p in prompts
        if is_prompt_for_fanout_repo(p, repo_name, short_repo, clean_repo, target_count)
    ]

def is_prompt_for_fanout_repo(
    p: Any,
    repo_name: str,
    short_repo: str,
    clean_repo: str,
    target_count: int,
) -> bool:
    """Verifica se um prompt declarado é compatível com o repositório da sub-spec.

    Args:
        p: Descritor de prompt (dicionário ou string).
        repo_name: Nome completo do repositório.
        short_repo: Nome curto do repositório.
        clean_repo: Nome normalizado com underscores.
        target_count: Total de repositórios alvos na spec pai.

    Returns:
        True se o prompt deve ser propagado para o spoke.
    """
    if isinstance(p, dict):
        p_repo = str(p.get("target_repo", ""))
        p_repo_short = p_repo.split("/")[-1] if p_repo else ""
        return not p_repo or p_repo == repo_name or p_repo_short == short_repo

    if target_count <= 1:
        return True

    p_str = str(p)
    p_prefix = p_str.split("/")[0]
    return p_prefix in clean_repo or clean_repo in p_prefix or p_prefix in short_repo

def extract_other_repos(all_repos: set[str], current_repo: str) -> set[str]:
    """Retorna os identificadores dos demais repositórios da especificação.

    Args:
        all_repos: Conjunto de slugs completos de todos os repositórios.
        current_repo: Slug completo do repositório alvo atual.

    Returns:
        Conjunto de strings em caixa baixa dos demais repositórios para exclusão mútua.
    """
    other_repos: set[str] = set()
    current_short = current_repo.split("/")[-1].lower()
    for repo_item in all_repos:
        repo_short = repo_item.split("/")[-1].lower()
        if repo_short != current_short:
            other_repos.add(repo_short)
            other_repos.add(repo_item.lower())
    return other_repos

def extract_repos_from_markdown(text: str) -> set[str]:
    """Extrai nomes de repositórios declarados no markdown ou frontmatter.

    Args:
        text: Conteúdo markdown da especificação.

    Returns:
        Conjunto de nomes de repositórios identificados.
    """
    found: set[str] = set()
    matches = re.findall(r"[\w.-]+/[\w.-]+", text)
    for m in matches:
        if "/" in m and not m.startswith("http") and not m.startswith("api/"):
            found.add(m)
    return found

def filter_relevant_spec_sections(
    body: str,
    repo_name: str,
    task_id: str = "",
    tasks: list[SubTask] | None = None,
    all_target_repos: set[str] | None = None,
) -> str:
    """Filtra cirurgicamente as seções do corpo da spec pertinentes ao repositório.

    Args:
        body: Corpo markdown completo da especificação principal.
        repo_name: Nome do repositório alvo (ex: paralax-ia/paralax-evo-crm).
        task_id: Identificador opcional da subtarefa.
        tasks: Lista opcional de subtarefas pertencentes ao repositório.
        all_target_repos: Conjunto opcional de todos os repositórios alvos da spec.

    Returns:
        Texto markdown composto pelas seções relevantes ao repositório.
    """
    short_repo = repo_name.split("/")[-1]
    task_ids = {t.id for t in (tasks or [])}
    if task_id:
        task_ids.add(task_id)

    known_repos = all_target_repos or (extract_repos_from_markdown(body) | {repo_name})
    other_repos = extract_other_repos(known_repos, repo_name)

    sections = re.split(r"\n(?=##\s+)", "\n" + body)
    relevant_sections: list[str] = []

    for sec in sections:
        sec_stripped = sec.strip()
        if not sec_stripped:
            continue
        filtered = filter_single_spec_section(
            sec_stripped, repo_name, short_repo, task_ids, other_repos
        )
        if filtered:
            relevant_sections.append(filtered)

    return "\n\n".join(relevant_sections).strip()
