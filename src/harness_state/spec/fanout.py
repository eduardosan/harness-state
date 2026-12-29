"""Módulo de decomposição, geração cirúrgica e reconciliação de specs com spokes."""

import logging
from pathlib import Path
from typing import Any

import yaml

from harness_state.models import SpecRun, SubTask
from harness_state.spec.fanout_filter import (
    build_contract_repo_keywords,
    build_gherkin_repo_keywords,
    build_repo_spec_frontmatter,
    extract_other_repos,
    extract_repos_from_markdown,
    filter_contract_subsections,
    filter_fanout_prompts_for_repo,
    filter_gherkin_scenarios,
    filter_relevant_spec_sections,
    filter_rollout_subsections,
    filter_scope_subsections,
    filter_single_spec_section,
    is_contract_subsection_relevant,
    is_gherkin_scenario_relevant,
    is_global_section,
    is_prompt_for_fanout_repo,
)
from harness_state.spec.fanout_merge import (
    MergeOutcome,
    abort_pending_git_merge,
    hub_unmerged_branches,
    merge_and_publish_hub_branches,
    merge_completed_hub_branches,
    merge_hub_branch,
    push_merged_hub_branch,
    run_git,
    sync_hub_with_origin,
    validate_branch_diff,
)
from harness_state.spec.fanout_reconcile import (
    SpecSyncOutcome,
    find_matching_spoke_contract_h3,
    find_matching_spoke_scope_h3,
    format_pr_reference,
    is_matching_subtask_line,
    mark_single_subtask_line,
    mark_subtask_completed_in_spec_file,
    mark_subtask_completed_in_spec_text,
    reconcile_contracts_h2_block,
    reconcile_gherkin_h2_block,
    reconcile_scope_h2_block,
    reconcile_single_hub_h2_block,
    sync_spoke_spec_to_hub,
)
from harness_state.spec.fanout_slices import (
    build_collision_filename,
    collect_owned_specs,
    find_renamed_slice,
    find_same_slice,
    find_slice_by_identity,
    mark_repo_spec_status,
    resolve_collision_target,
    resolve_mark_target,
    resolve_plain_target,
    resolve_slice_target,
    save_repo_spec,
)
from harness_state.spec.lifecycle import extract_yaml_frontmatter

logger = logging.getLogger(__name__)

__all__ = [
    "MergeOutcome",
    "SpecSyncOutcome",
    "abort_pending_git_merge",
    "build_collision_filename",
    "build_contract_repo_keywords",
    "build_gherkin_repo_keywords",
    "build_repo_spec_frontmatter",
    "build_repo_tasks_for_slug",
    "build_sub_spec_header",
    "collect_owned_specs",
    "extract_other_repos",
    "extract_repos_from_markdown",
    "fanout_all_repository_specs",
    "filter_contract_subsections",
    "filter_fanout_prompts_for_repo",
    "filter_gherkin_scenarios",
    "filter_relevant_spec_sections",
    "filter_rollout_subsections",
    "filter_scope_subsections",
    "filter_single_spec_section",
    "find_matching_spoke_contract_h3",
    "find_matching_spoke_scope_h3",
    "find_renamed_slice",
    "find_same_slice",
    "find_slice_by_identity",
    "format_pr_reference",
    "generate_repo_spec",
    "hub_unmerged_branches",
    "is_contract_subsection_relevant",
    "is_gherkin_scenario_relevant",
    "is_global_section",
    "is_matching_subtask_line",
    "is_prompt_for_fanout_repo",
    "mark_repo_spec_status",
    "mark_single_subtask_line",
    "mark_subtask_completed_in_spec_file",
    "mark_subtask_completed_in_spec_text",
    "merge_and_publish_hub_branches",
    "merge_completed_hub_branches",
    "merge_hub_branch",
    "push_merged_hub_branch",
    "reconcile_contracts_h2_block",
    "reconcile_gherkin_h2_block",
    "reconcile_scope_h2_block",
    "reconcile_single_hub_h2_block",
    "resolve_collision_target",
    "resolve_mark_target",
    "resolve_plain_target",
    "resolve_primary_issue",
    "resolve_primary_task_attributes",
    "resolve_slice_target",
    "resolve_spoke_repo_dir",
    "run_git",
    "save_repo_spec",
    "sync_hub_with_origin",
    "sync_spoke_spec_to_hub",
    "validate_branch_diff",
]


