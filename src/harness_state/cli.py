"""Interface de linha de comando para o harness-state."""

import asyncio
import dataclasses
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console
from rich.table import Table

from harness_state.agents import AgentDetector, AgentSelector, DetectedAgent
from harness_state.change_orchestrator import (
    check_upstream_fork_guard,
    describe_restricted_repos,
)
from harness_state.cli_bug import (
    bug_finish_cmd,
    bug_group,
    bug_logs_cmd,
    bug_plan_cmd,
    bug_rca_cmd,
    bug_ready_cmd,
    bug_run_cmd,
    bug_verify_repro_cmd,
    check_related_learnings_for_bug,
    close_bug_github_issue,
    finish_legacy_bug_issue,
    locate_active_bug_for_finish,
    record_learning_for_finished_bug,
    resolve_bug_logs_config,
)
from harness_state.cli_deps import deps_fix_alert_cmd, deps_group
from harness_state.cli_ops import (
    audit_cmd,
    config_cmd,
    flywheel_group,
    flywheel_init,
    flywheel_status,
    flywheel_update,
    flywheel_update_all,
    judge_cmd,
    release_cmd,
    run_local_verify,
    setup_cmd,
    verify_cmd,
)
from harness_state.cli_spec_hub import (
    baseline_apply_cmd,
    baseline_group,
    baseline_plan_cmd,
    baseline_status_cmd,
    cap_build_catalog_cmd,
    cap_change_cmd,
    cap_check_drift_cmd,
    cap_check_traceability_cmd,
    cap_group,
    cap_show_cmd,
    cap_tree_cmd,
    cap_verify_contracts_cmd,
    change_approve_cmd,
    change_continue_cmd,
    change_finish_cmd,
    change_group,
    change_run_cmd,
    change_status_cmd,
    change_verify_cmd,
    hub_group,
    hub_init_cmd,
    hub_migrate_cmd,
    hub_update_cmd,
    install_cmd,
    issue_close_cmd,
    issue_comment_cmd,
    issue_group,
    issue_sync_cmd,
    learn_approve_cmd,
    learn_check_cmd,
    learn_discard_cmd,
    learn_group,
    learn_record_cmd,
    learn_synthesize_cmd,
    map_all_cmd,
    mcp_config_cmd,
    mcp_group,
    mcp_list_tools_cmd,
    mcp_serve_cmd,
    render_capability_detail,
    render_capability_tree,
    resolve_spec_hub_directory,
    run_drift_check_cli,
    sync_check_drift_cmd,
    sync_code_to_spec_cmd,
    sync_group,
    warn_restricted_capability_owners,
    workspace_group,
    workspace_sync_cmd,
)
from harness_state.client import StateStore, StateStoreProtocol
from harness_state.github_tracking import (
    close_artifact_tracking_issue,
    ensure_change_tracking_issue,
    sync_artifact_tracking_issue,
)
from harness_state.models import SpecRun, SubTask, TaskState
from harness_state.orchestrator import HarnessOrchestrator, parse_spec_with_waves
from harness_state.spec.discovery import SpecDiscoveryEngine
from harness_state.spec.evolution import SpecEvolutionEngine
from harness_state.spec.fanout import sync_spoke_spec_to_hub
from harness_state.spec.lifecycle import (
    approve_spec,
    create_spec_draft,
    extract_yaml_frontmatter,
    resolve_spec_file_path,
    resolve_specs_directory,
)
from harness_state.spec_parser import parse_spec_tasks
from harness_state.workspace import find_manifest_path

# Facade re-exports preserved for existing callers and Spec Hub contracts.
__all__ = [
    "STANDALONE_FALLBACK_SUBCOMMANDS",
    "audit_cmd",
    "baseline_apply_cmd",
    "baseline_group",
    "baseline_plan_cmd",
    "baseline_status_cmd",
    "bug_finish_cmd",
    "bug_group",
    "bug_logs_cmd",
    "bug_plan_cmd",
    "bug_rca_cmd",
    "bug_ready_cmd",
    "bug_run_cmd",
    "bug_verify_repro_cmd",
    "cap_build_catalog_cmd",
    "cap_change_cmd",
    "cap_check_drift_cmd",
    "cap_check_traceability_cmd",
    "cap_group",
    "cap_show_cmd",
    "cap_tree_cmd",
    "cap_verify_contracts_cmd",
    "change_approve_cmd",
    "change_continue_cmd",
    "change_finish_cmd",
    "change_group",
    "change_run_cmd",
    "change_status_cmd",
    "change_verify_cmd",
    "check_related_learnings_for_bug",
    "close_bug_github_issue",
    "config_cmd",
    "deps_fix_alert_cmd",
    "deps_group",
    "finish_legacy_bug_issue",
    "flywheel_group",
    "flywheel_init",
    "flywheel_status",
    "flywheel_update",
    "flywheel_update_all",
    "hub_group",
    "hub_init_cmd",
    "hub_migrate_cmd",
    "hub_update_cmd",
    "install_cmd",
    "issue_close_cmd",
    "issue_comment_cmd",
    "issue_group",
    "issue_sync_cmd",
    "judge_cmd",
    "learn_approve_cmd",
    "learn_check_cmd",
    "learn_discard_cmd",
    "learn_group",
    "learn_record_cmd",
    "learn_synthesize_cmd",
    "locate_active_bug_for_finish",
    "main",
    "map_all_cmd",
    "mcp_config_cmd",
    "mcp_group",
    "mcp_list_tools_cmd",
    "mcp_serve_cmd",
    "record_learning_for_finished_bug",
    "release_cmd",
    "render_capability_detail",
    "render_capability_tree",
    "resolve_bug_logs_config",
    "resolve_spec_file_context",
    "resolve_spec_hub_directory",
    "run_drift_check_cli",
    "run_local_verify",
    "setup_cmd",
    "sync_check_drift_cmd",
    "sync_code_to_spec_cmd",
    "sync_group",
    "verify_cmd",
    "warn_restricted_capability_owners",
    "workspace_group",
    "workspace_sync_cmd",
]

console = Console()

def load_manifest_dependencies(
    manifest_path: Path | None = None,
) -> dict[str, list[str]]:
    """Carrega o mapa de dependências a partir do manifest.yaml.

    Args:
        manifest_path: Caminho opcional para o arquivo manifest.yaml.

    Returns:
        Dicionário mapeando nome ou repo do projeto para sua lista de dependências.
    """
    if manifest_path is None or not manifest_path.exists():
        return {}

    try:
        content = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        repos_data = content.get("repositories", [])
        dep_map: dict[str, list[str]] = {}
        for entry in repos_data:
            name = entry.get("name", "")
            repo = entry.get("repo", "")
            deps = entry.get("depends_on", [])
            if name:
                dep_map[name] = deps
            if repo:
                dep_repo = deps
                dep_map[repo] = dep_repo
        return dep_map
    except (yaml.YAMLError, OSError):
        return {}

