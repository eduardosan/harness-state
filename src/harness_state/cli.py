"""Interface de linha de comando para o harness-state."""

import asyncio
import dataclasses
import json
import subprocess
from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console
from rich.table import Table

from harness_state.agents import AgentDetector, AgentSelector, DetectedAgent
from harness_state.client import StateStore, StateStoreProtocol
from harness_state.models import SpecRun, SubTask, TaskState
from harness_state.orchestrator import HarnessOrchestrator, parse_spec_with_waves
from harness_state.spec.discovery import SpecDiscoveryEngine
from harness_state.spec.evolution import SpecEvolutionEngine
from harness_state.spec.lifecycle import (
    approve_spec,
    create_spec_draft,
    extract_yaml_frontmatter,
    resolve_spec_file_path,
    resolve_specs_directory,
)
from harness_state.spec_parser import parse_spec_tasks
from harness_state.workspace import find_manifest_path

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
    from harness_state.change_orchestrator import (
        check_upstream_fork_guard,
        describe_restricted_repos,
    )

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
    from importlib.metadata import entry_points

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
    if (
        outcome.task_status != TaskState.READY
        and not outcome.all_waves_complete
        and not outcome.blocked_by_dep
        and not outcome.is_awaiting_closure
    ):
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
def spec_start_cmd(title: str, specs_dir: Path | None) -> None:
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
    allow_upstream_fork: bool,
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
    from harness_state.spec.fanout import sync_spoke_spec_to_hub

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


@main.command(name="judge")
@click.option(
    "--local",
    is_flag=True,
    default=False,
    help="Executa a auto-avaliação do Judge Local contra as 3 regras normativas",
)
@click.option(
    "--fast",
    is_flag=True,
    default=False,
    help="Executa o Judge em voto único consolidado (< 1 min)",
)
@click.option(
    "--out-file",
    type=click.Path(path_type=Path),
    default=None,
    help="Arquivo de saída com o resultado consolidado do Judge em JSON",
)
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do repositório para avaliação local",
)
@click.option(
    "--base-ref",
    default=None,
    help="Referência Git base para comparação do diff no Judge Local",
)
def judge_cmd(
    local: bool,
    fast: bool,
    out_file: Path | None,
    repo_dir: Path | None,
    base_ref: str | None,
) -> None:
    """Executa o LLM-as-a-Judge canônico ou a auto-avaliação local."""
    from harness_state.judge import evaluate_local_diff

    if local:
        eval_result = evaluate_local_diff(
            repo_dir=repo_dir,
            base_ref=base_ref,
            out_file=out_file,
        )
        if eval_result.is_approved:
            console.print(
                "[bold green]✓ Auto-avaliação do Judge Local: APROVADO "
                f"({eval_result.compliance_score}/100)[/bold green]"
            )
            raise SystemExit(0)
        console.print(
            "[bold red]✗ Auto-avaliação do Judge Local: REJEITADO "
            f"({eval_result.compliance_score}/100)[/bold red]"
        )
        for violation in eval_result.violations:
            console.print(f"  [red]• {violation}[/red]")
        raise SystemExit(1)


# ============================================================
# Flywheel Management Commands (Onda 1 - SPEC-009)
# ============================================================


@click.group(name="flywheel")
def flywheel_group() -> None:
    """Gerencia o lifecycle do Flywheel Execution Engine.

    Comandos para inicializar, atualizar e monitorar instâncias do flywheel
    que rodam pipelines instalados via harness-state.
    """


@flywheel_group.command(name="init")
@click.argument("path", type=click.Path(path_type=Path))
@click.option(
    "--version",
    default=None,
    help="Versão fixa do harness-state/agentic-flywheel (ex: 0.4.0)",
)
@click.option(
    "--config",
    type=click.Path(path_type=Path),
    default=None,
    help="Arquivo de configuração customizado",
)
@click.option(
    "--harness-ref",
    default="main",
    show_default=True,
    help="Ref (branch ou tag) do harness-state usada nos thin callers",
)
def flywheel_init(
    path: Path, version: str | None, config: Path | None, harness_ref: str
) -> None:
    """Inicializa um novo Flywheel Execution Engine em <path>.

    Cria estrutura de pastas, pyproject.toml com dependências,
    workflows CI thin callers e config.yaml inicial.
    """
    from .flywheel import init_flywheel

    init_flywheel(path, version=version, config_file=config, harness_ref=harness_ref)


@flywheel_group.command(name="update")
@click.argument("path", type=click.Path(path_type=Path))
@click.option(
    "--version",
    default=None,
    help="Versão fixa do harness-state/agentic-flywheel (ex: 0.4.1)",
)
@click.option(
    "--harness-ref",
    default="main",
    show_default=True,
    help="Ref (branch ou tag) do harness-state usada nos thin callers",
)
@click.option(
    "--dry-run", is_flag=True, help="Apenas mostra o que seria alterado sem aplicar"
)
@click.option(
    "--sync/--no-sync",
    "sync_deps",
    default=True,
    show_default=True,
    help="Executa `uv sync` após regenerar workflows (use --no-sync para atualizar apenas CI/CD)",
)
def flywheel_update(
    path: Path,
    version: str | None,
    harness_ref: str,
    dry_run: bool,
    sync_deps: bool,
) -> None:
    """Atualiza um Flywheel existente: regenera workflows thin callers, bump de versões e valida imports."""
    from .flywheel import update_flywheel

    update_flywheel(
        path,
        version=version,
        dry_run=dry_run,
        harness_ref=harness_ref,
        sync_deps=sync_deps,
    )


@flywheel_group.command(name="status")
@click.argument("path", type=click.Path(path_type=Path))
def flywheel_status(path: Path) -> None:
    """Mostra health check do flywheel: versões instaladas vs disponíveis, validação de imports."""
    from .flywheel import check_flywheel_status

    check_flywheel_status(path)


@flywheel_group.command(name="update-all")
@click.option("--dry-run", is_flag=True, help="Apenas mostra o que seria feito")
@click.option(
    "--strategy",
    type=click.Choice(["patch", "minor", "major"]),
    default="patch",
    help="Estratégia semver para release",
)
@click.option(
    "--only", default=None, help="Atualiza apenas um flywheel específico pelo nome"
)
def flywheel_update_all(dry_run: bool, strategy: str, only: str | None) -> None:
    """Atualiza todos os flywheels configurados no config.yaml com release automático."""
    from .flywheel import update_all_flywheels

    update_all_flywheels(
        dry_run=dry_run, strategy=only or None, strategy_semver=strategy
    )


main.add_command(flywheel_group)


@click.group(name="hub")
def hub_group() -> None:
    """Gerencia a criação e atualização de CI/CD de Spec Hubs federados (SPEC-015)."""


@hub_group.command(name="init")
@click.argument("path", type=click.Path(path_type=Path))
@click.option(
    "--project",
    required=True,
    help="Nome lógico do projeto no ecossistema (ex: harness)",
)
@click.option(
    "--org",
    default="eduardosan",
    show_default=True,
    help="Organização ou usuário GitHub proprietário do Spec Hub",
)
@click.option(
    "--flywheel-repo",
    default="eduardosan/agentic-flywheel",
    show_default=True,
    help="Repositório org/repo do Flywheel Execution Engine",
)
@click.option(
    "--harness-ref",
    default="main",
    show_default=True,
    help="Ref (branch ou tag) do harness-state usada nos thin callers",
)
@click.option(
    "--with-superpowers/--no-superpowers",
    "with_superpowers",
    default=False,
    help="Baixa skills upstream do Superpowers junto com o catálogo local",
)
def hub_init_cmd(
    path: Path,
    project: str,
    org: str,
    flywheel_repo: str,
    harness_ref: str,
    with_superpowers: bool,
) -> None:
    """Instancia um novo Spec Hub federado em <path>."""
    from .hub import init_spec_hub

    init_spec_hub(
        path=path,
        project=project,
        org=org,
        flywheel_repo=flywheel_repo,
        harness_ref=harness_ref,
        with_superpowers=with_superpowers,
    )


