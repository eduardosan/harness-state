"""Comandos Click do fluxo unificado de bugs (harness bug ...)."""

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import click
from rich.console import Console

from harness_state.bug import (
    BugGateBlockedError,
    BugPlan,
    build_gcloud_logging_command,
    execute_gcloud_log_query,
    find_active_bug_proposal,
    finish_bug_proposal,
    load_cloud_environment_config,
    plan_unified_bug_proposal,
    send_bug_telemetry_to_es,
    validate_bug_proposal_gate,
)
from harness_state.capabilities import load_all_capability_nodes
from harness_state.change_orchestrator import (
    resolve_spoke_dir_for_wave,
    run_change_wave,
    select_wave,
)
from harness_state.cli_spec_hub import resolve_spec_hub_directory
from harness_state.github_tracking import (
    close_tracking_issue,
    comment_artifact_tracking_issue,
    ensure_change_tracking_issue,
    extract_tracking_issue,
    resolve_hub_github_repo,
    sync_artifact_tracking_issue,
)
from harness_state.learning.service import check_bug_learnings, record_bug_learning
from harness_state.models import EscapeStage
from harness_state.prompt_promotion import promote_prompts_to_production
from harness_state.runtimes.llm_tiers import LLMTiersExhaustedError
from harness_state.runtimes.roles import AgentRole, RoleBriefBuilder
from harness_state.sensors.fail_first import (
    build_pytest_subprocess_env,
    resolve_pytest_command,
    verify_fail_first_red,
)
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    load_change_proposal,
    render_markdown_with_frontmatter,
)

console = Console()

__all__ = [
    "bug_finish_cmd",
    "bug_group",
    "bug_logs_cmd",
    "bug_plan_cmd",
    "bug_rca_cmd",
    "bug_ready_cmd",
    "bug_run_cmd",
    "bug_verify_repro_cmd",
    "check_related_learnings_for_bug",
    "close_bug_github_issue",
    "finish_legacy_bug_issue",
    "locate_active_bug_for_finish",
    "record_learning_for_finished_bug",
    "resolve_bug_logs_config",
]


def check_related_learnings_for_bug(
    bug_path: Path,
    spec_hub_dir: Path,
) -> dict[str, Any]:
    """Consulta aprendizados relacionados a um bug recém-planejado."""
    return check_bug_learnings(str(bug_path), spec_hub_dir)


def record_learning_for_finished_bug(
    archived_bug_path: Path,
    spec_hub_dir: Path,
) -> dict[str, Any]:
    """Registra aprendizado durável a partir de um bug recém-arquivado."""
    return record_bug_learning(str(archived_bug_path), spec_hub_dir)


def append_related_learnings_section(
    bug_path: Path,
    matches: list[dict[str, Any]],
) -> None:
    """Anexa a seção `## Aprendizados relacionados` ao arquivo `BUG-*.md`."""
    lines = ["## Aprendizados relacionados", ""]
    for item in matches:
        lrn_id = str(item.get("learning_id") or "")
        title = str(item.get("title") or "")
        sig = str(item.get("signature") or "")
        lines.append(f"- `{lrn_id}` — {title} (`{sig}`)")
    section = "\n".join(lines) + "\n"
    current_text = bug_path.read_text(encoding="utf-8")
    if "## Aprendizados relacionados" in current_text:
        return
    bug_path.write_text(f"{current_text.rstrip()}\n\n{section}", encoding="utf-8")


def mark_bug_frontmatter_field(bug_path: Path, key: str, value: str) -> None:
    """Atualiza um campo textual no frontmatter YAML de um arquivo `BUG-*.md`."""
    frontmatter, body = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    frontmatter[key] = value
    bug_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body),
        encoding="utf-8",
    )


def mark_bug_learner_unavailable(bug_path: Path) -> None:
    """Registra `learner_check: unavailable` no frontmatter do bug."""
    mark_bug_frontmatter_field(bug_path, "learner_check", "unavailable")