def load_manifest_project(manifest_path: Path | None = None) -> str:
    """Lê o campo `project` do manifest.yaml (namespace do ecossistema).

    Args:
        manifest_path: Caminho opcional para o arquivo manifest.yaml.

    Returns:
        Nome do projeto/ecossistema (string vazia quando ausente ou ilegível).
    """
    if manifest_path is None or not manifest_path.exists():
        return ""
    try:
        content = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        return str(content.get("project") or "")
    except (yaml.YAMLError, OSError):
        return ""

def calculate_task_wave(
    tid: str, subtasks: dict[str, SubTask], visited: set[str]
) -> int:
    """Calcula a onda de uma subtarefa recursivamente com proteção de ciclo.

    Args:
        tid: Identificador da subtarefa.
        subtasks: Dicionário completo de subtarefas.
        visited: Conjunto de tarefas já visitadas na cadeia para evitar ciclos.

    Returns:
        Número inteiro representando a onda de execução (1, 2, ...).
    """
    if tid in visited:
        return 1
    visited.add(tid)
    task = subtasks.get(tid)
    if task is None or not task.depends_on:
        return 1
    return 1 + max(
        (
            calculate_task_wave(dep_tid, subtasks, visited)
            for dep_tid in task.depends_on
            if dep_tid in subtasks
        ),
        default=0,
    )

def calculate_waves(
    subtasks: dict[str, SubTask], dep_map: dict[str, list[str]]
) -> dict[str, SubTask]:
    """Calcula a onda (wave) e dependências de execução para cada subtarefa.

    Args:
        subtasks: Dicionário de subtarefas extraídas.
        dep_map: Grafo de dependências entre repositórios.

    Returns:
        Dicionário de subtarefas com ondas e dependências preenchidas.
    """
    repo_to_task_id: dict[str, str] = {}
    for tid, task in subtasks.items():
        repo_to_task_id[task.repo] = tid
        repo_to_task_id[task.repo.split("/")[-1]] = tid

    for task in subtasks.values():
        direct_deps = dep_map.get(task.repo, []) or dep_map.get(
            task.repo.split("/")[-1], []
        )
        task.depends_on = [
            repo_to_task_id[dep]
            for dep in direct_deps
            if dep in repo_to_task_id and repo_to_task_id[dep] != task.id
        ]

    for tid, task in subtasks.items():
        task.wave = calculate_task_wave(tid, subtasks, set())

    # Ordena as subtarefas pela onda crescente
    ordered = dict(sorted(subtasks.items(), key=lambda item: (item[1].wave, item[0])))
    return ordered

def parse_spec_markdown(
    file_path: Path, manifest_path: Path | None = None, ecosystem: str = ""
) -> tuple[str, str, dict[str, SubTask]]:
    """Extrai identificador, título e subtarefas de uma especificação em markdown.

    Args:
        file_path: Caminho para o arquivo markdown da especificação.
        manifest_path: Caminho opcional para o manifesto com dependências.
        ecosystem: Namespace do ecossistema (prefixa as branches, SPEC-008).

    Returns:
        Tupla contendo (spec_id, title, dict_subtasks).
    """
    spec_id = file_path.stem
    content = file_path.read_text(encoding="utf-8")
    title = spec_id

    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            candidate = stripped.lstrip("#").strip()
            if candidate:
                title = candidate
                break

    parsed_tasks = parse_spec_tasks(
        content.splitlines(), spec_id=spec_id, ecosystem=ecosystem
    )
    subtasks: dict[str, SubTask] = {
        task.task_id: SubTask(
            id=task.task_id,
            repo=task.repo,
            branch=task.branch,
            status=TaskState.APPROVED if task.checked else TaskState.PENDING,
        )
        for task in parsed_tasks
    }

    dep_map = load_manifest_dependencies(manifest_path)
    if dep_map:
        subtasks = calculate_waves(subtasks, dep_map)

    return spec_id, title, subtasks

async def run_init(
    spec_id: str,
    title: str,
    author: str,
    store: StateStoreProtocol | None = None,
) -> None:
    """Executa a lógica assíncrona de inicialização de uma especificação.

    Args:
        spec_id: Identificador único da especificação.
        title: Título descritivo.
        author: Autor ou responsável.
        store: Instância opcional de persistência compatível com StateStoreProtocol.
    """
    active_store = store or StateStore()
    async with active_store:
        spec = SpecRun(spec_id=spec_id, title=title, author=author)
        await active_store.save_spec(spec)
        console.print(
            f"[bold green]✓[/bold green] Spec [bold cyan]{spec_id}[/bold cyan] "
            "inicializada com sucesso no barramento central."
        )

async def run_status(
    spec_id: str,
    store: StateStoreProtocol | None = None,
) -> None:
    """Executa a recuperação e exibição do status de uma especificação.

    Args:
        spec_id: Identificador da especificação.
        store: Instância opcional de persistência.
    """
    active_store = store or StateStore()
    async with active_store:
        spec = await active_store.get_spec(spec_id)
        if spec is None:
            console.print(
                f"[bold red]Erro:[/bold red] Spec [bold cyan]{spec_id}[/bold cyan] não encontrada."
            )
            return

        table = Table(
            title=f"Spec: {spec.spec_id} - {spec.title} (Status: {spec.status.value})"
        )
        table.add_column("Tarefa ID", style="cyan")
        table.add_column("Onda", style="bold green", justify="center")
        table.add_column("Repositório", style="magenta")
        table.add_column("Branch", style="green")
        table.add_column("Status", style="yellow")
        table.add_column("PR", style="blue")
        table.add_column("Último Worker", style="dim")

        for task in spec:
            table.add_row(
                task.id,
                f"Onda {task.wave}",
                task.repo,
                task.branch,
                task.status.value,
                f"#{task.pr_number}" if task.pr_number is not None else "-",
                task.last_worker or "-",
            )

        console.print(table)