@hub_group.command(name="update")
@click.argument("path", type=click.Path(path_type=Path), default=Path("."))
@click.option(
    "--harness-ref",
    default="main",
    show_default=True,
    help="Ref (branch ou tag) do harness-state usada nos thin callers",
)
@click.option(
    "--flywheel-repo",
    default=None,
    help="Sobrescreve o repositório org/repo do Flywheel (padrão: inferido do manifest.yaml)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Apenas exibe os workflows que seriam atualizados sem alterar o disco",
)
@click.option(
    "--with-superpowers/--no-superpowers",
    "with_superpowers",
    default=False,
    help="Sincroniza skills upstream do Superpowers",
)
@click.option(
    "--skip-workflows",
    is_flag=True,
    default=False,
    help="Sincroniza apenas skills, sensores e diretrizes sem sobrescrever .github/workflows/",
)
def hub_update_cmd(
    path: Path,
    harness_ref: str,
    flywheel_repo: str | None,
    dry_run: bool,
    with_superpowers: bool,
    skip_workflows: bool,
) -> None:
    """Atualiza os workflows thin callers e sensores de um Spec Hub existente."""
    from .hub import update_spec_hub

    update_spec_hub(
        path=path,
        harness_ref=harness_ref,
        flywheel_repo=flywheel_repo,
        dry_run=dry_run,
        with_superpowers=with_superpowers,
        skip_workflows=skip_workflows,
    )


@hub_group.command(name="migrate")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do spec-hub legado a converter",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=Path(".."),
    show_default=True,
    help="Diretório pai onde os spokes estão clonados",
)
@click.option(
    "--req-prefix",
    "req_prefixes",
    multiple=True,
    help="Mapeamento cap_id=PREFIX (pode repetir)",
)
@click.option(
    "--remove-legacy/--keep-legacy",
    default=True,
    show_default=True,
    help="Remove capabilities/*/capability.yaml após conversão",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Apenas simula a migração e exibe o relatório",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite o relatório em JSON",
)
def hub_migrate_cmd(
    spec_hub_dir: Path,
    workspace_root: Path,
    req_prefixes: tuple[str, ...],
    remove_legacy: bool,
    dry_run: bool,
    json_output: bool,
) -> None:
    """Converte um spec-hub legado (`capability.yaml` + `specs/SPEC-*.md`) para SDD v2."""
    from .spec.legacy_migration import migrate_legacy_spec_hub

    prefix_map: dict[str, str] = {}
    for entry in req_prefixes:
        if "=" not in entry:
            raise click.ClickException(
                f"Formato inválido para --req-prefix: '{entry}' (esperado cap=PREFIX)."
            )
        cap_id, prefix = entry.split("=", 1)
        prefix_map[cap_id.strip()] = prefix.strip().upper()

    report = migrate_legacy_spec_hub(
        spec_hub_dir=spec_hub_dir.resolve(),
        workspace_root=workspace_root.resolve(),
        req_prefixes=prefix_map,
        remove_legacy=remove_legacy,
        dry_run=dry_run,
    )
    if json_output:
        click.echo(json.dumps(report, indent=2, ensure_ascii=False))
        return
    console.print(
        f"[bold green]✓[/bold green] Migração {'simulada' if dry_run else 'concluída'}: "
        f"{len(report['specs_mapped'])} specs mapeadas em {len(report['capabilities'])} capabilities."
    )
    if report["specs_without_capability"]:
        console.print(f"  Sem capability: {report['specs_without_capability']}")
    for warning in report["warnings"]:
        console.print(f"  [yellow]Aviso:[/yellow] {warning}")


main.add_command(hub_group)


@main.command(name="install")
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do pacote local onde as skills e o pipeline serão instalados",
)
@click.option(
    "--with-superpowers/--no-superpowers",
    "with_superpowers",
    default=True,
    help="Instala as skills do Superpowers junto com as skills do harness (padrão: ativado)",
)
@click.option(
    "--ci",
    is_flag=True,
    default=False,
    help="Modo CI não-interativo",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do spec-hub para sincronizar regras do ecossistema",
)
def install_cmd(
    project_path: Path,
    with_superpowers: bool,
    ci: bool,
    spec_hub_dir: Path | None,
) -> None:
    """Instala templates de harness, skills de hub/spoke e Superpowers."""
    from harness_state.installer import install_module_harness

    res = install_module_harness(
        project_path,
        with_superpowers=False if ci else with_superpowers,
        spec_hub_dir=spec_hub_dir,
    )
    console.print(
        f"[bold green]✓ Harness instalado com sucesso em {res.project_root} (linguagem: {res.language})[/bold green]"
    )


@main.command(name="setup")
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do módulo local ou CI",
)
@click.option(
    "--ci",
    is_flag=True,
    default=False,
    help="Executa em modo CI/Cloud",
)
def setup_cmd(project_path: Path, ci: bool) -> None:
    """Gera e valida o config.yaml do Harness a partir do ambiente ou local."""
    from harness_state.config import (
        ConfigurationError,
        apply_config_to_environment,
        load_harness_config,
    )

    try:
        if project_path.suffix in (".yaml", ".yml"):
            cfg, cfg_path = load_harness_config(
                explicit_path=project_path,
                ensure_exists=True,
            )
        else:
            cfg, cfg_path = load_harness_config(
                project_root=project_path,
                ensure_exists=True,
            )
        apply_config_to_environment(config=cfg, config_path=cfg_path, ci_mode=ci)
        console.print(
            f"[bold green]✓[/bold green] Configuração do Harness validada em: "
            f"[bold cyan]{cfg_path}[/bold cyan]"
        )
    except ConfigurationError as exc:
        raise click.ClickException(f"Erro de configuração: {exc}") from exc


@main.command(name="config")
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do módulo local",
)
@click.option(
    "--config-file",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho explícito do config.yaml",
)
def config_cmd(project_path: Path, config_file: Path | None) -> None:
    """Exibe resumo sanitizado da configuração ativa do Harness."""
    from harness_state.config import load_harness_config

    cfg, cfg_path = load_harness_config(
        project_root=project_path,
        explicit_path=config_file,
        ensure_exists=False,
    )
    summary = {
        "config_path": str(cfg_path),
        "version": cfg.version,
        "redis_configured": bool(cfg.redis.internal_host or cfg.redis.external_host),
        "elasticsearch_index": cfg.elasticsearch.index,
        "llm_default_model": cfg.llm.default_model,
        "llm_judge_model": cfg.llm.judge_model,
        "spec_hub_repo": cfg.spec_hub.default_repo,
    }
    click.echo(json.dumps(summary, indent=2, ensure_ascii=False))


@main.command(name="release")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Diretório do repositório alvo",
)
@click.option(
    "--strategy",
    type=click.Choice(["patch", "minor", "major"]),
    default="patch",
    help="Estratégia semver para release",
)
def release_cmd(repo_dir: Path, strategy: str) -> None:
    """Calcula ou emite a próxima release semântica do repositório."""
    from harness_state.release import (
        compute_next_release_tag,
        get_repo_declared_version,
        get_repo_latest_release_tag,
    )

    latest_tag = get_repo_latest_release_tag(repo_dir) or get_repo_declared_version(
        repo_dir
    )
    next_tag, next_version, bump_part = compute_next_release_tag(
        latest_tag=latest_tag,
        explicit_bump=strategy,
    )
    console.print(
        f"Próxima tag de release: [bold cyan]{next_tag}[/bold cyan] (versão: {next_version}, bump: {bump_part})"
    )