def mark_bug_learner_record_unavailable(archived_bug_path: Path) -> None:
    """Registra `learner_record: unavailable` no frontmatter do bug arquivado."""
    mark_bug_frontmatter_field(archived_bug_path, "learner_record", "unavailable")


def run_bug_finish_learner_record(
    archived_bug_path: Path,
    target_hub: Path,
    clean_ref: str,
) -> str:
    """Registra aprendizado pós-consolidação sem abortar o fechamento em falha LLM."""
    # Business Rule: indisponibilidade dos tiers LLM após consolidação do bug não deve abortar o fechamento da Issue nem deixar estado parcial; o comando dedicado 'harness learn record' (usado no CI) mantém fail-fast.
    try:
        record_learning_for_finished_bug(archived_bug_path, target_hub)
    except LLMTiersExhaustedError as exc:
        mark_bug_learner_record_unavailable(archived_bug_path)
        click.echo(
            f"⚠️ Aviso: learner indisponível ao registrar {clean_ref} ({exc}); learner_record marcado como unavailable.",
            err=True,
        )
        return "unavailable"
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(
            f"Falha ao registrar aprendizado para {clean_ref}: {exc}"
        ) from exc
    return "recorded"


def run_bug_plan_learner_check(
    bug_path: Path,
    target_hub: Path,
) -> tuple[list[dict[str, Any]], str]:
    """Executa checagem não-bloqueante de recorrência durante `bug plan`."""
    # Business Rule: learner unavailability must not block bug detection.
    try:
        check_result = check_related_learnings_for_bug(bug_path, target_hub)
    except LLMTiersExhaustedError as exc:
        mark_bug_learner_unavailable(bug_path)
        click.echo(
            f"⚠️ Aviso: learner indisponível ({exc}); learner_check marcado como unavailable.",
            err=True,
        )
        return [], "unavailable"

    raw_matches = check_result.get("matches")
    matches = (
        [m for m in raw_matches if isinstance(m, dict)]
        if isinstance(raw_matches, list)
        else []
    )
    if matches:
        append_related_learnings_section(bug_path, matches)
        ids_summary = ", ".join(str(m.get("learning_id") or "") for m in matches)
        click.echo(
            f"⚠️ Recorrência detectada! Aprendizados relacionados: {ids_summary}",
            err=True,
        )
    return matches, "checked"