async def run_update(
    spec_id: str,
    task_id: str,
    new_status: str,
    worker: str = "local-dev",
    pr: int | None = None,
    store: StateStoreProtocol | None = None,
) -> None:
    """Executa a atualização de estado de uma subtarefa.

    Args:
        spec_id: Identificador da especificação.
        task_id: Identificador da subtarefa.
        new_status: Nome do novo status (ex: READY, IN_PROGRESS).
        worker: Identificador do worker.
        pr: Número opcional do Pull Request.
        store: Instância opcional de persistência.
    """
    active_store = store or StateStore()
    parsed_status = TaskState(new_status.upper())
    async with active_store:
        updated = await active_store.update_task_status(
            spec_id=spec_id,
            task_id=task_id,
            status=parsed_status,
            worker_id=worker,
            pr_number=pr,
        )
        if updated is None:
            console.print(
                f"[bold red]Erro:[/bold red] Não foi possível atualizar a tarefa {task_id} na spec {spec_id}."
            )
            return
        console.print(
            f"[bold green]✓[/bold green] Tarefa [bold cyan]{task_id}[/bold cyan] "
            f"atualizada para [bold yellow]{parsed_status.value}[/bold yellow]."
        )

def check_plan_spec_discovery(
    title: str,
    specs_dir: Path | None,
    target_capability: str | None = None,
) -> bool:
    """Executa a descoberta prévia no comando plan e avisa se spec correlata existir.

    Args:
        title: Título ou prompt proposto no plan.
        specs_dir: Diretório opcional de especificações.
        target_capability: Capability alvo informada ou None.

    Returns:
        True se uma spec existente com alta similaridade foi identificada (interrompe criação).
    """
    target_dir = specs_dir or Path("specs")
    if not target_dir.is_dir():
        return False
    engine = SpecDiscoveryEngine(specs_dir=target_dir)
    matches = engine.discover_related_specs(
        title, target_capability=target_capability, threshold=0.6
    )
    if not matches:
        return False
    top = matches[0]
    if top.similarity_score < 0.75:
        return False

    console.print(
        f"\n[bold yellow]ℹ Spec existente identificada:[/bold yellow] "
        f"[bold cyan]{top.spec_id}[/bold cyan] - {top.title} "
        f"(similaridade: {top.similarity_score})"
    )
    console.print(
        f"Sugestão: execute '[bold green]harness spec update {top.spec_id} -p \"...\"[/bold green]' "
        f"para evoluir a spec existente em vez de duplicar.\n"
        f"[dim](Use --force-new para forçar a criação de uma nova especificação)[/dim]"
    )
    return True

def merge_plan_subtasks(
    existing: SpecRun,
    target_title: str,
    parsed_subtasks: dict[str, SubTask],
) -> None:
    """Mescla subtarefas de um novo plano em uma especificação existente.

    Args:
        existing: Instância de SpecRun existente.
        target_title: Novo título ou atualizado.
        parsed_subtasks: Dicionário de subtarefas parsed.
    """
    existing.title = target_title
    for tid, task in parsed_subtasks.items():
        if tid not in existing.tasks:
            existing.tasks[tid] = task
        else:
            existing.tasks[tid].wave = task.wave
            existing.tasks[tid].depends_on = task.depends_on

def resolve_plan_targets(
    spec_file: str | None,
    manifest_file: str | None,
    spec_id: str | None,
    title: str | None,
) -> tuple[str | None, str, dict[str, SubTask]] | None:
    """Resolve identificador, título e subtarefas a partir dos parâmetros de plan.

    Args:
        spec_file: Caminho opcional do arquivo SPEC.md.
        manifest_file: Caminho opcional do manifest.yaml.
        spec_id: Identificador opcional da spec.
        title: Título opcional da spec.

    Returns:
        Tupla (target_spec_id, target_title, parsed_subtasks) ou None se arquivo inválido.
    """
    target_spec_id = spec_id
    target_title = title or "Nova Especificação"
    parsed_subtasks: dict[str, SubTask] = {}

    if spec_file is not None:
        file_context = resolve_spec_file_context(
            spec_file=spec_file, manifest_file=manifest_file
        )
        if file_context is None:
            return None
        _target_manifest, parsed_id, parsed_title, parsed_subtasks = file_context
        target_spec_id = target_spec_id or parsed_id
        target_title = title or parsed_title

    return target_spec_id, target_title, parsed_subtasks

def resolve_plan_manifest_path(
    spec_file: str | None,
    manifest_file: str | None,
    specs_dir: Path | None,
) -> Path | None:
    """Localiza o arquivo manifest.yaml aplicável ao planejamento de uma spec.

    Args:
        spec_file: Caminho opcional do arquivo SPEC.md.
        manifest_file: Caminho opcional do arquivo manifest.yaml.
        specs_dir: Diretório opcional de especificações.

    Returns:
        Path para o manifest.yaml encontrado ou None.
    """
    if manifest_file:
        candidate = Path(manifest_file)
        if candidate.is_file():
            return candidate
    if spec_file:
        spec_path = Path(spec_file)
        for parent in (spec_path.parent, spec_path.parent.parent):
            candidate = parent / "manifest.yaml"
            if candidate.is_file():
                return candidate
    if specs_dir is not None:
        for base in (specs_dir, specs_dir.parent):
            candidate = base / "manifest.yaml"
            if candidate.is_file():
                return candidate
    return None

def enforce_plan_upstream_fork_guard(
    parsed_subtasks: dict[str, SubTask],
    spec_file: str | None,
    manifest_file: str | None,
    specs_dir: Path | None,
    allow_upstream_fork: bool,
) -> None:
    """Bloqueia planejamento em repositórios protegidos sem opt-in `--allow-upstream-fork`.

    Args:
        parsed_subtasks: Subtarefas extraídas da especificação.
        spec_file: Caminho opcional do arquivo SPEC.md.
        manifest_file: Caminho opcional do arquivo manifest.yaml.
        specs_dir: Diretório opcional de especificações.
        allow_upstream_fork: Flag de opt-in explícito para forks upstream.

    Raises:
        SystemExit: Com código 1 quando houver repositório restrito bloqueado.
    """
    if allow_upstream_fork or not parsed_subtasks:
        return
    manifest_path = resolve_plan_manifest_path(spec_file, manifest_file, specs_dir)
    if manifest_path is None:
        return

    planned_repos = [task.repo for task in parsed_subtasks.values() if task.repo]
    blocked = check_upstream_fork_guard(
        planned_repos,
        manifest_path.parent,
        allow_upstream_fork=False,
    )
    if not blocked:
        return
    details = describe_restricted_repos(planned_repos, manifest_path.parent)
    console.print(
        f"[bold red]Erro:[/bold red] Planejamento bloqueado para repositório(s) "
        f"protegido(s) ({details}). Use [bold]--allow-upstream-fork[/bold] "
        "apenas quando explicitamente autorizado."
    )
    raise SystemExit(1)