@main.command(name="audit")
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do repositório a ser auditado",
)
@click.option(
    "--mask-sensitive-data",
    "check_sensitive",
    is_flag=True,
    default=True,
    help="Executa a verificação mask-sensitive-data (§7 SPEC-009)",
)
def audit_cmd(project_path: Path, check_sensitive: bool) -> None:
    """Audita repositório quanto a dados sensíveis e conformidade."""
    from harness_state.audit import audit_sensitive_data

    if check_sensitive:
        offenders = audit_sensitive_data(project_path.resolve())
        if offenders:
            console.print(
                "[bold red]Violações de dados sensíveis encontradas:[/bold red]"
            )
            for off in offenders:
                console.print(f"  [red]✗[/red] {off}")
            raise click.ClickException("Auditoria de mask-sensitive-data falhou.")
        console.print(
            "[bold green]✓ mask-sensitive-data: Nenhuma violação detectada.[/bold green]"
        )


def run_local_verify(project_root: Path) -> bool:
    """Executa verificação estática local de conformidade (ast_sensor, complexidade).

    Args:
        project_root: Diretório raiz do módulo a ser verificado.

    Returns:
        True se todas as verificações foram bem-sucedidas, False caso contrário.
    """
    from harness_state.sensors.ast_sensor import AstSensor, collect_paths
    from harness_state.sensors.complexity_sensor import run_complexity_sensor

    console.print(f"[bold blue]Iniciando verificação estática em {project_root}...[/bold blue]")
    passed = True

    py_files = [
        p for p in project_root.rglob("*.py")
        if not any(part.startswith(".") for part in p.parts)
    ]
    if py_files:
        collected = collect_paths([str(project_root)])
        violations = AstSensor().run(collected)
        if violations:
            console.print(f"[bold red]✗ AST Sensor:[/bold red] {len(violations)} violações detectadas.")
            for v in violations[:10]:
                console.print(f"  [red]- {v.rule}: {v.message} ({v.line}:{v.column})[/red]")
            passed = False
        else:
            console.print("[bold green]✓ AST Sensor: Aprovado sem violações.[/bold green]")

    complexity_violations = run_complexity_sensor([str(project_root)])
    if complexity_violations:
        console.print(f"[bold red]✗ Complexidade Cognitiva:[/bold red] {len(complexity_violations)} violações detectadas.")
        for cv in complexity_violations[:10]:
            console.print(f"  [red]- {cv.file_path}:{cv.line} - {cv.function_name} (complexidade: {cv.complexity})[/red]")
        passed = False
    else:
        console.print("[bold green]✓ Complexidade Cognitiva: Aprovada.[/bold green]")

    return passed


@main.command(name="verify")
@click.option(
    "--path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    help="Raiz do repositório a ser verificado",
)
def verify_cmd(project_path: Path) -> None:
    """Verificação estática local de conformidade (ast_sensor, complexidade, pyright)."""
    success = run_local_verify(project_path.resolve())
    if not success:
        raise click.ClickException("Verificação estática falhou.")
    console.print("[bold green]✓ Conformidade estática aprovada.[/bold green]")


def resolve_spec_hub_directory(spec_hub_dir: Path | None) -> Path:
    """Resolve o diretório raiz do `<project>-spec-hub` (explícito ou auto-descoberto).

    Args:
        spec_hub_dir: Caminho explícito informado via CLI ou None.

    Returns:
        Caminho validado do diretório `spec-hub`.

    Raises:
        click.ClickException: Quando nenhum spec-hub válido é localizado.
    """
    if spec_hub_dir is not None:
        if spec_hub_dir.is_dir():
            return spec_hub_dir
        raise click.ClickException(f"spec-hub não encontrado: {spec_hub_dir}")

    candidates = [
        Path("../harness-spec-hub"),
        Path("../paralax-spec-hub"),
        Path("../../harness-spec-hub"),
        Path("../../paralax-spec-hub"),
        Path("."),
    ]
    for cand in candidates:
        if (cand / "manifest.yaml").is_file() and (cand / "capabilities").is_dir():
            return cand
    raise click.ClickException(
        "spec-hub não encontrado. Especifique via --spec-hub-dir."
    )


def render_capability_tree(spec_hub_dir: Path) -> None:
    """Exibe a árvore `Produto → Capability → REQ-ID → Status/Drift`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
    """
    from harness_state.capabilities import (
        load_all_capability_nodes,
        load_all_requirements,
    )

    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    req_specs = [req for req, _ in load_all_requirements(spec_hub_dir)]
    reqs_by_cap: dict[str, list[Any]] = {}
    for req in req_specs:
        reqs_by_cap.setdefault(req.capability, []).append(req)

    if not cap_nodes:
        console.print("[yellow]Nenhuma Living Capability Spec (.md) encontrada.[/yellow]")
        return

    table = Table(title=f"Living Capabilities ({spec_hub_dir.name})")
    table.add_column("Fase", justify="right", no_wrap=True)
    table.add_column("Capability", style="cyan", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Drift / Hotspot")
    table.add_column("Depende de")
    table.add_column("Requisitos (REQ-IDs)")

    for cap in sorted(cap_nodes, key=lambda c: (c.phase, c.capability_id)):
        deps_str = ", ".join(cap.depends_on_capabilities) or "—"
        flags = "⚠️ drift" if cap.drift else "✓ ok"
        if cap.capability_hotspot:
            flags = f"{flags} | 🔥 hotspot"
        cap_reqs = reqs_by_cap.get(cap.capability_id, [])
        reqs_str = ", ".join(f"{r.req_id} ({r.status})" for r in cap_reqs) or "—"
        table.add_row(
            str(cap.phase),
            cap.capability_id,
            cap.status,
            flags,
            deps_str,
            reqs_str,
        )

    console.print(table)


def render_capability_detail(spec_hub_dir: Path, capability_id: str) -> None:
    """Exibe os detalhes completos de uma Living Capability Spec.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        capability_id: Identificador da capability alvo.

    Raises:
        click.ClickException: Quando a capability não é encontrada.
    """
    from harness_state.capabilities import (
        load_all_capability_nodes,
        load_all_requirements,
    )

    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    target = next((c for c in cap_nodes if c.capability_id == capability_id), None)
    if target is None:
        raise click.ClickException(f"Capability '{capability_id}' não encontrada.")

    req_specs = [
        req
        for req, _ in load_all_requirements(spec_hub_dir)
        if req.capability == capability_id
    ]
    console.print(f"[bold cyan]{target.capability_id}[/bold cyan] (v{target.version}, fase {target.phase}, status: {target.status})")
    console.print(f"  Depende de: {', '.join(target.depends_on_capabilities) or '—'}")
    console.print("  Code owners:")
    for owner in target.code_owners:
        syms = f" [{', '.join(owner.symbols)}]" if owner.symbols else ""
        console.print(f"    - {owner.repo}:{owner.path}{syms}")
    console.print("  Contratos:")
    for contract in target.contracts:
        console.print(f"    - {contract.symbol}{contract.signature}")
    console.print("  Requisitos:")
    for req in req_specs:
        console.print(
            f"    - {req.req_id} ({req.status}, {len(req.test_refs)} tests)"
        )


@main.group(name="cap")
def cap_group() -> None:
    """Navegação e build do catálogo de Living Capability Specs."""


@cap_group.command(name="tree")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
def cap_tree_cmd(spec_hub_dir: Path | None) -> None:
    """Exibe a árvore de capabilities, dependências e REQ-IDs."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    render_capability_tree(target_hub)


@cap_group.command(name="show")
@click.argument("capability_id")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
def cap_show_cmd(capability_id: str, spec_hub_dir: Path | None) -> None:
    """Exibe detalhes de uma capability (code_owners, contratos e REQ-IDs)."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    render_capability_detail(target_hub, capability_id)


@cap_group.command(name="build-catalog")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--with-dashboard",
    is_flag=True,
    default=False,
    help="Também regenera o Dashboard.base do Obsidian",
)
def cap_build_catalog_cmd(spec_hub_dir: Path | None, with_dashboard: bool) -> None:
    """Gera deterministicamente catalog.yaml (e opcionalmente Dashboard.base)."""
    from harness_state.capabilities import build_catalog, generate_obsidian_base

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    catalog = build_catalog(target_hub, write_file=True)
    console.print(
        f"[bold green]✓[/bold green] catalog.yaml gerado com "
        f"{len(catalog['capabilities'])} capabilities."
    )
    if with_dashboard:
        base_path = generate_obsidian_base(target_hub)
        console.print(f"[bold green]✓[/bold green] {base_path.name} gerado.")


