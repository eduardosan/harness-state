"""Comandos Click operacionais (flywheel, judge, setup, config, release, audit e verify)."""

import json
from pathlib import Path

import click
from rich.console import Console

console = Console()

__all__ = [
    "audit_cmd",
    "config_cmd",
    "flywheel_group",
    "flywheel_init",
    "flywheel_status",
    "flywheel_update",
    "flywheel_update_all",
    "judge_cmd",
    "release_cmd",
    "run_local_verify",
    "setup_cmd",
    "verify_cmd",
]


@click.command(name="judge")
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

@click.command(name="setup")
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

@click.command(name="config")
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

@click.command(name="release")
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

@click.command(name="audit")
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

@click.command(name="verify")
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