def sync_spec_issue_best_effort(
    spec_path: Path,
    *,
    comment: str = "",
    sync_body: bool = True,
    repo: str = "",
) -> None:
    """Cria/sincroniza Issue GitHub de uma spec sem quebrar fluxo local/offline."""
    if not spec_path.is_file():
        return
    try:
        if sync_body or comment:
            issue_num, issue_url = sync_artifact_tracking_issue(
                spec_path, repo=repo or None, comment=comment
            )
        else:
            issue_num, issue_url = ensure_change_tracking_issue(
                spec_path, repo=repo or None
            )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao sincronizar Issue GitHub para {spec_path.name}: {exc}",
            err=True,
        )
        return
    if issue_num is not None and issue_url:
        console.print(
            f"  • Issue GitHub vinculada: [cyan]#{issue_num}[/cyan] {issue_url}"
        )


def close_spec_issue_best_effort(
    spec_path: Path,
    spec_id: str,
    spec_hub_dir: Path | None,
) -> None:
    """Encerra Issue GitHub vinculada à spec ao concluir Gate 5."""
    try:
        closed_num = close_artifact_tracking_issue(
            spec_path,
            comment=f"🎉 Spec `{spec_id}` finalizada no Gate 5.",
            spec_hub_dir=spec_hub_dir,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao encerrar Issue GitHub para {spec_id}: {exc}",
            err=True,
        )
        return
    if closed_num is not None:
        console.print(f"  • Issue GitHub encerrada: [cyan]#{closed_num}[/cyan]")


async def run_plan(
    spec_file: str | None = None,
    spec_id: str | None = None,
    title: str | None = None,
    author: str = "local-dev",
    manifest_file: str | None = None,
    store: StateStoreProtocol | None = None,
    specs_dir: Path | None = None,
    force_new: bool = False,
    allow_upstream_fork: bool = False,
) -> None:
    """Planeja ou registra uma especificação a partir de parâmetros ou arquivo markdown.

    Args:
        spec_file: Caminho opcional do arquivo SPEC.md.
        spec_id: Identificador opcional da especificação.
        title: Título opcional da especificação.
        author: Autor da especificação.
        manifest_file: Caminho opcional para o manifest.yaml com grafo de dependências.
        store: Instância opcional de persistência.
        specs_dir: Diretório opcional de especificações.
        force_new: Se True, ignora sugestão de evolução de spec existente.
        allow_upstream_fork: Se True, libera planejamento em repositórios upstream-fork.
    """
    if (
        title
        and not force_new
        and spec_file is None
        and check_plan_spec_discovery(title=title, specs_dir=specs_dir)
    ):
        return

    targets = resolve_plan_targets(
        spec_file=spec_file,
        manifest_file=manifest_file,
        spec_id=spec_id,
        title=title,
    )
    if targets is None:
        return
    target_spec_id, target_title, parsed_subtasks = targets

    enforce_plan_upstream_fork_guard(
        parsed_subtasks=parsed_subtasks,
        spec_file=spec_file,
        manifest_file=manifest_file,
        specs_dir=specs_dir,
        allow_upstream_fork=allow_upstream_fork,
    )

    if not target_spec_id:
        console.print("[bold red]Erro:[/bold red] Identificador da spec não informado.")
        return

    active_store = store or StateStore()
    async with active_store:
        existing = await active_store.get_spec(target_spec_id)
        if existing is not None:
            merge_plan_subtasks(existing, target_title, parsed_subtasks)
            await active_store.save_spec(existing)
            console.print(
                f"[bold green]✓[/bold green] Plano para [bold cyan]{target_spec_id}[/bold cyan] "
                f"atualizado com sucesso ({len(existing.tasks)} subtarefas)."
            )
            if spec_file is not None:
                sync_spec_issue_best_effort(Path(spec_file), sync_body=True)
            return

        new_spec = SpecRun(
            spec_id=target_spec_id,
            title=target_title,
            author=author,
            tasks=parsed_subtasks,
        )
        await active_store.save_spec(new_spec)
        console.print(
            f"[bold green]✓[/bold green] Plano para [bold cyan]{target_spec_id}[/bold cyan] "
            f"registrado com sucesso ({len(parsed_subtasks)} subtarefas)."
        )
        if spec_file is not None:
            sync_spec_issue_best_effort(Path(spec_file), sync_body=True)

async def run_resume(
    spec_id: str,
    store: StateStoreProtocol | None = None,
) -> None:
    """Identifica a próxima tarefa pendente de uma especificação e instrui o operador.

    Args:
        spec_id: Identificador da especificação.
        store: Instância opcional de persistência.
    """
    active_store = store or StateStore()
    async with active_store:
        spec = await active_store.get_spec(spec_id)
        if spec is None:
            console.print(
                f"[bold red]Erro:[/bold red] Spec [bold cyan]{spec_id}[/bold cyan] não encontrada."
            )
            return

        if spec.is_complete:
            console.print(
                f"[bold green]✓[/bold green] Todas as tarefas da spec [bold cyan]{spec_id}[/bold cyan] "
                "já foram concluídas!"
            )
            return

        active_tasks = [
            t for t in spec if t.status in (TaskState.PENDING, TaskState.IN_PROGRESS)
        ]
        if not active_tasks:
            console.print(
                f"[bold yellow]Nenhuma tarefa em andamento encontrada para {spec_id}.[/bold yellow]"
            )
            return

        next_task = active_tasks[0]
        console.print(
            f"[bold cyan]Retomando:[/bold cyan] Tarefa [bold green]{next_task.id}[/bold green] "
            f"no repositório [bold magenta]{next_task.repo}[/bold magenta] (branch: [bold yellow]{next_task.branch}[/bold yellow])."
        )
        console.print(
            f"Para iniciar execute: [bold white]git checkout {next_task.branch}[/bold white]"
        )

def list_available_plugins() -> list[Any]:
    """Lista plugins disponíveis no grupo de entry points `harness.plugins`.

    Returns:
        Lista de entry points registrados (vazia quando nenhum plugin).
    """

    return list(entry_points(group="harness.plugins"))

STANDALONE_FALLBACK_SUBCOMMANDS: dict[str, frozenset[str]] = {}

def merge_plugin_group_commands(
    target_group: click.Group,
    plugin_group: click.Group,
    replaceable_subcommands: frozenset[str] = frozenset(),
) -> None:
    """Mescla subcomandos de um grupo providos por um plugin.

    Args:
        target_group: Grupo público já registrado na CLI.
        plugin_group: Grupo homônimo fornecido pelo plugin.
        replaceable_subcommands: Subcomandos de fallback standalone que podem
            ser promovidos pela implementação completa do plugin.
    """
    for sub_name, sub_cmd in plugin_group.commands.items():
        if sub_name not in target_group.commands or sub_name in replaceable_subcommands:
            target_group.add_command(sub_cmd, name=sub_name)