def warn_restricted_capability_owners(
    capability_id: str,
    target_hub: Path,
    allow_upstream_fork: bool,
) -> None:
    """Emite aviso explícito em stderr quando `code_owners` incluir repo restrito.

    Args:
        capability_id: Identificador da capability alvo.
        target_hub: Diretório raiz do spec-hub.
        allow_upstream_fork: Flag de opt-in explícito para forks upstream.
    """
    if allow_upstream_fork or not (target_hub / "manifest.yaml").is_file():
        return
    from harness_state.capabilities import load_all_capability_nodes
    from harness_state.change_orchestrator import (
        check_upstream_fork_guard,
        describe_restricted_repos,
    )

    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    target_cap = next(
        (cap for cap in capabilities if cap.capability_id == capability_id),
        None,
    )
    if target_cap is None:
        return
    owner_repos = [owner.repo for owner in target_cap.code_owners if owner.repo]
    if not owner_repos:
        return
    restricted = check_upstream_fork_guard(
        owner_repos,
        target_hub,
        allow_upstream_fork=False,
    )
    if not restricted:
        return
    details = describe_restricted_repos(owner_repos, target_hub)
    click.echo(
        f"Aviso: a capability '{capability_id}' possui code_owners em repositório(s) "
        f"protegido(s) por política upstream-fork ({details}). "
        "Priorize alterações na camada proprietária ou use --allow-upstream-fork apenas se autorizado.",
        err=True,
    )


@cap_group.command(name="change")
@click.argument("capability_id")
@click.argument("intent")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--change-type",
    type=click.Choice(["feature", "bug"], case_sensitive=False),
    default="feature",
    show_default=True,
    help="Tipo do Change Proposal",
)
@click.option(
    "--allow-upstream-fork",
    is_flag=True,
    default=False,
    help="Confirma autorização explícita para mudança envolvendo repositório upstream-fork",
)
def cap_change_cmd(
    capability_id: str,
    intent: str,
    spec_hub_dir: Path | None,
    change_type: str,
    allow_upstream_fork: bool = False,
) -> None:
    """Descobre requisitos existentes e cria um Change Proposal em changes/active/."""
    from harness_state.spec.lifecycle import create_change_proposal

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    warn_restricted_capability_owners(capability_id, target_hub, allow_upstream_fork)
    engine = SpecDiscoveryEngine(
        specs_dir=target_hub / "specs",
        capabilities_dir=target_hub / "capabilities",
    )
    matches = engine.discover_related_specs(
        query_title_or_prompt=intent,
        target_capability=capability_id,
        threshold=0.45,
    )
    req_matches = [m.spec_id for m in matches if m.spec_id.startswith("REQ-")]
    delta_action = "MODIFY_REQ" if req_matches else "ADD_REQ"

    out_path = create_change_proposal(
        title=intent,
        primary_capability=capability_id,
        spec_hub_dir=target_hub,
        change_type=change_type.lower(),
        intent=intent,
        delta_action=delta_action,
        target_req_ids=req_matches,
    )
    console.print(
        f"[bold green]✓[/bold green] Change Proposal criado: [cyan]{out_path.name}[/cyan]"
    )
    console.print(f"  Ação sugerida: [yellow]{delta_action}[/yellow]")
    if req_matches:
        console.print(f"  Requisitos relacionados: {', '.join(req_matches)}")


@cap_group.command(name="check-traceability")
@click.option(
    "--req",
    "req_ids",
    multiple=True,
    help="REQ-ID exigido (pode repetir). Se omitido, lista todos os encontrados.",
)
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório raiz do repositório alvo",
)
def cap_check_traceability_cmd(
    req_ids: tuple[str, ...],
    repo_dir: Path,
) -> None:
    """Valida cobertura `@pytest.mark.spec` para os REQ-IDs informados."""
    from harness_state.sensors.drift_sensor import check_traceability

    report = check_traceability(list(req_ids), repo_dir)
    for req_id, refs in sorted(report.covered_reqs.items()):
        console.print(f"[bold green]✓[/bold green] {req_id} ({len(refs)} tests)")
    for missing in report.missing_reqs:
        console.print(f"[bold red]✗[/bold red] {missing} sem teste @pytest.mark.spec")
    if not report.passed:
        raise click.ClickException(
            f"Traceability Gate reprovado: {', '.join(report.missing_reqs)}"
        )


@cap_group.command(name="verify-contracts")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório raiz do repositório alvo",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
def cap_verify_contracts_cmd(
    repo_dir: Path,
    spec_hub_dir: Path | None,
) -> None:
    """Valida contratos públicos das Living Capabilities contra a AST real."""
    from harness_state.capabilities import load_all_capability_nodes
    from harness_state.contracts import verify_contracts_against_ast
    from harness_state.sensors.drift_sensor import (
        contract_relevant_for_repo,
        has_matching_repo_owner,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    strict_match = has_matching_repo_owner(capabilities, repo_dir)
    contracts = [
        contract
        for cap in capabilities
        for contract in cap.contracts
        if contract_relevant_for_repo(contract, repo_dir, strict_match)
    ]
    result = verify_contracts_against_ast(contracts, repo_dir)
    if not result.valid:
        for error in result.errors:
            console.print(f"[bold red]✗[/bold red] {error}")
        raise click.ClickException(
            f"Contract-to-AST Gate reprovado ({len(result.errors)} divergência(s))."
        )
    console.print(
        f"[bold green]✓[/bold green] {len(result.schemas)} contrato(s) validado(s) via AST."
    )


def run_drift_check_cli(
    repo_dir: Path,
    spec_hub_dir: Path | None,
    change_path: Path | None,
    diff_only: bool,
    staged: bool,
    base_ref: str | None,
) -> None:
    """Executa checagem AST Drift (completa ou escopada ao diff/staged)."""
    from harness_state.capabilities import load_all_capability_nodes
    from harness_state.sensors.drift_sensor import (
        check_spec_code_drift_for_files,
        get_git_changed_python_files,
    )
    from harness_state.spec.lifecycle import load_change_proposal

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    active_change = (
        load_change_proposal(change_path) if change_path is not None else None
    )
    changed_files: list[str] | None = None
    if diff_only or staged:
        changed_files = get_git_changed_python_files(
            repo_dir, base_ref=base_ref, staged_only=staged
        )
    report = check_spec_code_drift_for_files(
        repo_dir,
        capabilities,
        changed_files=changed_files,
        active_change=active_change,
    )
    if not report.has_drift:
        console.print("[bold green]✓[/bold green] Nenhum drift detectado.")
        return
    for item in (*report.contract_drifts, *report.unowned_symbols):
        console.print(f"[bold red]✗[/bold red] {item}")
    total = len(report.contract_drifts) + len(report.unowned_symbols)
    raise click.ClickException(f"AST Drift Sensor detectou {total} violação(ões).")


@cap_group.command(name="check-drift")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório raiz do repositório alvo",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--change",
    "change_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Change Proposal ativo autorizando evolução de contratos",
)
@click.option(
    "--diff-only",
    is_flag=True,
    default=False,
    help="Audita apenas arquivos Python alterados em src/ (modo boy scout)",
)
@click.option(
    "--staged",
    is_flag=True,
    default=False,
    help="Audita apenas arquivos Python staged em src/ (ideal para pre-commit)",
)
@click.option(
    "--base-ref",
    default=None,
    help="Referência Git base opcional para --diff-only",
)
def cap_check_drift_cmd(
    repo_dir: Path,
    spec_hub_dir: Path | None,
    change_path: Path | None,
    diff_only: bool,
    staged: bool,
    base_ref: str | None,
) -> None:
    """Detecta drift de contratos (`CONTRACT_DRIFT`) e código sem dono (`UNOWNED_CODE`)."""
    run_drift_check_cli(
        repo_dir=repo_dir,
        spec_hub_dir=spec_hub_dir,
        change_path=change_path,
        diff_only=diff_only,
        staged=staged,
        base_ref=base_ref,
    )


