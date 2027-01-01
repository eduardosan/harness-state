"""Comandos Click do Spec Hub (cap, sync, mcp, learn, change, hub, install e map-all)."""

import json
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from harness_state import installer
from harness_state.baseline import (
    apply_repo_baseline,
    create_baseline_change_proposal,
    scan_repo_baseline,
    scan_workspace_baselines,
)
from harness_state.capabilities import (
    DomainInspector,
    build_catalog,
    generate_obsidian_base,
    load_all_capability_nodes,
    load_all_requirements,
    print_map_all_report,
)
from harness_state.change_orchestrator import (
    approve_change_proposal,
    check_upstream_fork_guard,
    continue_change_proposal,
    describe_restricted_repos,
    finish_change_wave,
    resolve_change_proposal_path,
    run_change_wave,
    verify_change_wave,
)
from harness_state.contracts import verify_contracts_against_ast
from harness_state.github_tracking import (
    close_artifact_tracking_issue,
    comment_artifact_tracking_issue,
    ensure_change_tracking_issue,
    sync_artifact_tracking_issue,
)
from harness_state.learner import LearnerTelemetryUnavailableError
from harness_state.learning.service import (
    approve_learning_record,
    check_bug_learnings,
    discard_learning_record,
    record_bug_learning,
    synthesize_learnings,
)
from harness_state.mcp_server import (
    build_mcp_client_config,
    create_mcp_server,
    write_mcp_client_config,
)
from harness_state.runtimes.llm_tiers import LLMTiersExhaustedError
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift_for_files,
    check_traceability,
    collect_public_symbols_in_src,
    contract_relevant_for_repo,
    get_git_changed_python_files,
    has_matching_repo_owner,
)
from harness_state.spec.code_to_spec import sync_code_to_spec
from harness_state.spec.discovery import SpecDiscoveryEngine
from harness_state.spec.lifecycle import create_change_proposal, load_change_proposal
from harness_state.workspace_sync import sync_workspace_context

from .hub import init_spec_hub, update_spec_hub
from .spec.legacy_migration import migrate_legacy_spec_hub

console = Console()

__all__ = [
    "baseline_apply_cmd",
    "baseline_group",
    "baseline_plan_cmd",
    "baseline_status_cmd",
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
    "hub_group",
    "hub_init_cmd",
    "hub_migrate_cmd",
    "hub_update_cmd",
    "install_cmd",
    "issue_close_cmd",
    "issue_comment_cmd",
    "issue_group",
    "issue_sync_cmd",
    "learn_approve_cmd",
    "learn_check_cmd",
    "learn_discard_cmd",
    "learn_group",
    "learn_record_cmd",
    "learn_synthesize_cmd",
    "map_all_cmd",
    "mcp_config_cmd",
    "mcp_group",
    "mcp_list_tools_cmd",
    "mcp_serve_cmd",
    "render_capability_detail",
    "render_capability_tree",
    "resolve_spec_hub_directory",
    "run_drift_check_cli",
    "sync_check_drift_cmd",
    "sync_code_to_spec_cmd",
    "sync_group",
    "warn_restricted_capability_owners",
    "workspace_group",
    "workspace_sync_cmd",
]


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

    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    req_specs = [req for req, _ in load_all_requirements(spec_hub_dir)]
    reqs_by_cap: dict[str, list[Any]] = {}
    for req in req_specs:
        reqs_by_cap.setdefault(req.capability, []).append(req)

    if not cap_nodes:
        console.print(
            "[yellow]Nenhuma Living Capability Spec (.md) encontrada.[/yellow]"
        )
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

    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    target = next((c for c in cap_nodes if c.capability_id == capability_id), None)
    if target is None:
        raise click.ClickException(f"Capability '{capability_id}' não encontrada.")

    req_specs = [
        req
        for req, _ in load_all_requirements(spec_hub_dir)
        if req.capability == capability_id
    ]
    console.print(
        f"[bold cyan]{target.capability_id}[/bold cyan] (v{target.version}, fase {target.phase}, status: {target.status})"
    )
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
        console.print(f"    - {req.req_id} ({req.status}, {len(req.test_refs)} tests)")