def merge_plugin_spec_commands(target_group: click.Group, plugin_spec: click.Group) -> None:
    """Mescla subcomandos de spec providos por um plugin sem sobrescrever os públicos.

    Args:
        target_group: Grupo público `spec`.
        plugin_spec: Grupo `spec` fornecido pelo plugin.
    """
    merge_plugin_group_commands(target_group, plugin_spec)

def load_plugins_into(group: click.Group) -> None:
    """Carrega plugins externos dentro do grupo da CLI pública.

    Plugins declaram um entry point no grupo `harness.plugins` apontando
    para uma função `register(group: click.Group) -> None`. Cada um:

    - registra subgrupos/comandos privados sobre o núcleo;
    - NUNCA sobrescreve um comando público já existente (skip + aviso);
    - falha de plugin é reportada no stderr e não derruba a CLI.

    Args:
        group: Grupo click de destino (o grupo raiz `harness`).
    """
    for entry_point in list_available_plugins():
        try:
            register = entry_point.load()
            candidate = click.Group(f"__probe_{entry_point.name}")
            register(candidate)
        except Exception as exc:  # noqa: BLE001 — aviso e continuação são o contrato do plugin registry
            click.echo(
                f"[harness] plugin '{entry_point.name}' falhou ao carregar: {exc}",
                err=True,
            )
            continue
        for name, command in candidate.commands.items():
            existing = group.commands.get(name)
            if isinstance(existing, click.Group) and isinstance(command, click.Group):
                merge_plugin_group_commands(
                    existing,
                    command,
                    replaceable_subcommands=STANDALONE_FALLBACK_SUBCOMMANDS.get(
                        name, frozenset()
                    ),
                )
                continue
            if name in group.commands:
                click.echo(
                    f"[harness] plugin '{entry_point.name}' tentou sobrescrever "
                    f"o comando '{name}' (público) — rejeitado.",
                    err=True,
                )
                continue
            group.add_command(command, name=name)

class PluginLoadingGroup(click.Group):
    """Grupo Click que monta os plugins `harness.plugins` antes de despachar.

    O binário `harness` é o único ponto de entrada público da plataforma;
    comandos privados do ecossistema (ex.: `setup`, `spec`, `bug` aportados
    pelo agentic-flywheel via entry point) precisam ser resolvidos no dispatch
    real, não apenas quando um chamador invoca `load_plugins_into`
    manualmente. O click resolve o subcomando por nome ANTES de executar o
    callback do grupo, por isso a garantia vive em `get_command`/`list_commands`.

    Attributes:
        plugins_mounted: Marcador de idempotência da montagem dos plugins.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Inicializa o grupo com o marcador de plugins não montados.

        Args:
            *args: Posicionais repassados a `click.Group`.
            **kwargs: Nomeados repassados a `click.Group`.
        """
        super().__init__(*args, **kwargs)
        self.plugins_mounted = False

    def ensure_plugins_mounted(self) -> None:
        """Monta os plugins uma única vez neste grupo (idempotente)."""
        if self.plugins_mounted:
            return
        self.plugins_mounted = True
        load_plugins_into(self)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        """Resolve o subcomando garantindo os plugins antes da consulta.

        Args:
            ctx: Contexto Click corrente.
            cmd_name: Nome do subcomando solicitado.

        Returns:
            Comando registrado (núcleo ou plugin) ou None quando inexistente.
        """
        self.ensure_plugins_mounted()
        return super().get_command(ctx, cmd_name)

    def list_commands(self, ctx: click.Context) -> list[str]:
        """Lista os subcomandos incluindo os aportados por plugins.

        Args:
            ctx: Contexto Click corrente.

        Returns:
            Nomes de comandos em ordem de exibição.
        """
        self.ensure_plugins_mounted()
        return super().list_commands(ctx)

@click.group(cls=PluginLoadingGroup)
def main() -> None:
    """CLI oficial de gerenciamento de estado da Plataforma SDD (eduardosan)."""

@main.command()
@click.option(
    "--spec-id", required=True, help="Identificador único da spec (ex: SPEC-042)"
)
@click.option("--title", required=True, help="Título descritivo da funcionalidade")
@click.option("--author", default="local-dev", help="Autor da especificação")
def init(spec_id: str, title: str, author: str) -> None:
    """Inicializa uma nova especificação no barramento central."""
    asyncio.run(run_init(spec_id=spec_id, title=title, author=author))

@main.command()
@click.argument("spec_id")
def status(spec_id: str) -> None:
    """Exibe o progresso atual de uma especificação e seus repositórios."""
    asyncio.run(run_status(spec_id=spec_id))

@main.command()
@click.argument("spec_id")
@click.argument("task_id")
@click.argument("new_status")
@click.option("--worker", default="local-dev", help="Identificador do worker atual")
@click.option("--pr", type=int, default=None, help="Número do Pull Request aberto")
def update(
    spec_id: str, task_id: str, new_status: str, worker: str, pr: int | None
) -> None:
    """Atualiza o estado de uma subtarefa."""
    asyncio.run(
        run_update(
            spec_id=spec_id,
            task_id=task_id,
            new_status=new_status,
            worker=worker,
            pr=pr,
        )
    )

@main.command()
@click.option(
    "--spec",
    "spec_file",
    type=click.Path(),
    default=None,
    help="Caminho do arquivo de especificação",
)
@click.option(
    "--manifest",
    "manifest_file",
    type=click.Path(),
    default=None,
    help="Caminho do arquivo manifest.yaml",
)
@click.option("--spec-id", default=None, help="Identificador único da spec")
@click.option("--title", default=None, help="Título descritivo da funcionalidade")
@click.option("--author", default="local-dev", help="Autor da especificação")
@click.option(
    "--specs-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Diretório de especificações",
)
@click.option(
    "--force-new",
    is_flag=True,
    default=False,
    help="Força criação de nova spec ignorando correspondência existente",
)
@click.option(
    "--allow-upstream-fork",
    is_flag=True,
    default=False,
    help="Permite planejar tarefas em repositórios protegidos por política upstream-fork",
)
def plan(
    spec_file: str | None,
    manifest_file: str | None,
    spec_id: str | None,
    title: str | None,
    author: str,
    specs_dir: Path | None = None,
    force_new: bool = False,
    allow_upstream_fork: bool = False,
) -> None:
    """Grava ou atualiza uma nova spec e suas sub-tarefas no barramento central."""
    asyncio.run(
        run_plan(
            spec_file=spec_file,
            manifest_file=manifest_file,
            spec_id=spec_id,
            title=title,
            author=author,
            specs_dir=specs_dir,
            force_new=force_new,
            allow_upstream_fork=allow_upstream_fork,
        )
    )