@main.group(name="sync")
def sync_group() -> None:
    """Sincronização bidirecional Code ↔ Spec (drift e emendas AST)."""


@sync_group.command(name="check-drift")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório raiz do repositório alvo",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--change",
    "change_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Change Proposal ativo autorizando evolução de contratos",
)
@click.option(
    "--diff-only",
    is_flag=True,
    default=False,
    help="Audita apenas arquivos Python alterados em src/ (modo boy scout)",
)
@click.option(
    "--staged",
    is_flag=True,
    default=False,
    help="Audita apenas arquivos Python staged em src/",
)
@click.option(
    "--base-ref",
    default=None,
    help="Referência Git base opcional para --diff-only",
)
def sync_check_drift_cmd(
    repo_dir: Path,
    spec_hub_dir: Path | None,
    change_path: Path | None,
    diff_only: bool,
    staged: bool,
    base_ref: str | None,
) -> None:
    """Detecta drift entre código real e Living Capability Specs."""
    run_drift_check_cli(
        repo_dir=repo_dir,
        spec_hub_dir=spec_hub_dir,
        change_path=change_path,
        diff_only=diff_only,
        staged=staged,
        base_ref=base_ref,
    )


@sync_group.command(name="code-to-spec")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório raiz do repositório spoke",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--capability",
    default=None,
    help="Capability principal opcional para a emenda",
)
@click.option(
    "--change",
    "change_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Change Proposal existente para anexar a emenda AST",
)
@click.option(
    "--diff-only",
    is_flag=True,
    default=False,
    help="Inspeciona apenas arquivos Python alterados em src/",
)
@click.option(
    "--staged",
    is_flag=True,
    default=False,
    help="Inspeciona apenas arquivos Python staged em src/",
)
@click.option(
    "--base-ref",
    default=None,
    help="Referência Git base opcional para --diff-only",
)
@click.option(
    "--summary",
    default="",
    help="Resumo descritivo da emenda",
)
@click.option(
    "--req",
    "req_ids",
    multiple=True,
    help="REQ-ID vinculado à emenda (pode repetir)",
)
@click.option(
    "--create-branch",
    is_flag=True,
    default=False,
    help="Cria/usa branch change/<id> no spec-hub antes de gravar",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite resultado estruturado em JSON",
)
def sync_code_to_spec_cmd(
    repo_dir: Path,
    spec_hub_dir: Path | None,
    capability: str | None,
    change_path: Path | None,
    diff_only: bool,
    staged: bool,
    base_ref: str | None,
    summary: str,
    req_ids: tuple[str, ...],
    create_branch: bool,
    json_output: bool,
) -> None:
    """Extrai assinaturas reais da AST e gera/anexa emenda no spec-hub."""
    from harness_state.sensors.drift_sensor import get_git_changed_python_files
    from harness_state.spec.code_to_spec import sync_code_to_spec

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    changed_files: list[str] | None = None
    if diff_only or staged:
        changed_files = get_git_changed_python_files(
            repo_dir, base_ref=base_ref, staged_only=staged
        )
    result = sync_code_to_spec(
        repo_dir=repo_dir,
        spec_hub_dir=target_hub,
        capability_id=capability,
        summary=summary,
        change_path=change_path,
        changed_files=changed_files,
        req_ids=list(req_ids),
        create_branch=create_branch,
    )
    if json_output:
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return
    console.print(
        f"[bold green]✓[/bold green] Emenda Code → Spec gravada em "
        f"[cyan]{result['change_path']}[/cyan] "
        f"({len(result['amendments'])} item(ns) AST)."
    )
    if result.get("branch"):
        console.print(f"  Branch no spec-hub: [cyan]{result['branch']}[/cyan]")


@main.group(name="mcp")
def mcp_group() -> None:
    """Servidor local MCP (`harness-mcp`) com paridade estrita à CLI."""


@mcp_group.command(name="serve")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do workspace contendo os repositórios irmãos",
)
def mcp_serve_cmd(spec_hub_dir: Path | None, workspace_root: Path) -> None:
    """Inicia o servidor JSON-RPC 2.0 `harness-mcp` sobre stdio."""
    from harness_state.mcp_server import create_mcp_server

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    server = create_mcp_server(target_hub, workspace_root)
    server.serve_stdio()


@mcp_group.command(name="list-tools")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do workspace contendo os repositórios irmãos",
)
def mcp_list_tools_cmd(spec_hub_dir: Path | None, workspace_root: Path) -> None:
    """Lista as tools registradas no servidor local `harness-mcp`."""
    from harness_state.mcp_server import create_mcp_server

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    server = create_mcp_server(target_hub, workspace_root)
    for tool in server.list_tools():
        console.print(f"- [cyan]{tool['name']}[/cyan]: {tool['description']}")