def resolve_primary_task_attributes(
    spec_id: str,
    short_repo: str,
    task: SubTask | None,
    all_tasks: list[SubTask],
) -> tuple[str, int, str]:
    """Determina os atributos primários (id, wave, branch) da subtarefa do spoke.

    Args:
        spec_id: Identificador da spec principal.
        short_repo: Nome simples do repositório.
        task: Subtarefa principal opcional.
        all_tasks: Lista de subtarefas do repositório.

    Returns:
        Tupla `(primary_task_id, primary_wave, primary_branch)`.
    """
    primary = task or (all_tasks[0] if all_tasks else None)
    if primary:
        return primary.id, primary.wave, primary.branch
    return "task-1", 1, f"feat/{spec_id.lower()}-{short_repo}"

def resolve_primary_issue(
    task: SubTask | None,
    all_tasks: list[SubTask],
    primary_task_id: str,
) -> int | None:
    """Resolve o número da issue associada à tarefa primária da sub-spec.

    Args:
        task: Tarefa primária opcional.
        all_tasks: Lista de todas as tarefas da spec.
        primary_task_id: Identificador da tarefa principal.

    Returns:
        Número da issue de tracking ou None se não atribuída.
    """
    if task and task.issue_number:
        return task.issue_number
    for t in all_tasks:
        if t.id == primary_task_id and t.issue_number:
            return t.issue_number
    return None

def build_sub_spec_header(
    yaml_header: str,
    spec_id: str,
    task_title: str,
    main_spec_name: str,
    repo_name: str,
    primary_task_id: str,
    primary_wave: int,
    primary_branch: str,
    primary_issue: int | None,
) -> str:
    """Compõe o cabeçalho formatado em Markdown da sub-spec de um spoke.

    Args:
        yaml_header: Metadados YAML serializados.
        spec_id: Identificador da especificação.
        task_title: Título descritivo da tarefa.
        main_spec_name: Nome do arquivo da spec principal.
        repo_name: Nome do repositório spoke.
        primary_task_id: Identificador da subtarefa primária.
        primary_wave: Onda de execução da subtarefa primária.
        primary_branch: Branch de trabalho da subtarefa.
        primary_issue: Número opcional da issue de rastreamento.

    Returns:
        Bloco de cabeçalho Markdown pronto para composição.
    """
    lines = [
        f"---\n{yaml_header}\n---\n\n",
        f"# {spec_id}: {task_title}\n\n",
        f"> **Parent Spec:** `{spec_id}` ({main_spec_name})  \n",
        f"> **Repositório Alvo:** `{repo_name}`  \n",
        f"> **Subtarefa Principal:** `{primary_task_id}` (Onda {primary_wave})  \n",
        f"> **Branch:** `{primary_branch}`  \n",
    ]
    if primary_issue is not None:
        lines.append(f"> **Issue de Rastreamento:** #{primary_issue}  \n")
    lines.append("> **Status:** `IN_PROGRESS`\n\n")

    closes_directive = (
        f"Closes #{primary_issue}"
        if primary_issue is not None
        else "Closes #<issue_number>"
    )
    lines.append(
        "> [!IMPORTANT]\n"
        f"> Ao abrir o Pull Request via `gh pr create`, inclua obrigatoriamente `{closes_directive}` "
        "no corpo do PR para encerramento automático da issue vinculada após o merge.\n\n"
        "---\n\n"
    )
    return "".join(lines)