@main.command()
@click.argument("spec_id")
def resume(spec_id: str) -> None:
    """Retoma o trabalho no ambiente atual identificando a próxima tarefa pendente."""
    asyncio.run(run_resume(spec_id=spec_id))

async def save_spec_for_cli(spec: SpecRun, active_store: StateStoreProtocol) -> None:
    """Salva a especificação no StateStore ativo.

    Args:
        spec: Instância do SpecRun a ser persistida.
        active_store: Store de persistência.
    """
    async with active_store:
        await active_store.save_spec(spec)

def run_spec_update(
    spec_target: str,
    user_prompt: str,
    author: str = "local-dev",
    specs_dir: Path | None = None,
    store: StateStoreProtocol | None = None,
) -> None:
    """Evolui uma especificação existente no spec-hub e no barramento central.

    Args:
        spec_target: Caminho ou identificador da especificação (ex: SPEC-008).
        user_prompt: Instrução do operador descrevendo a evolução.
        author: Autor da revisão.
        specs_dir: Diretório opcional de specs.
        store: Store opcional para persistência de estado.
    """
    resolved_dir = specs_dir or Path("specs")
    resolved_file = resolve_spec_file_path(spec_target, specs_dir=resolved_dir)
    if resolved_file is None or not resolved_file.is_file():
        console.print(f"[bold red]Erro:[/bold red] Especificação {spec_target} não encontrada.")
        return

    engine = SpecEvolutionEngine(spec_hub_dir=resolved_dir.parent)
    active_store = store or StateStore()
    current_run: SpecRun | None = None
    try:
        current_run = asyncio.run(get_spec_for_cli(resolved_file.stem, active_store))
    except (OSError, RuntimeError, ValueError):
        current_run = None

    plan = engine.analyze_spec_evolution(
        spec_path=resolved_file,
        instruction=user_prompt,
        current_run=current_run,
    )

    if plan.has_breaking_changes:
        console.print(
            "[bold yellow]⚠️  Aviso: Breaking change detectada em contratos de tarefas congeladas![/bold yellow]"
        )
        console.print(f"Versão incrementada para MAJOR: [bold red]{plan.target_version}[/bold red]")

    revision = engine.apply_evolution_to_spec(
        spec_path=resolved_file,
        plan=plan,
        author=author,
        instruction=user_prompt,
    )

    if current_run is not None:
        current_run.apply_evolution(plan.target_version, revision, plan.tasks_to_execute)
        asyncio.run(save_spec_for_cli(current_run, active_store))

    console.print(
        f"[bold green]✓[/bold green] Spec [bold cyan]{plan.spec_id}[/bold cyan] "
        f"evoluída para versão [bold cyan]{plan.target_version}[/bold cyan] "
        f"({len(plan.frozen_tasks)} congeladas, {len(plan.tasks_to_execute)} a executar)."
    )
    sync_spec_issue_best_effort(
        resolved_file,
        comment=f"✏️ Spec evoluída para {plan.target_version}: {user_prompt[:200]}",
        sync_body=True,
    )

@main.group(name="spec")
def spec_group() -> None:
    """Comandos para gerenciamento do ciclo de vida de especificações (SDD)."""

def select_spec_pipeline_agent(
    project_root: Path,
    agent_name: str | None,
    model_name: str | None,
    ci: bool,
) -> DetectedAgent | None:
    """Detecta e seleciona o agente de IA para execução de pipeline de spec.

    Args:
        project_root: Raiz do módulo ou workspace local.
        agent_name: Identificador explícito opcional do agente.
        model_name: Modelo explícito opcional para sobrescrever o padrão.
        ci: Indica execução não-interativa em CI/CD.

    Returns:
        `DetectedAgent` selecionado ou `None` se nenhum estiver disponível.

    Raises:
        click.ClickException: Quando o agente explicitamente solicitado não existe.
    """
    detector = AgentDetector()
    selector = AgentSelector()
    agents = detector.detect_all(project_root=project_root)
    try:
        chosen = selector.select(
            agents,
            requested_agent_id=agent_name,
            ci_mode=ci,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if chosen is not None and model_name:
        return dataclasses.replace(chosen, default_model=model_name)
    return chosen

def execute_spec_pipeline_cmd(
    spec_target: str,
    manifest_file: Path | None,
    project_path: Path,
    config_file: Path | None,
    ci: bool,
    agent_name: str | None,
    model_name: str | None,
    closure_only: bool = False,
) -> None:
    """Executa o orquestrador `HarnessOrchestrator` para `spec run` ou `spec finish`.

    Args:
        spec_target: Caminho ou identificador da especificação.
        manifest_file: Caminho opcional do `manifest.yaml`.
        project_path: Raiz do módulo ou workspace local.
        config_file: Caminho opcional do `config.yaml`.
        ci: Indica execução não-interativa em CI/CD.
        agent_name: Agente explícito opcional.
        model_name: Modelo explícito opcional.
        closure_only: Quando verdadeiro, executa apenas o fechamento (Gate 5).

    Raises:
        click.ClickException: Quando o arquivo de especificação não é localizado.
        SystemExit: Com código 1 quando a execução termina com falha não-bloqueada.
    """
    manifest = find_manifest_path(
        workspace_root=project_path,
        explicit_path=manifest_file,
    )
    resolved_file = resolve_spec_file_path(
        spec_target=spec_target,
        manifest_path=manifest,
        workspace_root=project_path,
    )
    if resolved_file is None or not resolved_file.is_file():
        raise click.ClickException(f"Arquivo ou ID {spec_target} não encontrado.")

    chosen_agent = select_spec_pipeline_agent(project_path, agent_name, model_name, ci)
    spec_hub_dir = manifest.parent if manifest is not None else None
    orchestrator = HarnessOrchestrator(
        project_root=project_path,
        config_path=config_file,
        spec_hub_dir=spec_hub_dir,
    )
    outcome = asyncio.run(
        orchestrator.run_pipeline(
            spec_path=resolved_file,
            manifest_path=manifest,
            ci_mode=ci,
            auto_verify=True,
            selected_agent=chosen_agent,
            closure_only=closure_only,
        )
    )
    task_label = outcome.active_task_id or "concluída"
    console.print(
        f"[bold green]✓[/bold green] Orquestrador `harness spec "
        f"{'finish' if closure_only else 'run'}` para "
        f"[bold cyan]{outcome.spec_id}[/bold cyan]: "
        f"tarefa={task_label} | onda={outcome.wave} | "
        f"status={outcome.task_status.value}"
    )
    if outcome.feedback:
        console.print(outcome.feedback)
    pipeline_failed = (
        outcome.task_status != TaskState.READY
        and not outcome.all_waves_complete
        and not outcome.blocked_by_dep
        and not outcome.is_awaiting_closure
    )
    if closure_only and not pipeline_failed:
        close_spec_issue_best_effort(resolved_file, outcome.spec_id, spec_hub_dir)
    if pipeline_failed:
        raise SystemExit(1)

@spec_group.command(name="start")
@click.argument("title")
@click.option(
    "--dir",
    "specs_dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório onde a spec será criada (padrão: spec-hub/specs)",
)
@click.option(
    "--create-issue/--no-create-issue",
    default=True,
    help="Cria/reutiliza Issue de rastreamento no repositório GitHub do Spec Hub",
)
@click.option(
    "--repo",
    default="",
    help="Repositório GitHub explícito (owner/repo) para a Issue de rastreamento",
)
def spec_start_cmd(
    title: str,
    specs_dir: Path | None,
    create_issue: bool = True,
    repo: str = "",
) -> None:
    """Inicia uma nova especificação técnica (criação de rascunho em DRAFT)."""
    manifest = find_manifest_path(workspace_root=Path("."))
    resolved_dir = resolve_specs_directory(
        specs_dir=specs_dir,
        manifest_path=manifest,
        workspace_root=Path("."),
    )
    spec_file = create_spec_draft(title=title, specs_dir=resolved_dir)
    console.print(
        "[bold green]✓[/bold green] Nova especificação criada: "
        f"[bold cyan]{spec_file}[/bold cyan]"
    )
    if create_issue:
        sync_spec_issue_best_effort(spec_file, sync_body=False, repo=repo)
    console.print("  • Status inicial: [bold yellow]DRAFT[/bold yellow]")
    console.print(
        "  • Para aprovar após refinar com IA: "
        f"[bold white]harness spec approve {spec_file}[/bold white]"
    )

@spec_group.command(name="run")
@click.argument("spec_target", type=str)
@click.option(
    "--manifest",
    "manifest_file",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho opcional para o manifest.yaml do spec-hub",
)
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do módulo local",
)
@click.option(
    "--config",
    "config_file",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho opcional para o arquivo config.yaml local",
)
@click.option(
    "--ci",
    is_flag=True,
    default=False,
    help="Executa em modo CI/Remoto desatendido",
)
@click.option("--agent", "agent_name", default=None, help="Agente a executar.")
@click.option("--model", "model_name", default=None, help="Modelo a usar.")
def spec_run_cmd(
    spec_target: str,
    manifest_file: Path | None,
    project_path: Path,
    config_file: Path | None,
    ci: bool,
    agent_name: str | None,
    model_name: str | None,
) -> None:
    """Executa o pipeline autônomo completo de ondas standalone."""
    execute_spec_pipeline_cmd(
        spec_target=spec_target,
        manifest_file=manifest_file,
        project_path=project_path,
        config_file=config_file,
        ci=ci,
        agent_name=agent_name,
        model_name=model_name,
        closure_only=False,
    )