@mcp_group.command(name="config")
@click.option(
    "--format",
    "client_format",
    type=click.Choice(["opencode", "mcp-json"]),
    default="opencode",
    show_default=True,
    help="Formato do arquivo de configuração MCP do cliente",
)
@click.option(
    "--target-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório onde o arquivo de configuração será gravado",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do workspace contendo os repositórios irmãos",
)
@click.option(
    "--project-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do projeto uv que provê o comando `harness`",
)
@click.option(
    "--no-git-exclude",
    is_flag=True,
    default=False,
    help="Não registrar o arquivo gerado em .git/info/exclude",
)
@click.option(
    "--stdout",
    is_flag=True,
    default=False,
    help="Imprime o JSON gerado na saída padrão sem gravar em disco",
)
def mcp_config_cmd(
    client_format: str,
    target_dir: Path,
    spec_hub_dir: Path | None,
    workspace_root: Path,
    project_dir: Path | None,
    no_git_exclude: bool,
    stdout: bool,
) -> None:
    """Gera a configuração JSON canônica do servidor `harness-mcp`."""
    from harness_state.mcp_server import (
        build_mcp_client_config,
        write_mcp_client_config,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    if stdout:
        payload = build_mcp_client_config(
            spec_hub_dir=target_hub,
            workspace_root=workspace_root,
            client_format=client_format,
            project_dir=project_dir,
        )
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    config_path = write_mcp_client_config(
        target_dir=target_dir,
        spec_hub_dir=target_hub,
        workspace_root=workspace_root,
        client_format=client_format,
        project_dir=project_dir,
        exclude_from_git=not no_git_exclude,
    )
    console.print(f"[green]✓[/green] Config MCP gravada em {config_path}")


@main.group(name="learn")
def learn_group() -> None:
    """Loop de melhoria contínua orientado por sensores e RCAs de bugs."""


@learn_group.command(name="synthesize")
@click.option(
    "--days",
    type=int,
    default=7,
    show_default=True,
    help="Janela temporal em dias para leitura de bugs arquivados",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--sensor-events-file",
    type=click.Path(path_type=Path),
    default=None,
    help="Arquivo JSON opcional contendo eventos agregados de sensores",
)
@click.option(
    "--from-es",
    is_flag=True,
    default=False,
    help="Consulta eventos de sensores diretamente no Elasticsearch configurado",
)
@click.option(
    "--apply-hotspots",
    is_flag=True,
    default=False,
    help="Aplica capability_hotspot: true no spec-hub e regenera catalog.yaml/Dashboard.base",
)
@click.option(
    "--out-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Grava relatórios roteados por repositório alvo no diretório informado",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite saída estruturada em JSON",
)
def learn_synthesize_cmd(
    days: int,
    spec_hub_dir: Path | None,
    sensor_events_file: Path | None,
    from_es: bool,
    apply_hotspots: bool,
    out_dir: Path | None,
    json_output: bool,
) -> None:
    """Sintetiza propostas priorizadas (1=sensor -> 4=role_brief) para PRs HITL."""
    from harness_state.learner import (
        apply_hotspot_proposals,
        fetch_es_sensor_events,
        format_learning_proposals_markdown,
        load_archived_bug_events,
        synthesize_learning_proposals,
        write_routed_learning_reports,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    sensor_events: list[dict[str, Any]] = []
    if sensor_events_file is not None and sensor_events_file.is_file():
        loaded = json.loads(sensor_events_file.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            sensor_events = loaded
    elif from_es:
        sensor_events = fetch_es_sensor_events(days=days)
    bug_events = load_archived_bug_events(target_hub, days=days)
    proposals = synthesize_learning_proposals(sensor_events, bug_events)
    if apply_hotspots and proposals:
        apply_hotspot_proposals(target_hub, proposals)
    if out_dir is not None:
        write_routed_learning_reports(proposals, out_dir)
    if json_output:
        click.echo(
            json.dumps(
                [proposal.model_dump(mode="json") for proposal in proposals],
                indent=2,
                ensure_ascii=False,
            )
        )
        return
    console.print(format_learning_proposals_markdown(proposals))


@main.group(name="change")
def change_group() -> None:
    """Orquestração local de Change Proposals (`changes/active/<CHG|BUG>.md`)."""


@change_group.command(name="status")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite status estruturado em JSON",
)
def change_status_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    json_output: bool,
) -> None:
    """Exibe status e ondas de um `ChangeProposal`."""
    from harness_state.change_orchestrator import resolve_change_proposal_path
    from harness_state.spec.lifecycle import load_change_proposal

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    proposal = load_change_proposal(change_path)
    if json_output:
        click.echo(json.dumps(proposal.model_dump(mode="json"), indent=2, ensure_ascii=False))
        return
    console.print(f"[bold cyan]{proposal.change_id}[/bold cyan] ({proposal.status})")
    for wave in proposal.execution_waves:
        console.print(
            f"  wave {wave.wave}: {wave.repo} [{wave.capability}] -> {wave.status}"
        )


@change_group.command(name="approve")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes",
)
@click.option(
    "--spec-hub-repo",
    type=str,
    default="",
    help="Slug owner/repo do Spec Hub para o lockfile",
)
def change_approve_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    workspace_root: Path | None,
    spec_hub_repo: str,
) -> None:
    """Aprova um `ChangeProposal` no Gate 2 e emite `.harness/spec-lock.json`."""
    from harness_state.change_orchestrator import (
        approve_change_proposal,
        resolve_change_proposal_path,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = workspace_root or target_hub.parent
    result = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        spec_hub_repo=spec_hub_repo,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@change_group.command(name="run")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes",
)
@click.option("--wave", type=int, default=None, help="Número explícito da onda")
@click.option(
    "--live",
    is_flag=True,
    default=False,
    help="Executa papéis via pydantic_ai.Agent real",
)
@click.option(
    "--no-fail-first",
    is_flag=True,
    default=False,
    help="Desativa o gate Fail-First Red -> Green",
)
@click.option(
    "--ci",
    is_flag=True,
    default=False,
    help="Execução não-interativa para CI/CD",
)
@click.option(
    "--allow-upstream-fork",
    is_flag=True,
    default=False,
    help="Permite executar ondas em repositórios protegidos por política upstream-fork",
)
def change_run_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    workspace_root: Path | None,
    wave: int | None,
    live: bool,
    no_fail_first: bool,
    ci: bool,
    allow_upstream_fork: bool,
) -> None:
    """Executa uma onda aprovada de `ChangeProposal` via `PydanticCoderRunner`."""
    from harness_state.change_orchestrator import (
        resolve_change_proposal_path,
        run_change_wave,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = workspace_root or target_hub.parent
    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        wave_number=wave,
        live_execution=live or ci,
        enforce_fail_first=not no_fail_first,
        allow_upstream_fork=allow_upstream_fork,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get("blocked"):
        error_msg = (
            result.get("error")
            or result.get("gate_waiting")
            or "Execução bloqueada."
        )
        click.echo(f"Erro: {error_msg}", err=True)
        raise SystemExit(1)


@change_group.command(name="verify")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes",
)
@click.option("--wave", type=int, default=None, help="Número explícito da onda")
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite resultado estruturado em JSON",
)
def change_verify_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    workspace_root: Path | None,
    wave: int | None,
    json_output: bool,
) -> None:
    """Executa Traceability, Contract-to-AST e AST Drift para uma onda local."""
    from harness_state.change_orchestrator import (
        resolve_change_proposal_path,
        verify_change_wave,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = workspace_root or target_hub.parent
    result = verify_change_wave(
        change_path=change_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        wave_number=wave,
    )
    if json_output:
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))
    elif result["passed"]:
        console.print(
            f"[bold green]✓[/bold green] {result['change_id']} wave {result['wave']} verificado."
        )
    else:
        console.print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