def generate_repo_spec(
    main_spec_path: Path,
    repo_name: str,
    task: SubTask | None = None,
    tasks: list[SubTask] | None = None,
    main_spec: SpecRun | None = None,
    all_target_repos: set[str] | None = None,
) -> str:
    """Gera especificação técnica focada e autocontida para o repositório spoke.

    Args:
        main_spec_path: Caminho da especificação central no spec-hub.
        repo_name: Identificador do repositório alvo (ex: paralax-ia/paralax-evo-crm).
        task: Objeto `SubTask` opcional correspondente à tarefa ativa.
        tasks: Lista opcional de tarefas do repositório na especificação.
        main_spec: Instância opcional de `SpecRun` já carregada.
        all_target_repos: Conjunto opcional de todos os repositórios da spec.

    Returns:
        String contendo a especificação markdown completa formatada para o repositório.
    """
    raw_text = main_spec_path.read_text(encoding="utf-8")
    frontmatter, body = extract_yaml_frontmatter(raw_text)

    spec_id = (
        main_spec.spec_id if main_spec else str(frontmatter.get("spec_id") or "SPEC")
    )
    base_title = (
        main_spec.title if main_spec else str(frontmatter.get("title") or spec_id)
    )
    short_repo = repo_name.split("/")[-1]
    task_title = f"{base_title} - {short_repo}"

    products = main_spec.product if main_spec else frontmatter.get("product", [])
    capability = (
        main_spec.capability if main_spec else str(frontmatter.get("capability") or "")
    )

    all_tasks = tasks or ([task] if task else [])
    tasks_metadata: list[dict[str, Any]] = [
        {
            "id": t.id,
            "wave": t.wave,
            "branch": t.branch,
            "expected_version": t.expected_version or "N/A",
        }
        for t in all_tasks
    ]

    primary_task_id, primary_wave, primary_branch = resolve_primary_task_attributes(
        spec_id, short_repo, task, all_tasks
    )

    prompts = frontmatter.get("prompts", []) or (main_spec.prompts if main_spec else [])
    repo_frontmatter = build_repo_spec_frontmatter(
        spec_id=spec_id,
        task_title=task_title,
        repo_name=repo_name,
        primary_task_id=primary_task_id,
        primary_wave=primary_wave,
        primary_branch=primary_branch,
        tasks_metadata=tasks_metadata,
        products=products,
        capability=capability,
        prompts=prompts,
        short_repo=short_repo,
        all_target_repos=all_target_repos,
    )

    yaml_header = yaml.safe_dump(
        repo_frontmatter, sort_keys=False, allow_unicode=True
    ).strip()

    filtered_body = filter_relevant_spec_sections(
        body=body,
        repo_name=repo_name,
        task_id=primary_task_id,
        tasks=all_tasks,
        all_target_repos=all_target_repos,
    )

    primary_issue = resolve_primary_issue(task, all_tasks, primary_task_id)
    header_block = build_sub_spec_header(
        yaml_header=yaml_header,
        spec_id=spec_id,
        task_title=task_title,
        main_spec_name=main_spec_path.name,
        repo_name=repo_name,
        primary_task_id=primary_task_id,
        primary_wave=primary_wave,
        primary_branch=primary_branch,
        primary_issue=primary_issue,
    )

    return f"{header_block}{filtered_body}\n"

def resolve_spoke_repo_dir(
    repo_slug: str,
    workspace_root: Path,
) -> Path | None:
    """Localiza o diretório local de um repositório spoke no workspace.

    Args:
        repo_slug: Identificador do repositório (ex: paralax-ia/paralax-evo-crm).
        workspace_root: Diretório raiz do workspace ou projeto.

    Returns:
        Instância de Path do diretório existente ou None.
    """
    short_name = repo_slug.split("/")[-1]
    if workspace_root.name == short_name and workspace_root.is_dir():
        return workspace_root

    candidate = workspace_root / short_name
    if candidate.is_dir():
        return candidate

    sibling = workspace_root.parent / short_name
    if sibling.is_dir():
        return sibling

    return None