@spec_group.command(name="continue")
@click.argument("spec_id")
def spec_continue_cmd(spec_id: str) -> None:
    """Continua a execução de uma spec após pausa ou bloqueio."""
    asyncio.run(run_resume(spec_id=spec_id))

@spec_group.command(name="finish")
@click.argument("spec_target", type=str)
@click.option(
    "--manifest",
    "manifest_file",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho opcional para o manifest.yaml do spec-hub",
)
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do módulo ou workspace local",
)
@click.option(
    "--config",
    "config_file",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho opcional para o arquivo config.yaml local",
)
@click.option(
    "--ci",
    is_flag=True,
    default=False,
    help="Executa em modo CI/Remoto desatendido",
)
@click.option("--agent", "agent_name", default=None, help="Agente a executar.")
@click.option("--model", "model_name", default=None, help="Modelo a usar.")
def spec_finish_cmd(
    spec_target: str,
    manifest_file: Path | None,
    project_path: Path,
    config_file: Path | None,
    ci: bool,
    agent_name: str | None,
    model_name: str | None,
) -> None:
    """Executa o fechamento transacional da spec (Gate 5, Langfuse, PRs)."""
    execute_spec_pipeline_cmd(
        spec_target=spec_target,
        manifest_file=manifest_file,
        project_path=project_path,
        config_file=config_file,
        ci=ci,
        agent_name=agent_name,
        model_name=model_name,
        closure_only=True,
    )

@spec_group.command(name="update")
@click.argument("spec_target")
@click.option("--prompt", "-p", "user_prompt", required=True, help="Instrução de evolução da spec")
@click.option("--author", default="local-dev", help="Autor da evolução")
@click.option(
    "--specs-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Diretório de especificações",
)
def spec_update_cmd(
    spec_target: str,
    user_prompt: str,
    author: str,
    specs_dir: Path | None,
) -> None:
    """Evolui uma especificação existente preservando tarefas concluídas como congeladas."""
    run_spec_update(
        spec_target=spec_target,
        user_prompt=user_prompt,
        author=author,
        specs_dir=specs_dir,
    )

@spec_group.command(name="plan")
@click.option(
    "--spec",
    "spec_file",
    type=click.Path(),
    default=None,
    help="Caminho do arquivo de especificação",
)
@click.option(
    "--manifest",
    "manifest_file",
    type=click.Path(),
    default=None,
    help="Caminho do arquivo manifest.yaml",
)
@click.option("--spec-id", default=None, help="Identificador único da spec")
@click.option("--title", default=None, help="Título descritivo da funcionalidade")
@click.option("--author", default="local-dev", help="Autor da especificação")
@click.option(
    "--specs-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Diretório de especificações",
)
@click.option(
    "--force-new",
    is_flag=True,
    default=False,
    help="Força criação de nova spec ignorando correspondência existente",
)
@click.option(
    "--allow-upstream-fork",
    is_flag=True,
    default=False,
    help="Permite planejar tarefas em repositórios protegidos por política upstream-fork",
)
def spec_plan_cmd(
    spec_file: str | None,
    manifest_file: str | None,
    spec_id: str | None,
    title: str | None,
    author: str,
    specs_dir: Path | None,
    force_new: bool,
    allow_upstream_fork: bool = False,
) -> None:
    """Planeja ou registra uma especificação no barramento central."""
    asyncio.run(
        run_plan(
            spec_file=spec_file,
            manifest_file=manifest_file,
            spec_id=spec_id,
            title=title,
            author=author,
            specs_dir=specs_dir,
            force_new=force_new,
            allow_upstream_fork=allow_upstream_fork,
        )
    )