@click.group(name="cap")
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
def cap_change_cmd(
    capability_id: str,
    intent: str,
    spec_hub_dir: Path | None,
    change_type: str,
    allow_upstream_fork: bool = False,
    create_issue: bool = True,
    repo: str = "",
) -> None:
    """Descobre requisitos existentes e cria um Change Proposal em changes/active/."""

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
    if create_issue:
        try:
            issue_num, issue_url = ensure_change_tracking_issue(
                out_path,
                repo=repo or None,
                spec_hub_dir=target_hub,
            )
            if issue_num is not None and issue_url:
                console.print(
                    f"  Issue GitHub vinculada: [cyan]#{issue_num}[/cyan] {issue_url}"
                )
        except OSError as exc:
            console.print(
                f"[yellow]⚠[/yellow] Não foi possível criar Issue GitHub: {exc}"
            )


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

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    strict_match = has_matching_repo_owner(capabilities, repo_dir)
    contracts = [
        contract
        for cap in capabilities
        for contract in cap.contracts
        if contract_relevant_for_repo(contract, repo_dir, strict_match)
    ]
    if not contracts and any(cap.contracts for cap in capabilities):
        raise click.ClickException(
            f"Nenhum contrato do spec-hub correspondeu a {repo_dir.resolve()}. "
            "Passe --repo-dir apontando para um repositório spoke válido."
        )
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
    else:
        has_declared_metadata = any(
            cap.contracts or cap.code_owners for cap in capabilities
        )
        strict_match = has_matching_repo_owner(capabilities, repo_dir)
        has_relevant_contract = any(
            contract_relevant_for_repo(contract, repo_dir, strict_match)
            for cap in capabilities
            for contract in cap.contracts
        )
        if (
            has_declared_metadata
            and not strict_match
            and not has_relevant_contract
            and not collect_public_symbols_in_src(repo_dir)
        ):
            raise click.ClickException(
                f"Nenhum contrato ou módulo Python auditável encontrado em "
                f"{repo_dir.resolve()}. Passe --repo-dir apontando para um "
                "repositório spoke válido."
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


@click.group(name="sync")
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


@click.group(name="mcp")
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


@click.group(name="learn")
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
    "--write-learnings",
    is_flag=True,
    default=False,
    help="Persiste novos/reforçados registros LRN-*.md em <spec-hub>/learnings/",
)
@click.option(
    "--out-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="DEPRECATED (CHG-017): mantido apenas por compatibilidade CLI; ignorado no Learner v2 (use --write-learnings).",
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
    write_learnings: bool,
    json_output: bool,
    out_dir: Path | None = None,
) -> None:
    """Sintetiza aprendizados duráveis (`LRN-*`) via agente `LEARNER`."""
    if out_dir is not None:
        click.echo(
            "⚠️ Aviso: --out-dir está depreciado no Learner v2 e será ignorado; use --write-learnings.",
            err=True,
        )
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    try:
        payload = synthesize_learnings(
            target_hub,
            days=days,
            sensor_events_file=sensor_events_file,
            from_es=from_es,
            apply_hotspots=apply_hotspots,
            write_learnings=write_learnings,
        )
    except (
        LearnerTelemetryUnavailableError,
        LLMTiersExhaustedError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc

    if json_output:
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    console.print(
        f"[bold cyan]LEARNER[/bold cyan] ({payload['tier']}): "
        f"new={payload['new']}, reinforced={payload['reinforced']}"
    )


@learn_group.command(name="check")
@click.option(
    "--bug",
    "bug_ref",
    required=True,
    help="Caminho ou referência do BUG-*.md a verificar contra aprendizados existentes",
)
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
    help="Emite saída estruturada em JSON",
)
def learn_check_cmd(
    bug_ref: str,
    spec_hub_dir: Path | None,
    json_output: bool,
) -> None:
    """Verifica recorrência de um bug frente aos aprendizados registrados."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    try:
        payload = check_bug_learnings(bug_ref, target_hub)
    except (LLMTiersExhaustedError, FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if json_output:
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    matches = payload["matches"]
    if not isinstance(matches, list) or not matches:
        console.print("[green]✓[/green] Nenhum aprendizado relacionado encontrado.")
        return
    for item in matches:
        if isinstance(item, dict):
            console.print(
                f"[yellow]⚠[/yellow] {item['learning_id']}: {item['title']} ({item['signature']})"
            )


@learn_group.command(name="record")
@click.option(
    "--bug",
    "bug_ref",
    required=True,
    help="Caminho ou referência do BUG-*.md arquivado",
)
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
    help="Emite saída estruturada em JSON",
)
def learn_record_cmd(
    bug_ref: str,
    spec_hub_dir: Path | None,
    json_output: bool,
) -> None:
    """Registra ou reforça aprendizado a partir de um bug arquivado."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    try:
        payload = record_bug_learning(bug_ref, target_hub)
    except (LLMTiersExhaustedError, FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if json_output:
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    if not payload["learning_id"]:
        console.print("[yellow]ℹ[/yellow] Nenhuma lição persistida pelo LEARNER.")
        return
    verb = "criado" if payload["created"] else "reforçado"
    console.print(
        f"[bold green]✓[/bold green] Aprendizado {payload['learning_id']} {verb} "
        f"({payload['tier']})."
    )


@learn_group.command(name="approve")
@click.argument("learning_id")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
def learn_approve_cmd(
    learning_id: str,
    spec_hub_dir: Path | None,
) -> None:
    """Aprova `LRN-XXX`, cria `CHG-XXX` com `source_learning` e vincula ambos."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    try:
        payload = approve_learning_record(learning_id, target_hub)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(payload, indent=2, ensure_ascii=False))


@learn_group.command(name="discard")
@click.argument("learning_id")
@click.option(
    "--reason",
    required=True,
    help="Motivo explícito do descarte do aprendizado",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
def learn_discard_cmd(
    learning_id: str,
    reason: str,
    spec_hub_dir: Path | None,
) -> None:
    """Descarta `LRN-XXX` gravando `status: discarded` e `discard_reason`."""
    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    try:
        payload = discard_learning_record(learning_id, reason, target_hub)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(payload, indent=2, ensure_ascii=False))


@click.group(name="change")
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

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    proposal = load_change_proposal(change_path)
    if json_output:
        click.echo(
            json.dumps(proposal.model_dump(mode="json"), indent=2, ensure_ascii=False)
        )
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

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = workspace_root or target_hub.parent
    result = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        spec_hub_repo=spec_hub_repo,
    )
    try:
        issue_num, issue_url = sync_artifact_tracking_issue(
            change_path,
            repo=spec_hub_repo or None,
            spec_hub_dir=target_hub,
            comment="✅ Gate 2 aprovado (`APPROVED`).",
        )
        if issue_num is not None:
            result["tracking_issue"] = issue_num
            result["tracking_issue_url"] = issue_url
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao sincronizar Issue GitHub para "
            f"{change_path.name}: {exc}",
            err=True,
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
    allow_upstream_fork: bool = False,
) -> None:
    """Executa uma onda aprovada de `ChangeProposal` via `PydanticCoderRunner`."""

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
    try:
        wave_num = result.get("wave")
        status_label = (
            "bloqueada" if result.get("blocked") else f"exit={result.get('exit_code')}"
        )
        comment_artifact_tracking_issue(
            change_path,
            f"🔄 Execução da onda `{wave_num}` ({status_label}).",
            spec_hub_dir=target_hub,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao comentar Issue GitHub para {change_path.name}: {exc}",
            err=True,
        )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get("blocked"):
        raise SystemExit(2)
    wave_exit = result.get("exit_code")
    if (
        isinstance(wave_exit, int)
        and not isinstance(wave_exit, bool)
        and wave_exit != 0
    ):
        raise SystemExit(wave_exit)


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
@click.option(
    "--live", is_flag=True, default=False, help="Execução real via Pydantic AI"
)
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
    if result.get("blocked"):
        raise SystemExit(2)
    wave_exit = result.get("exit_code")
    if (
        isinstance(wave_exit, int)
        and not isinstance(wave_exit, bool)
        and wave_exit != 0
    ):
        raise SystemExit(wave_exit)


@change_group.command(name="finish")
@click.argument("change_ref")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option("--wave", type=int, default=None, help="Número explícito da onda")
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes (padrão: pai do spec-hub)",
)
@click.option(
    "--skip-contract-check",
    is_flag=True,
    default=False,
    help="Ignora validação AST de contratos antes da consolidação final",
)
def change_finish_cmd(
    change_ref: str,
    spec_hub_dir: Path | None,
    wave: int | None,
    workspace_root: Path | None,
    skip_contract_check: bool,
) -> None:
    """Congela uma onda concluída (`FROZEN`) ou consolida o `ChangeProposal` no Gate 5."""

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    change_path = resolve_change_proposal_path(change_ref, target_hub)
    resolved_ws = None if skip_contract_check else (workspace_root or target_hub.resolve().parent)
    result = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=target_hub,
        wave_number=wave,
        workspace_root=resolved_ws,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))


@click.group(name="issue")
def issue_group() -> None:
    """Sincroniza, comenta e fecha Issues GitHub de Specs, Changes e Bugs."""


@issue_group.command(name="sync")
@click.argument("artifact_path", type=click.Path(path_type=Path))
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--repo",
    default="",
    help="Repositório GitHub explícito (owner/repo)",
)
@click.option(
    "--comment",
    default="",
    help="Comentário opcional a registrar após sincronizar a Issue",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite resultado estruturado em JSON",
)
def issue_sync_cmd(
    artifact_path: Path,
    spec_hub_dir: Path | None,
    repo: str,
    comment: str,
    json_output: bool,
) -> None:
    """Cria/reutiliza e sincroniza corpo completo da Issue GitHub do artefato."""
    issue_num: int | None = None
    issue_url: str | None = None
    try:
        issue_num, issue_url = sync_artifact_tracking_issue(
            artifact_path,
            repo=repo or None,
            spec_hub_dir=spec_hub_dir,
            comment=comment,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: erro ao sincronizar Issue GitHub para "
            f"{artifact_path.name}: {exc}",
            err=True,
        )
        issue_num, issue_url = None, None
    if json_output:
        click.echo(
            json.dumps(
                {
                    "tracking_issue": issue_num,
                    "tracking_issue_url": issue_url,
                    "synced": issue_num is not None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return
    if issue_num is not None and issue_url:
        console.print(
            f"[bold green]✓[/bold green] Issue GitHub sincronizada: "
            f"[cyan]#{issue_num}[/cyan] {issue_url}"
        )
    else:
        console.print("[yellow]⚠[/yellow] Nenhuma Issue GitHub vinculada/sincronizada.")


@issue_group.command(name="comment")
@click.argument("artifact_path", type=click.Path(path_type=Path))
@click.argument("comment")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option("--repo", default="", help="Repositório GitHub explícito (owner/repo)")
def issue_comment_cmd(
    artifact_path: Path,
    comment: str,
    spec_hub_dir: Path | None,
    repo: str,
) -> None:
    """Publica comentário na Issue GitHub vinculada ao artefato."""
    ok = False
    try:
        ok = comment_artifact_tracking_issue(
            artifact_path,
            comment,
            repo=repo or None,
            spec_hub_dir=spec_hub_dir,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: erro ao comentar Issue GitHub para {artifact_path.name}: {exc}",
            err=True,
        )
        ok = False
    if ok:
        console.print("[bold green]✓[/bold green] Comentário publicado na Issue.")
    else:
        console.print("[yellow]⚠[/yellow] Não foi possível comentar na Issue.")


@issue_group.command(name="close")
@click.argument("artifact_path", type=click.Path(path_type=Path))
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório do spec-hub (auto-descoberto se omitido)",
)
@click.option("--repo", default="", help="Repositório GitHub explícito (owner/repo)")
@click.option("--comment", default="", help="Comentário final opcional na Issue")
def issue_close_cmd(
    artifact_path: Path,
    spec_hub_dir: Path | None,
    repo: str,
    comment: str,
) -> None:
    """Fecha a Issue GitHub vinculada ao artefato."""
    closed: int | None = None
    try:
        closed = close_artifact_tracking_issue(
            artifact_path,
            comment,
            repo=repo or None,
            spec_hub_dir=spec_hub_dir,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: erro ao fechar Issue GitHub para {artifact_path.name}: {exc}",
            err=True,
        )
        closed = None
    if closed is not None:
        console.print(f"[bold green]✓[/bold green] Issue #{closed} encerrada.")
    else:
        console.print("[yellow]⚠[/yellow] Nenhuma Issue GitHub encerrada.")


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


@click.command(name="install")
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
@click.option(
    "--workspace-only",
    is_flag=True,
    default=False,
    help="Sincroniza apenas instruções, skills multi-linguagem, agentes e configs MCP na raiz do workspace",
)
@click.option(
    "--all-languages",
    is_flag=True,
    default=False,
    help="Instala todas as skills de linguagem do catálogo no modo --workspace-only",
)
def install_cmd(
    project_path: Path,
    with_superpowers: bool,
    ci: bool,
    spec_hub_dir: Path | None = None,
    workspace_only: bool = False,
    all_languages: bool = False,
) -> None:
    """Instala templates de harness, skills de hub/spoke e Superpowers."""
    if workspace_only:
        ws_res = sync_workspace_context(
            workspace_root=project_path,
            spec_hub_dir=spec_hub_dir,
            sync_git=False,
            with_superpowers=False if ci else with_superpowers,
            all_languages=all_languages,
            include_mcp_config=not ci,
        )
        console.print(
            f"[bold green]✓ Contexto de workspace sincronizado em {ws_res.workspace_root} "
            f"(linguagens: {', '.join(ws_res.languages)})[/bold green]"
        )
        return

    res = installer.install_module_harness(
        project_path,
        with_superpowers=False if ci else with_superpowers,
        spec_hub_dir=spec_hub_dir,
    )
    console.print(
        f"[bold green]✓ Harness instalado com sucesso em {res.project_root} (linguagem: {res.language})[/bold green]"
    )


@click.group(name="workspace")
def workspace_group() -> None:
    """Gerencia sincronização de instruções, skills multi-linguagem e pré-voo do workspace."""


@workspace_group.command(name="sync")
@click.option(
    "--path",
    "workspace_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do workspace onde instruções e skills serão sincronizadas",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do spec-hub (auto-descoberto se omitido)",
)
@click.option(
    "--sync-git/--no-sync-git",
    "sync_git",
    default=True,
    show_default=True,
    help="Executa pull --ff-only seguro em repos em main limpa (fetch nos demais)",
)
@click.option(
    "--with-superpowers/--no-superpowers",
    "with_superpowers",
    default=True,
    show_default=True,
    help="Garante skills upstream do Superpowers quando ausentes ou com --force",
)
@click.option(
    "--all-languages",
    is_flag=True,
    default=False,
    help="Instala todas as skills de linguagem do catálogo",
)
@click.option(
    "--mcp-config/--no-mcp-config",
    "include_mcp_config",
    default=True,
    show_default=True,
    help="Provisiona opencode.json e .mcp.json apontando para harness-mcp",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Ignora o cache de fingerprint e regrava todos os artefatos",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite o relatório estruturado em JSON",
)
def workspace_sync_cmd(
    workspace_path: Path,
    spec_hub_dir: Path | None,
    sync_git: bool,
    with_superpowers: bool,
    all_languages: bool,
    include_mcp_config: bool,
    force: bool,
    json_output: bool,
) -> None:
    """Sincroniza instruções, skills multi-linguagem, agentes e configs MCP no workspace."""

    result = sync_workspace_context(
        workspace_root=workspace_path,
        spec_hub_dir=spec_hub_dir,
        sync_git=sync_git,
        with_superpowers=with_superpowers,
        all_languages=all_languages,
        include_mcp_config=include_mcp_config,
        force=force,
    )
    if json_output:
        payload = {
            "workspace_root": str(result.workspace_root),
            "spec_hub_dir": str(result.spec_hub_dir) if result.spec_hub_dir else "",
            "languages": result.languages,
            "fingerprint": result.fingerprint,
            "instructions_updated": result.instructions_updated,
            "installed_skills_count": len(result.installed_skills),
            "updated_guidelines": result.updated_guidelines,
            "mcp_configs": result.mcp_configs,
            "pending_baseline_repos": result.pending_baseline_repos,
            "git_results": [
                {
                    "repo_name": item.repo_name,
                    "repo_path": str(item.repo_path),
                    "action": item.action,
                    "updated": item.updated,
                    "message": item.message,
                }
                for item in result.git_results
            ],
        }
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    status = "atualizado" if result.instructions_updated else "já atualizado"
    console.print(
        f"[bold green]✓ Workspace {status} em {result.workspace_root}[/bold green] "
        f"(linguagens: {', '.join(result.languages)}; fingerprint: {result.fingerprint[:12]})"
    )
    for git_item in result.git_results:
        console.print(
            f"  - git {git_item.repo_name}: {git_item.action} ({git_item.message})"
        )
    if result.pending_baseline_repos:
        joined = ", ".join(result.pending_baseline_repos)
        console.print(
            f"[yellow]⚠ Baseline pendente (não-bloqueante):[/yellow] {joined}. "
            "Execute `harness baseline plan` para abrir CHG-XXX."
        )


@click.group(name="baseline")
def baseline_group() -> None:
    """Gerencia o baseline inicial 1x de modularização e harness da linguagem."""


@baseline_group.command(name="status")
@click.option(
    "--path",
    "repo_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Audita apenas um repositório específico",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do spec-hub",
)
@click.option(
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do workspace de repositórios",
)
@click.option(
    "--include-restricted",
    is_flag=True,
    default=False,
    help="Inclui repositórios upstream-fork/restritos na auditoria",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite o diagnóstico estruturado em JSON",
)
def baseline_status_cmd(
    repo_path: Path | None,
    spec_hub_dir: Path | None,
    workspace_root: Path,
    include_restricted: bool,
    json_output: bool,
) -> None:
    """Executa diagnóstico 0-token de modularização e harness da linguagem."""

    reports = (
        [scan_repo_baseline(repo_path, include_restricted=include_restricted)]
        if repo_path is not None
        else scan_workspace_baselines(
            workspace_root,
            spec_hub_dir=spec_hub_dir,
            include_restricted=include_restricted,
        )
    )
    if json_output:
        click.echo(
            json.dumps(
                {"repositories": [rep.to_dict() for rep in reports]},
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    for rep in reports:
        console.print(
            f"  [{rep.status}] [bold]{rep.repo_name}[/bold] ({rep.language}): "
            f"files={rep.total_source_files}, ast={rep.ast_violation_count}, "
            f"cc={rep.complexity_violation_count}, "
            f"mod_review={len(rep.modularity_review_files)}, "
            f"cycles={len(rep.modularity_cycles)}"
        )


@baseline_group.command(name="plan")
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
    help="Raiz do workspace de repositórios",
)
@click.option(
    "--repo",
    "repo_filter",
    default=None,
    help="Filtra o planejamento para um único repositório",
)
@click.option(
    "--batch-size",
    type=int,
    default=3,
    show_default=True,
    help="Quantidade máxima de arquivos por onda",
)
@click.option(
    "--include-restricted",
    is_flag=True,
    default=False,
    help="Inclui repositórios upstream-fork/restritos",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Simula o plano sem gravar o arquivo em changes/active/",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite o plano estruturado em JSON",
)
def baseline_plan_cmd(
    spec_hub_dir: Path | None,
    workspace_root: Path,
    repo_filter: str | None,
    batch_size: int,
    include_restricted: bool,
    dry_run: bool,
    json_output: bool,
) -> None:
    """Gera um Change Proposal (`CHG-XXX`) em ondas para repos sem baseline."""

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    plan = create_baseline_change_proposal(
        spec_hub_dir=target_hub,
        workspace_root=workspace_root,
        repo_filter=repo_filter,
        batch_size=batch_size,
        include_restricted=include_restricted,
        write_file=not dry_run,
    )
    if json_output:
        click.echo(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False))
        return
    if not plan.batches:
        console.print(
            "[bold green]✓ Nenhum repositório pendente de baseline.[/bold green]"
        )
        return
    target = str(plan.change_path) if plan.change_path else "(dry-run)"
    console.print(
        f"[bold green]✓ Plano {plan.change_id}[/bold green] com {len(plan.batches)} onda(s): {target}"
    )


@baseline_group.command(name="apply")
@click.option(
    "--path",
    "repo_path",
    type=click.Path(path_type=Path),
    default=Path("."),
    show_default=True,
    help="Raiz do repositório alvo",
)
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do spec-hub",
)
@click.option(
    "--mark-only",
    is_flag=True,
    default=False,
    help="Apenas valida sensores e grava .harness/baseline.json sem instalar arquivos",
)
@click.option(
    "--accept-residual",
    is_flag=True,
    default=False,
    help="Permite certificar quando restarem apenas modularity_review_files",
)
@click.option(
    "--live",
    "live_execution",
    is_flag=True,
    default=False,
    help="Ativa execução de ondas via runner configurado",
)
@click.option(
    "--max-waves",
    type=int,
    default=1,
    show_default=True,
    help="Máximo de ondas executadas no modo --live",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="Emite o resultado estruturado em JSON",
)
def baseline_apply_cmd(
    repo_path: Path,
    spec_hub_dir: Path | None,
    mark_only: bool,
    accept_residual: bool,
    live_execution: bool,
    max_waves: int,
    json_output: bool,
) -> None:
    """Instala harness da linguagem, valida sensores e certifica `.harness/baseline.json`."""

    result = apply_repo_baseline(
        repo_dir=repo_path,
        spec_hub_dir=spec_hub_dir,
        mark_only=mark_only,
        accept_residual=accept_residual,
        live_execution=live_execution,
        max_waves=max_waves,
    )
    if json_output:
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if result["certified"]:
        console.print(
            f"[bold green]✓ Baseline certificado em {result['marker_path']}[/bold green]"
        )
        return
    console.print(
        f"[yellow]⚠ Baseline não certificado[/yellow] — bloqueadores: "
        f"{', '.join(result['blockers'])}"
    )


@click.command(name="map-all")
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

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    inspector = DomainInspector()
    report = inspector.map_all_repositories(target_hub, workspace_root)
    print_map_all_report(report)