def build_repo_tasks_for_slug(
    repo_slug: str,
    main_spec_path: Path,
    main_spec: SpecRun | None,
    declared_targets: list[dict[str, Any]],
) -> list[SubTask]:
    """Monta a lista de `SubTask` de um repositório spoke a partir da spec principal.

    Args:
        repo_slug: Slug do repositório alvo.
        main_spec_path: Caminho da spec principal.
        main_spec: Instância opcional de `SpecRun`.
        declared_targets: Lista de repositórios declarados no frontmatter.

    Returns:
        Lista de `SubTask` associadas ao `repo_slug`.
    """
    if main_spec:
        return [t for t in main_spec.tasks.values() if t.repo == repo_slug]

    repo_tasks: list[SubTask] = []
    for item in declared_targets:
        if isinstance(item, dict) and str(item.get("repo")) == repo_slug:
            repo_tasks.append(
                SubTask(
                    id=str(item.get("id") or f"task-{item.get('wave', 1)}"),
                    repo=repo_slug,
                    branch=f"feat/{main_spec_path.stem.lower()}-{repo_slug.split('/')[-1]}",
                    wave=int(item.get("wave", 1)),
                    expected_version=item.get("expected_version"),
                )
            )
    return repo_tasks

def fanout_all_repository_specs(
    main_spec_path: Path,
    workspace_root: Path,
    main_spec: SpecRun | None = None,
    manifest_path: Path | None = None,
    fail_on_missing: bool = False,
) -> dict[str, Path]:
    """Decompõe a especificação mestre em sub-specs cirúrgicas para todos os spokes.

    Args:
        main_spec_path: Caminho da especificação central no spec-hub.
        workspace_root: Diretório raiz onde os repositórios residem.
        main_spec: Instância opcional de SpecRun.
        manifest_path: Caminho opcional do manifest.yaml.
        fail_on_missing: Se True, lança FileNotFoundError quando algum repo alvo
            não for localizado em `workspace_root`.

    Returns:
        Dicionário mapeando cada repo_slug para o Path da sub-spec salva.
    """
    raw_text = main_spec_path.read_text(encoding="utf-8")
    frontmatter, _ = extract_yaml_frontmatter(raw_text)

    declared_targets: list[dict[str, Any]] = frontmatter.get("target_repositories", [])
    all_repo_slugs = {
        str(item["repo"])
        for item in declared_targets
        if isinstance(item, dict) and "repo" in item
    }
    if not all_repo_slugs and main_spec:
        all_repo_slugs.update(task.repo for task in main_spec.tasks.values())

    spec_id = str(frontmatter.get("spec_id") or "SPEC")
    results: dict[str, Path] = {}
    unresolved: list[str] = []

    for repo_slug in sorted(all_repo_slugs):
        repo_dir = resolve_spoke_repo_dir(repo_slug, workspace_root)
        if repo_dir is None:
            unresolved.append(repo_slug)
            logger.warning(
                "Fan-out: repositório alvo '%s' não localizado em '%s'.",
                repo_slug,
                workspace_root,
            )
            continue

        repo_tasks = build_repo_tasks_for_slug(
            repo_slug, main_spec_path, main_spec, declared_targets
        )
        sub_spec_text = generate_repo_spec(
            main_spec_path=main_spec_path,
            repo_name=repo_slug,
            tasks=repo_tasks,
            task=repo_tasks[0] if repo_tasks else None,
            main_spec=main_spec,
            all_target_repos=all_repo_slugs,
        )
        results[repo_slug] = save_repo_spec(
            repo_dir=repo_dir,
            spec_id=spec_id,
            content=sub_spec_text,
            task_id=repo_tasks[0].id if repo_tasks else "",
        )

    if fail_on_missing and unresolved:
        missing_list = ", ".join(unresolved)
        raise FileNotFoundError(
            f"Fan-out incompleto: {len(unresolved)} repositório(s) não "
            f"localizado(s) em '{workspace_root}': [{missing_list}]"
        )

    return results