@spec_group.command(name="status")
@click.argument("spec_id")
def spec_status_cmd(spec_id: str) -> None:
    """Exibe o progresso atual de uma especificação e suas tarefas."""
    asyncio.run(run_status(spec_id=spec_id))

@spec_group.command(name="approve")
@click.argument("spec_target")
@click.option("--author", default="antigravity", help="Agente autor da spec")
@click.option(
    "--specs-dir",
    default=None,
    type=click.Path(path_type=Path),
    help="Diretório de especificações",
)
def spec_approve_cmd(
    spec_target: str,
    author: str,
    specs_dir: Path | None,
) -> None:
    """Aprova formalmente uma especificação e sincroniza o mapa de capacidades (Gate 2)."""
    resolved_file = resolve_spec_file_path(spec_target, specs_dir=specs_dir)
    if resolved_file is None or not resolved_file.is_file():
        console.print(f"[bold red]Erro:[/bold red] Especificação {spec_target} não encontrada.")
        return
    success = approve_spec(resolved_file, author_agent=author)
    if success:
        console.print(
            f"[bold green]✓[/bold green] Spec [bold cyan]{spec_target}[/bold cyan] "
            "aprovada e mapa de capacidades sincronizado."
        )
        sync_spec_issue_best_effort(
            resolved_file,
            comment="✅ Gate 2 aprovado (`APPROVED`).",
            sync_body=True,
        )

@spec_group.command(name="sync-hub")
@click.option(
    "--repo-spec",
    "repo_spec_path",
    type=click.Path(path_type=Path),
    required=True,
    help="Caminho da sub-spec no repositório spoke",
)
@click.option(
    "--hub-spec",
    "hub_spec_path",
    type=click.Path(path_type=Path),
    required=True,
    help="Caminho da spec mestre no spec-hub",
)
@click.option(
    "--workspace-root",
    "workspace_root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz do workspace de repositórios",
)
def spec_sync_hub_cmd(
    repo_spec_path: Path,
    hub_spec_path: Path,
    workspace_root: Path | None,
) -> None:
    """Sincroniza sub-spec do spoke de volta para o spec-hub mestre."""

    outcome = sync_spoke_spec_to_hub(
        spoke_spec_path=repo_spec_path,
        hub_spec_path=hub_spec_path,
    )
    if not outcome.success:
        console.print(f"[bold red]Erro ao sincronizar spec-hub:[/bold red] {outcome.message}")
        raise click.ClickException(outcome.message)
    console.print(
        f"[bold green]✓ Spec {outcome.spec_id} sincronizada no spec-hub com sucesso![/bold green] "
        f"Seções atualizadas: {', '.join(outcome.updated_sections) if outcome.updated_sections else 'nenhuma'}"
    )

def run_get_spec(
    spec_id: str,
    store: StateStoreProtocol | None = None,
) -> None:
    """Executa o `get-spec` read-only: imprime o SpecRun em JSON.

    Args:
        spec_id: Referência da spec (`ecosistema/SPEC-XXX` ou `SPEC-XXX`).
        store: Instância opcional de persistência.
    """
    active_store = store or StateStore()
    spec = asyncio.run(get_spec_for_cli(spec_id, active_store))
    if spec is None:
        console.print(
            f"[bold red]Erro:[/bold red] Spec [bold cyan]{spec_id}[/bold cyan] "
            "não encontrada."
        )
        raise SystemExit(1)
    console.print_json(json.dumps(spec.model_dump(mode="json")))

async def get_spec_for_cli(
    spec_id: str, active_store: StateStoreProtocol
) -> SpecRun | None:
    async with active_store:
        return await active_store.get_spec(spec_id)

@main.command(name="get-spec")
@click.argument("spec_id")
def get_spec_cmd(spec_id: str) -> None:
    """Imprime o SpecRun como JSON (read-only, para agentes e integrações)."""
    run_get_spec(spec_id=spec_id)

# ============================================================
# Flywheel Management Commands (Onda 1 - SPEC-009)
# ============================================================



# ============================================================
# Config and Flywheel Module Imports (lazy loaded)
# ============================================================

def resolve_spec_file_context(
    spec_file: str, manifest_file: str | None
) -> tuple[Path | None, str, str, dict[str, SubTask]] | None:
    """Resolve o contexto de arquivo de spec e manifest para o run_plan.

    Auto-descobre manifest.yaml quando não fornecido (cwd do arquivo, pai ou
    o hub declarado oficialmente).

    Args:
        spec_file: Caminho informado pelo operador.
        manifest_file: Manifest do hub, quando declarado.

    Returns:
        Tupla `(manifest_resolvido, spec_id, title, subtasks)` — None quando
        o arquivo informado não existe (erro já impresso no console).
    """
    file_path = Path(spec_file)
    if not file_path.exists():
        console.print(f"[bold red]Erro:[/bold red] Arquivo {spec_file} não encontrado.")
        return None

    # Auto-descobre manifest.yaml se não fornecido
    target_manifest = Path(manifest_file) if manifest_file else None
    if target_manifest is None:
        # Procura no diretório pai ou no hub paralax-spec-hub
        candidate_same_dir = file_path.parent / "manifest.yaml"
        candidate_parent = file_path.parent.parent / "manifest.yaml"
        if candidate_same_dir.exists():
            target_manifest = candidate_same_dir
        elif candidate_parent.exists():
            target_manifest = candidate_parent

    raw_text = file_path.read_text(encoding="utf-8")
    frontmatter, _ = extract_yaml_frontmatter(raw_text)
    declared_targets = frontmatter.get("target_repositories")
    if isinstance(declared_targets, list) and declared_targets:
        spec_run = parse_spec_with_waves(file_path, manifest_path=target_manifest)
        return target_manifest, spec_run.spec_id, spec_run.title, spec_run.tasks

    parsed_id, parsed_title, parsed_subtasks = parse_spec_markdown(
        file_path,
        manifest_path=target_manifest,
        ecosystem=load_manifest_project(target_manifest),
    )
    return target_manifest, parsed_id, parsed_title, parsed_subtasks


# Register extracted domain Click groups and top-level commands on the composition root.
main.add_command(cap_group)
main.add_command(sync_group)
main.add_command(mcp_group)
main.add_command(learn_group)
main.add_command(change_group)
main.add_command(hub_group)
main.add_command(workspace_group)
main.add_command(baseline_group)
main.add_command(bug_group)
main.add_command(deps_group)
main.add_command(issue_group)
main.add_command(flywheel_group)
main.add_command(install_cmd)
main.add_command(map_all_cmd)
main.add_command(judge_cmd)
main.add_command(setup_cmd)
main.add_command(config_cmd)
main.add_command(release_cmd)
main.add_command(audit_cmd)
main.add_command(verify_cmd)