@change_group.command(name="continue")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes",
)
@click.option("--live", is_flag=True, default=False, help="Execução real via Pydantic AI")
@click.option(
    "--no-fail-first",
    is_flag=True,
    default=False,
    help="Desativa o gate Fail-First Red -> Green",
)
def change_continue_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    workspace_root: Path | None,
    live: bool,
    no_fail_first: bool,
) -> None:
    """Desbloqueia ondas prontas após `FROZEN` e retoma execução."""
    from harness_state.change_orchestrator import (
        continue_change_proposal,
        resolve_change_proposal_path,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = workspace_root or target_hub.parent
    result = continue_change_proposal(
        change_path=change_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        live_execution=live,
        enforce_fail_first=not no_fail_first,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@change_group.command(name="finish")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option("--wave", type=int, default=None, help="Número explícito da onda")
def change_finish_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    wave: int | None,
) -> None:
    """Congela uma onda concluída (`FROZEN`) ou consolida o `ChangeProposal` no Gate 5."""
    from harness_state.change_orchestrator import (
        finish_change_wave,
        resolve_change_proposal_path,
    )

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    result = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=target_hub,
        wave_number=wave,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@main.group(name="bug")
def bug_group() -> None:
    """Ciclo unificado de bugs SDD (`changes/active/BUG-XXX.md`) standalone no `harness-state`."""


@bug_group.command(name="plan")
@click.argument("symptom")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option("--spoke", default="", help="Nome do spoke afetado")
@click.option("--capability", default="", help="Capability principal explícita")
@click.option(
    "--cloud-log",
    type=click.Path(path_type=Path),
    default=None,
    help="Arquivo opcional com trecho curado de log",
)
def bug_plan_cmd(
    symptom: str,
    spec_hub_dir: Path | None,
    spoke: str,
    capability: str,
    cloud_log: Path | None,
) -> None:
    """Classifica o defeito (Tipo A/B) e cria `changes/active/BUG-XXX-*.md`."""
    from harness_state.bug import BugPlan, plan_unified_bug_proposal

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    log_text = (
        cloud_log.read_text(encoding="utf-8")
        if cloud_log is not None and cloud_log.is_file()
        else ""
    )
    plan = BugPlan(
        title=symptom[:80],
        summary=symptom,
        observed_behavior=symptom,
        expected_behavior="",
        affected_spoke=spoke,
        affected_capability=capability,
        runtime_contract="",
        selected_cloud_log=log_text or None,
        intake_prompt=symptom,
    )
    bug_path, classification, req_ids = plan_unified_bug_proposal(
        plan=plan,
        spec_hub_dir=target_hub,
        stack_or_log=log_text,
    )
    click.echo(
        json.dumps(
            {
                "bug_path": str(bug_path),
                "change_id": plan.linked_spec,
                "capability": plan.affected_capability,
                "classification": classification.value,
                "req_ids": req_ids,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def resolve_bug_logs_config(
    manifest_path: Path | None,
    env: str,
    project_id: str,
    cluster: str,
    namespace: str,
    dry_run: bool,
) -> dict[str, Any]:
    """Resolve configuração GCP/GKE para `harness bug logs`."""
    from harness_state.bug import load_cloud_environment_config

    cloud_config: dict[str, Any] = {}
    if manifest_path is not None:
        try:
            cloud_config = load_cloud_environment_config(manifest_path, environment=env)
        except (KeyError, FileNotFoundError) as exc:
            if not dry_run:
                raise click.ClickException(str(exc)) from exc
    if project_id:
        cloud_config["project_id"] = project_id
    k8s_cfg = dict(cloud_config.get("kubernetes") or {})
    if cluster:
        k8s_cfg["cluster_name"] = cluster
    if namespace:
        k8s_cfg["namespace"] = namespace
    if k8s_cfg:
        cloud_config["kubernetes"] = k8s_cfg
    if not cloud_config.get("project_id") and not dry_run:
        raise click.ClickException(
            "Informe --manifest com cloud_environments.<env> ou --project-id."
        )
    return cloud_config


def locate_active_bug_for_finish(
    bug_change: Path | None,
    spec_hub_dir: Path | None,
    clean_ref: str,
) -> tuple[Path | None, Path | None]:
    """Localiza `BUG-XXX.md` ativo e a raiz do spec-hub correspondente."""
    from harness_state.bug import find_active_bug_proposal

    if bug_change is not None and bug_change.is_file():
        resolved_hub = (
            resolve_spec_hub_directory(spec_hub_dir)
            if spec_hub_dir is not None
            else bug_change.resolve().parents[2]
        )
        return bug_change, resolved_hub
    try:
        target_hub = resolve_spec_hub_directory(spec_hub_dir)
        return find_active_bug_proposal(target_hub, clean_ref), target_hub
    except click.ClickException:
        return None, None


def finish_legacy_bug_issue(
    clean_ref: str,
    numeric_issue_id: int | None,
    spoke: str,
    repo: str,
    repo_dir: Path,
    pr_number: int | None,
    wave_number: int | None,
    prompts: list[str],
    escape_stage: str,
    ishikawa_axis: str,
    root_cause: str,
    effective_prevention: str,
) -> dict[str, Any]:
    """Conclui fechamento legado de Issue sem `BUG-XXX.md` ativo."""
    from harness_state.bug import BugPlan, send_bug_telemetry_to_es

    if prompts:
        from harness_state.prompt_promotion import promote_prompts_to_production

        promo_outcome = promote_prompts_to_production(prompts)
        if promo_outcome.blocked:
            raise click.ClickException(
                "Promoção de prompts no Langfuse bloqueou fechamento: "
                + "; ".join(promo_outcome.errors)
            )
    es_plan = BugPlan(
        title=f"Issue #{clean_ref}",
        summary=effective_prevention,
        observed_behavior="",
        expected_behavior="",
        affected_spoke=spoke or repo_dir.name,
        affected_capability="",
        runtime_contract="",
        issue_id=numeric_issue_id,
        prompts=prompts,
    )
    send_bug_telemetry_to_es(
        plan=es_plan,
        stage="CLOSED",
        pr_number=pr_number,
        escape_stage=escape_stage,
        ishikawa_axis=ishikawa_axis,
        root_cause_category=root_cause,
        proposed_prevention=effective_prevention,
    )
    should_close = numeric_issue_id is not None and wave_number is None
    return {
        "mode": "legacy_issue",
        "issue_id": numeric_issue_id,
        "should_close_origin_issue": should_close,
        "spoke": spoke,
        "repo": repo,
        "pr_number": pr_number,
    }


def close_bug_github_issue(
    numeric_issue_id: int,
    repo: str,
    comment: str,
) -> None:
    """Encerra a Issue no GitHub quando permitido pela proteção multi-onda."""
    close_cmd = ["gh", "issue", "close", str(numeric_issue_id), "-R", repo]
    if comment:
        close_cmd.extend(["--comment", comment])
    subprocess.run(close_cmd, capture_output=True, text=True, check=False)


@bug_group.command(name="logs")
@click.option("--container", required=True, help="Nome do container no cluster GKE.")
@click.option("--severity", default="ERROR", help="Severidade mínima (default: ERROR).")
@click.option("--since", default="1h", help="Janela relativa de tempo (default: 1h).")
@click.option("--start", "start_time", default=None, help="Início absoluto ISO 8601.")
@click.option("--end", "end_time", default=None, help="Término absoluto ISO 8601.")
@click.option("--limit", default=30, type=int, help="Limite de entradas (default: 30).")
@click.option("--filter", "custom_filter", default=None, help="Filtro adicional.")
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Caminho explícito para manifest.yaml.",
)
@click.option("--env", default="production", help="Ambiente em cloud_environments.")
@click.option("--project-id", default="", help="Override opcional de GCP project_id.")
@click.option("--cluster", default="", help="Override opcional de cluster GKE.")
@click.option("--namespace", default="", help="Override opcional de namespace K8s.")
@click.option("--dry-run", is_flag=True, help="Exibe comando gcloud sem executá-lo.")
@click.option(
    "--out",
    "output_file",
    type=click.Path(path_type=Path),
    default=None,
    help="Salva a saída JSON do log em arquivo.",
)
def bug_logs_cmd(
    container: str,
    severity: str,
    since: str,
    start_time: str | None,
    end_time: str | None,
    limit: int,
    custom_filter: str | None,
    manifest_path: Path | None,
    env: str,
    project_id: str,
    cluster: str,
    namespace: str,
    dry_run: bool,
    output_file: Path | None,
) -> None:
    """Consulta logs via GCP Cloud Logging (WIF `roles/logging.viewer`)."""
    from harness_state.bug import (
        build_gcloud_logging_command,
        execute_gcloud_log_query,
    )

    cloud_config = resolve_bug_logs_config(
        manifest_path=manifest_path,
        env=env,
        project_id=project_id,
        cluster=cluster,
        namespace=namespace,
        dry_run=dry_run,
    )

    cmd = build_gcloud_logging_command(
        cloud_config=cloud_config,
        container_name=container,
        severity=severity,
        since=since,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        custom_filter=custom_filter,
    )
    if dry_run:
        click.echo(" ".join(cmd))
        return

    raw_stdout, _entries = execute_gcloud_log_query(cmd)
    if raw_stdout is None:
        raise click.ClickException("Falha ao consultar logs via gcloud logging read.")
    if output_file is not None:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(raw_stdout, encoding="utf-8")
        click.echo(f"Logs salvos em {output_file}")
    else:
        click.echo(raw_stdout)


@bug_group.command(name="ready")
@click.argument("issue_id")
@click.option("--repo", default="", help="Repositório GitHub (owner/repo).")
def bug_ready_cmd(issue_id: str, repo: str) -> None:
    """Aplica o gatilho canônico `bug:ready` na Issue informada."""
    clean_id = issue_id.lstrip("#")
    cmd = ["gh", "issue", "edit", clean_id, "--add-label", "bug:ready"]
    if repo:
        cmd.extend(["-R", repo])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise click.ClickException(
            f"Falha ao aplicar label bug:ready em #{clean_id}: {proc.stderr.strip()}"
        )
    click.echo(f"Issue #{clean_id} marcada como bug:ready.")


@bug_group.command(name="verify-repro")
@click.argument("test_file", type=click.Path(path_type=Path))
@click.option("--req", "req_ids", multiple=True, help="REQ-IDs esperados no teste.")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do repositório spoke.",
)
def bug_verify_repro_cmd(
    test_file: Path,
    req_ids: tuple[str, ...],
    repo_dir: Path,
) -> None:
    """Comprova falha Fail-First (`Red`) antes de editar `src/`."""
    from harness_state.sensors.fail_first import verify_fail_first_red

    if not test_file.exists():
        raise click.ClickException(f"Arquivo de teste não encontrado: {test_file}")
    if req_ids:
        passed, code, output = verify_fail_first_red(repo_dir, list(req_ids))
        click.echo(output)
        if not passed:
            raise click.ClickException(
                f"Fail-First Red não comprovado (exit={code})."
            )
        click.echo("Reprodução Fail-First (Red) comprovada com sucesso.")
        return

    proc = subprocess.run(
        ["pytest", "-q", str(test_file)],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    click.echo((proc.stdout + "\n" + proc.stderr).strip())
    if proc.returncode != 1:
        raise click.ClickException(
            f"Reprodução Red esperada falhou (exit={proc.returncode})."
        )
    click.echo("Reprodução Fail-First (Red) comprovada com sucesso.")


@bug_group.command(name="rca")
@click.argument("bug_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido).",
)
def bug_rca_cmd(bug_ref: str, spec_hub_dir: Path | None) -> None:
    """Gera o brief isolado do `RCA_INVESTIGATOR` com diretrizes e `escape_stage`."""
    from harness_state.bug import find_active_bug_proposal
    from harness_state.runtimes.roles import AgentRole, RoleBriefBuilder
    from harness_state.spec.lifecycle import load_change_proposal

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    bug_path = find_active_bug_proposal(target_hub, bug_ref)
    if bug_path is None:
        raise click.ClickException(
            f"Bug '{bug_ref}' não encontrado em {target_hub}/changes/active."
        )
    change = load_change_proposal(bug_path)
    builder = RoleBriefBuilder()
    brief = builder.build(
        role=AgentRole.RCA_INVESTIGATOR,
        change=change,
        target_files=[],
    )
    click.echo(brief)


@bug_group.command(name="run")
@click.argument("target")
@click.option("--agent", "agent_name", default=None, help="Runtime do agente.")
@click.option("-m", "--model", "model_name", default=None, help="Modelo LLM opcional.")
@click.option("--skip-agent", is_flag=True, default=False, help="Apenas valida gates.")
@click.option("--ci", is_flag=True, default=False, help="Modo CI não-interativo.")
@click.option("--spec", "spec_id", default=None, help="ID da spec/change vinculada.")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub.",
)
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Diretório do repositório spoke.",
)
@click.option(
    "-c",
    "--continue/--no-continue",
    "continue_session",
    default=False,
    help="Retoma sessão anterior.",
)
@click.option(
    "--max-iterations",
    default=5,
    type=int,
    help="Máximo de iterações do loop agente-sensores.",
)
def bug_run_cmd(
    target: str,
    agent_name: str | None,
    model_name: str | None,
    skip_agent: bool,
    ci: bool,
    spec_id: str | None,
    spec_hub_dir: Path | None,
    repo_dir: Path,
    continue_session: bool,
    max_iterations: int,
) -> None:
    """Executa o fluxo de bugfix unificado (`BUG-XXX.md`) standalone no harness-state."""
    from harness_state.bug import find_active_bug_proposal, validate_bug_proposal_gate
    from harness_state.capabilities import load_all_capability_nodes
    from harness_state.change_orchestrator import run_change_wave

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    bug_ref = spec_id or target
    bug_path = find_active_bug_proposal(target_hub, bug_ref)
    if bug_path is None:
        raise click.ClickException(
            f"Bug '{bug_ref}' não encontrado em {target_hub}/changes/active."
        )
    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    allowed, reason = validate_bug_proposal_gate(bug_path, repo_dir, capabilities)
    if not allowed:
        raise click.ClickException(reason)

    if skip_agent:
        click.echo(
            json.dumps(
                {
                    "bug_path": str(bug_path),
                    "gate_ok": True,
                    "agent_skipped": True,
                    "ci": ci,
                    "continue": continue_session,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    workspace_root = repo_dir.resolve().parent
    result = run_change_wave(
        change_path=bug_path,
        spec_hub_dir=target_hub,
        workspace_root=workspace_root,
        live_execution=not skip_agent,
    )
    click.echo(
        json.dumps(
            {
                "agent": agent_name or "pydantic-coder",
                "model": model_name or "",
                "ci": ci,
                "max_iterations": max_iterations,
                **result,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


@bug_group.command(name="finish")
@click.argument("bug_ref")
@click.option("--pr", "pr_number", type=int, default=None, help="Número do PR mesclado.")
@click.option("--spoke", default="", help="Spoke afetado pelo bug.")
@click.option("--repo", default="", help="Repositório GitHub da Issue (owner/repo).")
@click.option(
    "--wave",
    "wave_number",
    type=int,
    default=None,
    help="Número da onda concluída (protege ondas intermediárias).",
)
@click.option("--comment", default="", help="Comentário final opcional na Issue.")
@click.option(
    "--prompt",
    "prompts",
    multiple=True,
    help="Prompt no Langfuse para promover a production.",
)
@click.option(
    "--bug-change",
    type=click.Path(path_type=Path),
    default=None,
    help="Caminho explícito do `changes/active/BUG-*.md`.",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido).",
)
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do repositório spoke onde o fix foi implementado.",
)
@click.option(
    "--escape-stage",
    default="test_gap",
    show_default=True,
    help="Classificação escape_stage.",
)
@click.option(
    "--ishikawa-axis",
    default="Método",
    show_default=True,
    help="Eixo Ishikawa da RCA.",
)
@click.option(
    "--root-cause",
    "--root-cause-category",
    "root_cause",
    default="regression",
    show_default=True,
    help="Categoria da causa raiz.",
)
@click.option(
    "--prevention",
    "--proposed-prevention",
    "prevention",
    default="",
    help="Ação preventiva proposta.",
)
@click.option(
    "--scenario",
    "--regression-scenario",
    "scenario",
    default="",
    help="Cenário de regressão (Tipo A).",
)
def bug_finish_cmd(
    bug_ref: str,
    pr_number: int | None,
    spoke: str,
    repo: str,
    wave_number: int | None,
    comment: str,
    prompts: tuple[str, ...],
    bug_change: Path | None,
    spec_hub_dir: Path | None,
    repo_dir: Path,
    escape_stage: str,
    ishikawa_axis: str,
    root_cause: str,
    prevention: str,
    scenario: str,
) -> None:
    """Finaliza `BUG-XXX.md` (ou Issue legada) com multi-onda, Langfuse e ES."""
    from harness_state.bug import BugGateBlockedError, finish_bug_proposal
    from harness_state.models import EscapeStage

    clean_ref = bug_ref.lstrip("#")
    numeric_issue_id = int(clean_ref) if clean_ref.isdigit() else None
    effective_prevention = prevention or f"Reforçar barreira contra {root_cause}."
    bug_path, target_hub = locate_active_bug_for_finish(
        bug_change, spec_hub_dir, clean_ref
    )

    if bug_path is not None and target_hub is not None:
        try:
            result = finish_bug_proposal(
                bug_path=bug_path,
                spec_hub_dir=target_hub,
                repo_dir=repo_dir,
                escape_stage=EscapeStage(escape_stage),
                ishikawa_axis=ishikawa_axis,
                root_cause_category=root_cause,
                proposed_prevention=effective_prevention,
                regression_scenario=scenario,
                issue_id=numeric_issue_id,
                wave_number=wave_number,
                prompts=list(prompts),
                pr_number=pr_number,
            )
        except BugGateBlockedError as exc:
            raise click.ClickException(str(exc)) from exc
    else:
        result = finish_legacy_bug_issue(
            clean_ref=clean_ref,
            numeric_issue_id=numeric_issue_id,
            spoke=spoke,
            repo=repo,
            repo_dir=repo_dir,
            pr_number=pr_number,
            wave_number=wave_number,
            prompts=list(prompts),
            escape_stage=escape_stage,
            ishikawa_axis=ishikawa_axis,
            root_cause=root_cause,
            effective_prevention=effective_prevention,
        )

    if result.get("should_close_origin_issue") and numeric_issue_id is not None and repo:
        close_bug_github_issue(numeric_issue_id, repo, comment)

    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@main.command(name="map-all")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz do workspace de repositórios",
)
def map_all_cmd(spec_hub_dir: Path | None, workspace_root: Path | None) -> None:
    """Mapeia e sincroniza o grafo de produtos, capacidades e contratos de todo o ecossistema."""
    from harness_state.capabilities import DomainInspector, print_map_all_report

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    inspector = DomainInspector()
    report = inspector.map_all_repositories(target_hub, workspace_root)
    print_map_all_report(report)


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