@click.group(name="bug")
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
@click.option(
    "--auto-approve",
    is_flag=True,
    default=False,
    help="Marca o bug como aprovado (Tipo A / IN_PROGRESS) mantendo bloqueio anti-drift.",
)
def bug_plan_cmd(
    symptom: str,
    spec_hub_dir: Path | None,
    spoke: str,
    capability: str,
    cloud_log: Path | None,
    create_issue: bool = True,
    repo: str = "",
    auto_approve: bool = False,
) -> None:
    """Classifica o defeito (Tipo A/B) e cria `changes/active/BUG-XXX-*.md`."""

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
    if auto_approve:
        bug_path, classification, req_ids = plan_unified_bug_proposal(
            plan=plan,
            spec_hub_dir=target_hub,
            stack_or_log=log_text,
            auto_approve=True,
        )
    else:
        bug_path, classification, req_ids = plan_unified_bug_proposal(
            plan=plan,
            spec_hub_dir=target_hub,
            stack_or_log=log_text,
        )
    related_learnings, learner_check_status = run_bug_plan_learner_check(
        bug_path, target_hub
    )
    tracking_issue_num: int | None = None
    tracking_issue_url: str | None = None
    if create_issue:
        try:
            tracking_issue_num, tracking_issue_url = ensure_change_tracking_issue(
                bug_path,
                repo=repo or None,
                spec_hub_dir=target_hub,
            )
        except OSError as exc:
            click.echo(
                f"⚠️ Aviso: falha ao criar Issue GitHub para {bug_path.name}: {exc}",
                err=True,
            )
            tracking_issue_num, tracking_issue_url = None, None
    click.echo(
        json.dumps(
            {
                "bug_path": str(bug_path),
                "change_id": plan.linked_spec,
                "capability": plan.affected_capability,
                "classification": classification.value,
                "req_ids": req_ids,
                "spoke": plan.affected_spoke,
                "auto_approve": auto_approve,
                "tracking_issue": tracking_issue_num,
                "tracking_issue_url": tracking_issue_url,
                "learner_check": learner_check_status,
                "related_learnings": related_learnings,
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

    if prompts:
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


def maybe_close_bug_issue_on_finish(
    result: dict[str, Any],
    numeric_issue_id: int | None,
    tracked_issue_num: int | None,
    target_hub: Path | None,
    repo: str,
    comment: str,
    clean_ref: str,
) -> None:
    """Encerra Issue de origem ou Issue de rastreamento quando permitido no Gate 5."""
    if not result.get("should_close_origin_issue"):
        return
    issue_to_close = numeric_issue_id or tracked_issue_num
    target_repo = resolve_hub_github_repo(target_hub, repo or None)
    if issue_to_close is None or not target_repo:
        return
    if tracked_issue_num is not None and numeric_issue_id is None:
        close_tracking_issue(
            issue_to_close,
            target_repo,
            comment or f"Resolvido e arquivado no Gate 5 ({clean_ref}).",
        )
        return
    close_bug_github_issue(issue_to_close, target_repo, comment)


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

    if not test_file.exists():
        raise click.ClickException(f"Arquivo de teste não encontrado: {test_file}")
    if req_ids:
        passed, code, output = verify_fail_first_red(repo_dir, list(req_ids))
        click.echo(output)
        if not passed:
            raise click.ClickException(f"Fail-First Red não comprovado (exit={code}).")
        click.echo("Reprodução Fail-First (Red) comprovada com sucesso.")
        return

    pytest_cmd = resolve_pytest_command(repo_dir, ["-q", str(test_file)])
    proc = subprocess.run(
        pytest_cmd,
        cwd=repo_dir,
        env=build_pytest_subprocess_env(),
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


def resolve_bug_workspace_root(
    workspace_root: Path | None,
    target_hub: Path,
) -> Path:
    """Resolve a raiz do workspace contendo os repositórios spokes.

    Args:
        workspace_root: Override explícito informado via `--workspace-root`.
        target_hub: Diretório resolvido do spec-hub.

    Returns:
        Caminho absoluto da raiz do workspace (default: pai do spec-hub).
    """
    if workspace_root is not None:
        return workspace_root.resolve()
    return target_hub.resolve().parent


def resolve_bug_gate_repo_dir(
    bug_path: Path,
    resolved_workspace: Path,
    repo_dir: Path,
) -> Path:
    """Resolve o diretório spoke usado na validação anti-drift do bug.

    Args:
        bug_path: Caminho do `BUG-*.md` ativo.
        resolved_workspace: Raiz do workspace contendo os spokes.
        repo_dir: Diretório passado via `--repo-dir` (default `.`).

    Returns:
        Diretório spoke existente para auditoria de drift, ou `repo_dir`.
    """
    if repo_dir != Path(".") and repo_dir.is_dir():
        return repo_dir
    proposal = load_change_proposal(bug_path)
    wave = select_wave(proposal, None)
    if wave is None:
        return repo_dir
    candidate = resolve_spoke_dir_for_wave(wave, resolved_workspace)
    return candidate if candidate.is_dir() else repo_dir


def raise_for_wave_failure(result: Mapping[str, Any]) -> None:
    """Encerra o comando Click com exit code não-zero quando a onda falhar ou bloquear.

    Args:
        result: Payload JSON retornado por `run_change_wave`.

    Raises:
        SystemExit: Com código `2` se bloqueada ou com `exit_code` da onda se não-zero.
    """
    if result.get("blocked"):
        raise SystemExit(2)
    wave_exit = result.get("exit_code")
    if (
        isinstance(wave_exit, int)
        and not isinstance(wave_exit, bool)
        and wave_exit != 0
    ):
        raise SystemExit(wave_exit)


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
    "--workspace-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Raiz local contendo os repositórios spokes.",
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
    workspace_root: Path | None = None,
) -> None:
    """Executa o fluxo de bugfix unificado (`BUG-XXX.md`) standalone no harness-state."""

    target_hub = resolve_spec_hub_directory(spec_hub_dir)
    bug_ref = spec_id or target
    bug_path = find_active_bug_proposal(target_hub, bug_ref)
    if bug_path is None:
        raise click.ClickException(
            f"Bug '{bug_ref}' não encontrado em {target_hub}/changes/active."
        )
    resolved_ws = resolve_bug_workspace_root(workspace_root, target_hub)
    gate_repo_dir = resolve_bug_gate_repo_dir(bug_path, resolved_ws, repo_dir)
    capabilities = [cap for cap, _ in load_all_capability_nodes(target_hub)]
    allowed, reason = validate_bug_proposal_gate(bug_path, gate_repo_dir, capabilities)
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

    try:
        sync_artifact_tracking_issue(bug_path, spec_hub_dir=target_hub)
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao sincronizar Issue GitHub para {bug_path.name}: {exc}",
            err=True,
        )
    result = run_change_wave(
        change_path=bug_path,
        spec_hub_dir=target_hub,
        workspace_root=resolved_ws,
        live_execution=not skip_agent,
    )
    try:
        status_note = (
            "bloqueada" if result.get("blocked") else f"exit={result.get('exit_code')}"
        )
        comment_artifact_tracking_issue(
            bug_path,
            f"🐛 Execução de bugfix ({agent_name or 'pydantic-coder'}): {status_note}.",
            spec_hub_dir=target_hub,
        )
    except OSError as exc:
        click.echo(
            f"⚠️ Aviso: falha ao comentar Issue GitHub para {bug_path.name}: {exc}",
            err=True,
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
    raise_for_wave_failure(result)


@bug_group.command(name="finish")
@click.argument("bug_ref")
@click.option(
    "--pr", "pr_number", type=int, default=None, help="Número do PR mesclado."
)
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
@click.option(
    "--skip-learn-record",
    is_flag=True,
    default=False,
    help="Suprime gravação automática de aprendizado quando chamado externamente.",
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
    skip_learn_record: bool = False,
) -> None:
    """Finaliza `BUG-XXX.md` (ou Issue legada) com multi-onda, Langfuse e ES."""

    clean_ref = bug_ref.lstrip("#")
    numeric_issue_id = int(clean_ref) if clean_ref.isdigit() else None
    effective_prevention = prevention or f"Reforçar barreira contra {root_cause}."
    bug_path, target_hub = locate_active_bug_for_finish(
        bug_change, spec_hub_dir, clean_ref
    )
    tracked_issue_num: int | None = None
    if bug_path is not None:
        tracked_issue_num, _ = extract_tracking_issue(bug_path)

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
        archived_raw = result.get("archived_path")
        if not skip_learn_record and archived_raw and Path(str(archived_raw)).is_file():
            result["learner_record"] = run_bug_finish_learner_record(
                Path(str(archived_raw)), target_hub, clean_ref
            )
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

    maybe_close_bug_issue_on_finish(
        result=result,
        numeric_issue_id=numeric_issue_id,
        tracked_issue_num=tracked_issue_num,
        target_hub=target_hub,
        repo=repo,
        comment=comment,
        clean_ref=clean_ref,
    )

    click.echo(json.dumps(result, indent=2, ensure_ascii=False))
