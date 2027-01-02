"""Orquestrador local de `ChangeProposal` (`harness change ...`) para Living Capabilities."""

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness_state import prompt_manager, prompt_promotion
from harness_state.baseline_marker import find_pending_baseline_repo_names
from harness_state.capabilities import (
    find_restricted_wave_repos,
    load_all_capability_nodes,
    load_manifest,
)
from harness_state.client import resolve_hub_ecosystem
from harness_state.contracts import verify_contracts_against_ast
from harness_state.github_tracking import (
    close_tracking_issue,
    extract_tracking_issue,
    resolve_hub_github_repo,
)
from harness_state.mcp_server import create_mcp_server
from harness_state.models import (
    ChangeProposal,
    ContractSpec,
    ExecutionWave,
    SubTask,
)
from harness_state.release import is_dependency_release_satisfied
from harness_state.runtimes.llm_tiers import run_coroutine_sync_safe
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift_for_files,
    check_traceability,
    contract_relevant_for_repo,
    get_git_changed_python_files,
    has_matching_repo_owner,
)
from harness_state.spec.lifecycle import (
    COMPLETED_WAVE_STATES,
    collect_orphan_requirements,
    collect_unsatisfied_wave_dependencies,
    enrich_spec_lockfile,
    extract_ast_amendments_from_markdown,
    extract_yaml_frontmatter,
    generate_spec_lockfile,
    load_change_proposal,
    parse_execution_waves,
    record_wave_completion,
    refresh_wave_lockfile_status,
    render_markdown_with_frontmatter,
    unblock_ready_waves,
    write_wave_spec_lockfile,
)
from harness_state.spec.wave_pr import ensure_wave_branch, publish_wave_pr
from harness_state.workspace_sync import sync_workspace_context


def resolve_change_proposal_path(change_ref: str, spec_hub_dir: Path) -> Path:
    """Resolve caminho de um `ChangeProposal` por path direto ou ID (`CHG-006`)."""
    candidate = Path(change_ref)
    if candidate.is_file():
        return candidate
    active_dir = spec_hub_dir / "changes" / "active"
    if not active_dir.is_dir():
        raise FileNotFoundError(
            f"Diretório changes/active não encontrado em {spec_hub_dir}."
        )
    target = change_ref.strip().upper()
    for md_file in sorted(active_dir.glob("*.md")):
        if md_file.stem.upper() == target or md_file.stem.upper().startswith(f"{target}-"):
            return md_file
    raise FileNotFoundError(
        f"Change Proposal '{change_ref}' não encontrado em {active_dir}."
    )


def get_next_runnable_wave(proposal: ChangeProposal) -> ExecutionWave | None:
    """Retorna a primeira onda pronta para execução respeitando `depends_on`."""
    wave_by_num = {wave.wave: wave for wave in proposal.execution_waves}
    for wave in sorted(proposal.execution_waves, key=lambda item: item.wave):
        if wave.status.upper() not in ("PENDING", "IN_PROGRESS"):
            continue
        deps_done = all(
            dep in wave_by_num
            and wave_by_num[dep].status.upper() in COMPLETED_WAVE_STATES
            for dep in wave.depends_on
        )
        if deps_done:
            return wave
    return None


def resolve_spoke_dir_for_wave(wave: ExecutionWave, workspace_root: Path) -> Path:
    """Resolve o diretório local do repositório spoke para uma onda."""
    repo_name = wave.repo.split("/")[-1]
    return workspace_root / repo_name


def resolve_gate2_provenance(
    change_path: Path,
    spec_hub_dir: Path,
) -> tuple[str, str]:
    """Recupera a proveniência do spec-hub pinada no Gate 2.

    Args:
        change_path: Caminho do Change Proposal aprovado.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Tupla `(spec_hub_repo, spec_hub_sha)`; o SHA é auto-resolvido a partir do
        `HEAD` do spec-hub quando o Change Proposal não o declarou.
    """
    frontmatter, _ = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    repo = str(frontmatter.get("spec_hub_repo") or "")
    sha = str(frontmatter.get("spec_hub_sha") or "")
    return repo, sha or get_spec_hub_head_sha(spec_hub_dir)


def resolve_gate2_spec_hub_repo(
    spec_hub_dir: Path,
    explicit_repo: str,
    pinned_repo: str = "",
) -> str:
    """Resolve o slug `owner/repo` do spec-hub usado como proveniência no Gate 2.

    Evita persistir `spec_hub_repo: ""` no lockfile autoritativo quando o slug não
    é informado explicitamente: o `origin` do spec-hub identifica `owner/repo`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        explicit_repo: Slug informado explicitamente pelo operador.
        pinned_repo: Valor já pinado no frontmatter do Change Proposal.

    Returns:
        Slug `owner/repo` resolvido; string vazia quando indeterminável.
    """
    if explicit_repo:
        return explicit_repo
    return resolve_hub_github_repo(spec_hub_dir) or pinned_repo


def get_spec_hub_head_sha(spec_hub_dir: Path) -> str:
    """Retorna o commit SHA `HEAD` do `spec-hub`, ou `'local'` se indisponível."""
    if not (spec_hub_dir / ".git").exists():
        return "local"
    proc = subprocess.run(
        ["git", "-C", str(spec_hub_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else "local"


def select_wave(
    proposal: ChangeProposal,
    wave_number: int | None,
) -> ExecutionWave | None:
    """Seleciona a onda explícita ou a próxima executável."""
    if wave_number is not None:
        return next(
            (wave for wave in proposal.execution_waves if wave.wave == wave_number),
            None,
        )
    return get_next_runnable_wave(proposal)


def write_wave_lockfile(
    proposal: ChangeProposal,
    wave: ExecutionWave,
    spec_hub_dir: Path,
    workspace_root: Path,
    spec_hub_repo: str = "",
    spec_hub_sha: str = "",
) -> Path | None:
    """Gera, enriquece e persiste o lockfile da onda no spoke existente.

    O lockfile autoritativo é gravado em
    `.harness/spec-locks/<change-id>-w<N>.json`; `.harness/spec-lock.json`
    permanece como espelho read-only da última onda emitida.

    Args:
        proposal: Change Proposal em execução.
        wave: Onda composta atribuída ao spoke.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        workspace_root: Raiz do workspace com os spokes locais.
        spec_hub_repo: Slug `owner/repo` do spec-hub.
        spec_hub_sha: Commit SHA imutável (auto-resolvido quando vazio).

    Returns:
        Caminho do lockfile por onda ou None quando o spoke não existe localmente.
    """
    spoke_dir = resolve_spoke_dir_for_wave(wave, workspace_root)
    if not spoke_dir.is_dir():
        return None
    sha = spec_hub_sha or get_spec_hub_head_sha(spec_hub_dir)
    raw_lock = generate_spec_lockfile(proposal, wave, sha)
    enriched = enrich_spec_lockfile(
        raw_lock,
        spec_hub_dir=spec_hub_dir,
        spec_hub_repo=spec_hub_repo,
    )
    return write_wave_spec_lockfile(spoke_dir, enriched)


def refresh_frozen_wave_lockfile(
    proposal: ChangeProposal,
    wave: ExecutionWave,
    wave_status: str,
    workspace_root: Path | None,
) -> Path | None:
    """Atualiza o lockfile já emitido da onda congelada quando há workspace local.

    Args:
        proposal: Change Proposal em fechamento.
        wave: Onda recém-congelada.
        wave_status: Novo estado da onda (`FROZEN`).
        workspace_root: Raiz do workspace com os spokes locais.

    Returns:
        Caminho do lockfile atualizado ou None quando não aplicável.
    """
    if workspace_root is None:
        return None
    return refresh_wave_lockfile_status(
        spoke_dir=resolve_spoke_dir_for_wave(wave, workspace_root),
        change_id=proposal.change_id,
        wave=wave.wave,
        wave_status=wave_status,
    )


async def save_change_with_store_lifecycle(
    state_store: Any,
    proposal: ChangeProposal,
    ecosystem: str,
    spec_hub_sha: str,
) -> None:
    """Persiste `proposal` garantindo `__aexit__` do store antes do loop encerrar."""
    if hasattr(state_store, "__aenter__") and hasattr(state_store, "__aexit__"):
        async with state_store:
            await state_store.save_change(
                proposal,
                ecosystem=ecosystem,
                spec_hub_sha=spec_hub_sha,
            )
        return
    await state_store.save_change(
        proposal,
        ecosystem=ecosystem,
        spec_hub_sha=spec_hub_sha,
    )


async def update_change_wave_with_store_lifecycle(
    state_store: Any,
    change_id: str,
    wave: int,
    wave_status: str,
    ecosystem: str,
) -> None:
    """Atualiza status de onda garantindo `__aexit__` do store antes do loop encerrar."""
    if hasattr(state_store, "__aenter__") and hasattr(state_store, "__aexit__"):
        async with state_store:
            await state_store.update_change_wave(
                change_id,
                wave,
                wave_status,
                ecosystem=ecosystem,
            )
        return
    await state_store.update_change_wave(
        change_id,
        wave,
        wave_status,
        ecosystem=ecosystem,
    )


def sync_change_state_to_store(
    state_store: Any | None,
    proposal: ChangeProposal,
    spec_hub_dir: Path,
    spec_hub_sha: str = "",
) -> bool:
    """Persiste `change:<ecosystem>:<id>` no `StateStoreProtocol` isolado por spec-hub."""
    if state_store is None or not hasattr(state_store, "save_change"):
        return False
    ecosystem = resolve_hub_ecosystem(spec_hub_dir)
    run_coroutine_sync_safe(
        save_change_with_store_lifecycle(
            state_store,
            proposal,
            ecosystem,
            spec_hub_sha,
        )
    )
    return True


def parse_required_release_spec(required_release: str) -> tuple[str, str]:
    """Extrai `(package_or_repo, min_version)` de `'harness-state>=0.9.0'`."""
    match = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*(?:>=|==|~=|>)?\s*v?([0-9]+\.[0-9]+\.[0-9]+)\s*$", required_release)
    if match:
        return match.group(1), match.group(2)
    return required_release.strip(), ""


def resolve_latest_repo_tag(repo_name: str, workspace_root: Path) -> str | None:
    """Obtém a tag SemVer mais recente de um repositório irmão local."""
    repo_dir = workspace_root / repo_name.split("/")[-1]
    if not (repo_dir / ".git").exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "describe", "--tags", "--abbrev=0"],
        capture_output=True,
        text=True,
        check=False,
    )
    tag = proc.stdout.strip()
    return tag if proc.returncode == 0 and tag else None


def check_wave_release_gate(
    wave: ExecutionWave,
    workspace_root: Path,
    latest_release_resolver: Callable[[str], str | None] | None = None,
) -> tuple[bool, str]:
    """Verifica barreira causal SemVer (`release_gate`) para ondas cross-repo."""
    if not wave.release_gate or not wave.required_release:
        return True, ""
    pkg_name, expected_ver = parse_required_release_spec(wave.required_release)
    if not expected_ver:
        return True, ""
    latest_tag = (
        latest_release_resolver(pkg_name)
        if latest_release_resolver is not None
        else resolve_latest_repo_tag(pkg_name, workspace_root)
    )
    if is_dependency_release_satisfied(expected_ver, latest_tag):
        return True, ""
    return (
        False,
        (
            f"Release Gate bloqueado para onda {wave.wave}: exige "
            f"{wave.required_release}, mas versão detectada em {pkg_name} é "
            f"{latest_tag or 'nenhuma'}."
        ),
    )


def validate_gate2_requirements(
    waves_raw: Any,
    change_path: Path,
    spec_hub_dir: Path,
) -> dict[str, list[int]]:
    """Valida que nenhuma onda não concluída declara REQ-ID órfão.

    Args:
        waves_raw: Lista bruta de ondas do frontmatter (já desbloqueada em memória).
        change_path: Caminho do Change Proposal avaliado.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Mapa vazio quando todas as ondas estão sadias.

    Raises:
        ValueError: Quando há REQ-ID inexistente no catálogo ou de outra capability.
    """
    orphan_reqs = collect_orphan_requirements(
        parse_execution_waves(waves_raw), spec_hub_dir
    )
    if orphan_reqs:
        raise ValueError(
            f"Gate 2 recusado para {change_path.name}: REQ-IDs órfãos detectados "
            f"{sorted(orphan_reqs)} (inexistentes no catálogo do spec-hub ou "
            "pertencentes a outra capability). Corrija as ondas antes de aprovar."
        )
    return orphan_reqs


def approve_change_proposal(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path | None = None,
    spec_hub_repo: str = "",
    spec_hub_sha: str = "",
    state_store: Any | None = None,
) -> dict[str, Any]:
    """Aprova um `ChangeProposal` (Gate 2), desbloqueia ondas e emite lockfiles por onda.

    A proveniência do spec-hub (`spec_hub_repo`/`spec_hub_sha`) fica pinada no
    frontmatter para ser preservada em toda reemissão posterior do lockfile; quando
    o slug não é informado explicitamente, ele é resolvido pelo `origin` do spec-hub.

    Args:
        change_path: Caminho do Change Proposal em `changes/active/`.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        workspace_root: Raiz do workspace com os spokes locais.
        spec_hub_repo: Slug `owner/repo` do spec-hub.
        spec_hub_sha: Commit SHA imutável (auto-resolvido quando vazio).
        state_store: `StateStoreProtocol` opcional para sincronizar o Change.

    Returns:
        Dicionário com `change_id`, `status`, `spec_hub_sha`, `active_waves`,
        `lockfiles_written`, `orphan_reqs` e `redis_synced`.

    Raises:
        ValueError: Quando alguma onda não concluída referencia REQ-ID órfão; o
            Change Proposal permanece em `DRAFT` e nenhum lockfile é emitido.
    """
    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    waves_raw = frontmatter.get("execution_waves", [])
    if isinstance(waves_raw, list):
        unblock_ready_waves(waves_raw)
        frontmatter["execution_waves"] = waves_raw
    orphan_reqs = validate_gate2_requirements(waves_raw, change_path, spec_hub_dir)
    resolved_sha = spec_hub_sha or get_spec_hub_head_sha(spec_hub_dir)
    resolved_repo = resolve_gate2_spec_hub_repo(
        spec_hub_dir,
        spec_hub_repo,
        pinned_repo=str(frontmatter.get("spec_hub_repo") or ""),
    )
    frontmatter["status"] = "APPROVED"
    frontmatter["spec_hub_sha"] = resolved_sha
    if resolved_repo:
        frontmatter["spec_hub_repo"] = resolved_repo
    change_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8"
    )

    proposal = load_change_proposal(change_path)
    active_waves = [
        wave
        for wave in proposal.execution_waves
        if wave.status.upper() in ("PENDING", "IN_PROGRESS")
    ]
    lockfiles_written: list[str] = []
    if workspace_root is not None:
        for wave in active_waves:
            written = write_wave_lockfile(
                proposal,
                wave,
                spec_hub_dir,
                workspace_root,
                spec_hub_repo=resolved_repo,
                spec_hub_sha=resolved_sha,
            )
            if written is not None:
                lockfiles_written.append(str(written))

    redis_synced = sync_change_state_to_store(
        state_store, proposal, spec_hub_dir=spec_hub_dir, spec_hub_sha=resolved_sha
    )
    return {
        "change_id": proposal.change_id,
        "status": "APPROVED",
        "spec_hub_sha": resolved_sha,
        "active_waves": [wave.wave for wave in active_waves],
        "lockfiles_written": lockfiles_written,
        "orphan_reqs": orphan_reqs,
        "redis_synced": redis_synced,
    }


def collect_relevant_contracts(
    capabilities: list[Any],
    spoke_dir: Path,
) -> list[ContractSpec]:
    """Seleciona contratos AST pertencentes ao repositório spoke."""
    strict_repo_match = has_matching_repo_owner(capabilities, spoke_dir)
    relevant: list[ContractSpec] = []
    for cap in capabilities:
        for contract in cap.contracts:
            if contract_relevant_for_repo(contract, spoke_dir, strict_repo_match):
                relevant.append(contract)
    return relevant


def verify_change_wave(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    wave_number: int | None = None,
) -> dict[str, Any]:
    """Executa Traceability, Contract-to-AST e AST Drift para uma onda local."""
    proposal = load_change_proposal(change_path)
    wave = select_wave(proposal, wave_number)
    if wave is None and proposal.execution_waves:
        wave = proposal.execution_waves[0]
    if wave is None:
        raise ValueError(f"Nenhuma onda encontrada em {change_path.name}.")

    spoke_dir = resolve_spoke_dir_for_wave(wave, workspace_root)
    trace_passed = True
    missing_reqs: list[str] = []
    if wave.requirements:
        trace_report = check_traceability(wave.requirements, spoke_dir)
        trace_passed = trace_report.passed
        missing_reqs = list(trace_report.missing_reqs)

    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    relevant_contracts = collect_relevant_contracts(capabilities, spoke_dir)
    contract_result = verify_contracts_against_ast(relevant_contracts, spoke_dir)
    changed_files = get_git_changed_python_files(spoke_dir)
    drift_report = check_spec_code_drift_for_files(
        spoke_dir,
        capabilities,
        changed_files=changed_files,
        active_change=proposal,
    )
    drift_violations = [*drift_report.contract_drifts, *drift_report.unowned_symbols]
    drift_passed = not drift_report.has_drift

    return {
        "change_id": proposal.change_id,
        "wave": wave.wave,
        "repo": wave.repo,
        "passed": trace_passed and contract_result.valid and drift_passed,
        "traceability_passed": trace_passed,
        "contracts_passed": contract_result.valid,
        "drift_passed": drift_passed,
        "missing_reqs": missing_reqs,
        "contract_errors": list(contract_result.errors),
        "drift_violations": drift_violations,
    }


def sync_prompts_from_langfuse_before_wave(
    prompts: list[str],
    spoke_dir: Path,
    prompt_fetcher: Callable[[str], tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Baixa a última versão dos prompts do Langfuse (SSOT) antes de editar código."""
    if not prompts:
        return {"synced": [], "skipped": [], "error": ""}

    fetcher = prompt_fetcher
    if fetcher is None:

        mgr = prompt_manager.LangfusePromptManager()
        if not mgr.is_configured:
            return {"synced": [], "skipped": list(prompts), "error": ""}
        fetcher = mgr.fetch_prompt

    ssot_dir = spoke_dir / ".harness" / "langfuse-ssot"
    ssot_dir.mkdir(parents=True, exist_ok=True)
    synced: list[dict[str, Any]] = []
    for prompt_name in prompts:
        try:
            text, version = fetcher(prompt_name)
        except Exception as exc:  # noqa: BLE001 — bloqueia onda se SSOT Langfuse falhar
            return {
                "synced": synced,
                "skipped": [],
                "error": f"Falha ao baixar última versão do prompt '{prompt_name}' no Langfuse (SSOT): {exc}",
            }
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", prompt_name).strip("_") or "prompt"
        target_file = ssot_dir / f"{safe_name}.v{version}.txt"
        target_file.write_text(text, encoding="utf-8")
        synced.append({"name": prompt_name, "version": version, "path": str(target_file)})
    return {"synced": synced, "skipped": [], "error": ""}


def check_upstream_fork_guard(
    target_repos: list[str],
    spec_hub_dir: Path,
    allow_upstream_fork: bool = False,
) -> list[str]:
    """Verifica repositórios protegidos por política upstream/vendor sem opt-in.

    Args:
        target_repos: Lista de identificadores de repositórios alvo.
        spec_hub_dir: Diretório raiz do spec-hub.
        allow_upstream_fork: Quando True, libera explicitamente a execução.

    Returns:
        Lista de identificadores (`repo` ou `name`) dos repositórios bloqueados.
    """
    if allow_upstream_fork:
        return []
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return []
    manifest = load_manifest(manifest_path)
    restricted = find_restricted_wave_repos(target_repos, manifest)
    return [repo.repo or repo.name for repo in restricted]


def describe_restricted_repos(
    target_repos: list[str],
    spec_hub_dir: Path,
) -> str:
    """Formata detalhes de ownership e modification_policy de repositórios bloqueados.

    Args:
        target_repos: Lista de identificadores de repositórios alvo.
        spec_hub_dir: Diretório raiz do spec-hub.

    Returns:
        Descrição resumida da política de preservação aplicável.
    """
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return "upstream-fork"
    manifest = load_manifest(manifest_path)
    restricted = find_restricted_wave_repos(target_repos, manifest)
    if not restricted:
        return "upstream-fork"
    return "; ".join(
        f"{repo.repo or repo.name}: ownership={repo.ownership}, "
        f"modification_policy={repo.modification_policy}"
        for repo in restricted
    )


def prepare_wave_branch_if_enabled(
    spoke_dir: Path,
    branch: str,
    live_execution: bool,
    branch_preparer: Callable[[Path, str], tuple[bool, str]] | None = None,
) -> tuple[bool, str]:
    """Prepara a branch da onda quando execução live ou callback estiver ativo.

    Args:
        spoke_dir: Diretório local do repositório spoke.
        branch: Nome da branch dedicada à onda.
        live_execution: Indica se a execução real está habilitada.
        branch_preparer: Callback opcional para preparação da branch.

    Returns:
        Tupla ``(ok, error)`` com o resultado da preparação.
    """
    if not (live_execution or branch_preparer is not None) or not spoke_dir.is_dir():
        return True, ""
    preparer = branch_preparer or ensure_wave_branch
    return preparer(spoke_dir, branch)


def publish_wave_pr_if_enabled(
    spoke_dir: Path,
    proposal: ChangeProposal,
    wave: ExecutionWave,
    branch: str,
    exit_code: int,
    live_execution: bool,
    pr_publisher: (
        Callable[[Path, ChangeProposal, ExecutionWave, str], tuple[str, str]] | None
    ) = None,
    change_path: Path | None = None,
    spec_hub_dir: Path | None = None,
) -> tuple[str, str]:
    """Publica o PR da onda quando o runner concluir com sucesso e estiver habilitado.

    Args:
        spoke_dir: Diretório local do repositório spoke.
        proposal: Proposta de mudança em execução.
        wave: Onda executada.
        branch: Branch publicada da onda.
        exit_code: Código de retorno do runner da onda.
        live_execution: Indica se a execução real está habilitada.
        pr_publisher: Callback opcional para publicação do Pull Request.
        change_path: Caminho opcional do arquivo ``CHG-*.md`` para ler tracking issue.
        spec_hub_dir: Diretório opcional do Spec Hub para resolver ``hub_repo``.

    Returns:
        Tupla ``(pr_url, pr_error)``.
    """
    should_publish = (
        exit_code == 0
        and (live_execution or pr_publisher is not None)
        and spoke_dir.is_dir()
    )
    if not should_publish:
        return "", ""
    if pr_publisher is not None:
        return pr_publisher(spoke_dir, proposal, wave, branch)
    tracking_issue, tracking_issue_url = (
        extract_tracking_issue(change_path) if change_path is not None else (None, "")
    )
    hub_repo = (
        resolve_hub_github_repo(spec_hub_dir) if spec_hub_dir is not None else None
    )
    return publish_wave_pr(
        spoke_dir,
        proposal,
        wave,
        branch,
        tracking_issue=tracking_issue,
        tracking_issue_url=tracking_issue_url,
        hub_repo=hub_repo,
    )


def run_change_wave(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    wave_number: int | None = None,
    live_execution: bool = False,
    enforce_fail_first: bool = True,
    runner: PydanticCoderRunner | None = None,
    state_store: Any | None = None,
    latest_release_resolver: Callable[[str], str | None] | None = None,
    prompt_fetcher: Callable[[str], tuple[str, int]] | None = None,
    allow_upstream_fork: bool = False,
    sync_workspace: bool = True,
    branch_preparer: Callable[[Path, str], tuple[bool, str]] | None = None,
    pr_publisher: (
        Callable[[Path, ChangeProposal, ExecutionWave, str], tuple[str, str]] | None
    ) = None,
) -> dict[str, Any]:
    """Executa uma onda aprovada de `ChangeProposal` com lockfile, release_gate e runner MCP."""
    proposal = load_change_proposal(change_path)
    if proposal.status.upper() == "DRAFT":
        return {
            "change_id": proposal.change_id,
            "blocked": True,
            "gate_waiting": "Gate 2 (Change Proposal em DRAFT)",
        }

    wave = select_wave(proposal, wave_number)
    if wave is None:
        return {
            "change_id": proposal.change_id,
            "blocked": False,
            "all_waves_complete": True,
        }

    pending_deps = collect_unsatisfied_wave_dependencies(
        proposal.execution_waves
    ).get(wave.wave, [])
    if pending_deps:
        return {
            "change_id": proposal.change_id,
            "wave": wave.wave,
            "repo": wave.repo,
            "blocked": True,
            "gate_waiting": (
                f"Onda {wave.wave} bloqueada: predecessores {pending_deps} ainda "
                "não estão FROZEN (ordem topológica do DAG composto)."
            ),
        }

    blocked_repos = check_upstream_fork_guard(
        [wave.repo],
        spec_hub_dir,
        allow_upstream_fork=allow_upstream_fork,
    )
    if blocked_repos:
        details = describe_restricted_repos([wave.repo], spec_hub_dir)
        return {
            "change_id": proposal.change_id,
            "status": "blocked",
            "blocked": True,
            "wave": wave.wave,
            "repo": wave.repo,
            "error": (
                f"Execução bloqueada: o repositório '{wave.repo}' está protegido pela "
                f"política de preservação ({details}). Use --allow-upstream-fork apenas "
                "quando explicitamente autorizado pelo operador ou inevitável."
            ),
        }

    release_ok, release_reason = check_wave_release_gate(
        wave,
        workspace_root,
        latest_release_resolver=latest_release_resolver,
    )
    if not release_ok:
        return {
            "change_id": proposal.change_id,
            "wave": wave.wave,
            "blocked": True,
            "gate_waiting": release_reason,
        }

    sync_change_state_to_store(
        state_store,
        proposal,
        spec_hub_dir=spec_hub_dir,
        spec_hub_sha=get_spec_hub_head_sha(spec_hub_dir),
    )

    spoke_dir = resolve_spoke_dir_for_wave(wave, workspace_root)
    prompt_sync = (
        sync_prompts_from_langfuse_before_wave(
            proposal.prompts,
            spoke_dir,
            prompt_fetcher=prompt_fetcher,
        )
        if proposal.prompts and spoke_dir.is_dir()
        else {"synced": [], "skipped": [], "error": ""}
    )
    if prompt_sync["error"]:
        return {
            "change_id": proposal.change_id,
            "wave": wave.wave,
            "blocked": True,
            "gate_waiting": prompt_sync["error"],
        }

    pinned_repo, pinned_sha = resolve_gate2_provenance(change_path, spec_hub_dir)
    lockfile_path = write_wave_lockfile(
        proposal,
        wave,
        spec_hub_dir,
        workspace_root,
        spec_hub_repo=pinned_repo,
        spec_hub_sha=pinned_sha,
    )

    if (
        sync_workspace
        and workspace_root.is_dir()
        and workspace_root.resolve() != spec_hub_dir.resolve()
    ):

        sync_workspace_context(
            workspace_root=workspace_root,
            spec_hub_dir=spec_hub_dir,
            sync_git=False,
            with_superpowers=False,
            include_mcp_config=False,
        )

    active_runner = runner or PydanticCoderRunner(
        live_execution=live_execution,
        include_test_engineer=enforce_fail_first,
        enforce_fail_first=enforce_fail_first,
    )
    if active_runner.mcp_server is None:
        active_runner.attach_mcp_server(create_mcp_server(spec_hub_dir, workspace_root))

    branch = f"change/{proposal.change_id.lower()}-w{wave.wave}"
    branch_ok, branch_err = prepare_wave_branch_if_enabled(
        spoke_dir=spoke_dir,
        branch=branch,
        live_execution=live_execution,
        branch_preparer=branch_preparer,
    )
    if not branch_ok:
        return {
            "change_id": proposal.change_id,
            "wave": wave.wave,
            "repo": wave.repo,
            "branch": branch,
            "blocked": True,
            "gate_waiting": f"Falha ao preparar branch '{branch}': {branch_err}",
        }

    subtask = SubTask(
        id=f"{proposal.change_id}-W{wave.wave}",
        repo=wave.repo,
        wave=wave.wave,
        branch=branch,
    )
    exit_code, output = run_coroutine_sync_safe(
        active_runner.run_task(
            task=subtask,
            spec_path=change_path,
            spoke_dir=spoke_dir,
        )
    )
    pr_url, pr_error = publish_wave_pr_if_enabled(
        spoke_dir=spoke_dir,
        proposal=proposal,
        wave=wave,
        branch=branch,
        exit_code=exit_code,
        live_execution=live_execution,
        pr_publisher=pr_publisher,
        change_path=change_path,
        spec_hub_dir=spec_hub_dir,
    )

    return {
        "change_id": proposal.change_id,
        "wave": wave.wave,
        "repo": wave.repo,
        "branch": branch,
        "exit_code": exit_code,
        "output": output,
        "pr_url": pr_url,
        "pr_error": pr_error,
        "lockfile_path": str(lockfile_path) if lockfile_path is not None else "",
        "langfuse_synced_prompts": prompt_sync["synced"],
        "pending_baseline_repos": find_pending_baseline_repo_names(
            workspace_root, spec_hub_dir=spec_hub_dir
        ),
        "blocked": False,
    }


def continue_change_proposal(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    live_execution: bool = False,
    enforce_fail_first: bool = True,
    runner: PydanticCoderRunner | None = None,
    allow_upstream_fork: bool = False,
) -> dict[str, Any]:
    """Desbloqueia ondas prontas após predecessores `FROZEN` e retoma execução."""
    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    waves_raw = frontmatter.get("execution_waves", [])
    if isinstance(waves_raw, list) and unblock_ready_waves(waves_raw):
        frontmatter["execution_waves"] = waves_raw
        change_path.write_text(
            render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8"
        )
    return run_change_wave(
        change_path=change_path,
        spec_hub_dir=spec_hub_dir,
        workspace_root=workspace_root,
        live_execution=live_execution,
        enforce_fail_first=enforce_fail_first,
        runner=runner,
        allow_upstream_fork=allow_upstream_fork,
    )


def promote_change_prompts_if_configured(
    prompts: list[str],
    prompt_promoter: Callable[[list[str]], tuple[bool, list[str]]] | None = None,
) -> tuple[bool, list[str], list[str]]:
    """Promove prompts `draft → production` no Gate 5 quando Langfuse estiver configurado."""
    if not prompts:
        return True, [], []
    if prompt_promoter is not None:
        ok, promoted = prompt_promoter(prompts)
        pending = [] if ok else list(prompts)
        return ok, promoted, pending

    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return True, [], list(prompts)

    outcome = prompt_promotion.promote_prompts_to_production(prompts)
    pending = [p for p in prompts if p not in outcome.promoted]
    return (not outcome.blocked), list(outcome.promoted), pending


def maybe_close_change_tracking_issue(
    tracking_issue_num: int | None,
    change_id: str,
    spec_hub_dir: Path,
    hub_repo: str | None,
    issue_closer: Callable[[int, str, str], bool] | None,
) -> int | None:
    """Fecha Issue de rastreamento no GitHub ao consolidar o Gate 5."""
    if tracking_issue_num is None:
        return None
    target_repo = resolve_hub_github_repo(spec_hub_dir, hub_repo)
    if not target_repo:
        return None
    closer = issue_closer if issue_closer is not None else close_tracking_issue
    comment = f"✅ `{change_id}` consolidado no Gate 5 e arquivado em `changes/archive/`."
    return tracking_issue_num if closer(tracking_issue_num, target_repo, comment) else None


def apply_pending_amendments_to_contracts(
    contracts: list[ContractSpec],
    amendments: list[dict[str, str]],
) -> list[ContractSpec]:
    """Mescla emendas AST em memória para validar contratos pós-consolidação."""
    if not amendments:
        return list(contracts)
    by_symbol: dict[str, ContractSpec] = {c.symbol: c for c in contracts}
    ordered_symbols = [c.symbol for c in contracts]
    for item in amendments:
        symbol = item.get("symbol", "").strip()
        old_symbol = item.get("old_symbol", "").strip()
        new_sig = item.get("new_signature", "").strip()
        if not symbol or not new_sig:
            continue
        if old_symbol and old_symbol != symbol and old_symbol in by_symbol:
            by_symbol.pop(old_symbol)
            ordered_symbols = [s for s in ordered_symbols if s != old_symbol]
        by_symbol[symbol] = ContractSpec(symbol=symbol, signature=new_sig)
        if symbol not in ordered_symbols:
            ordered_symbols.append(symbol)
    return [by_symbol[sym] for sym in ordered_symbols if sym in by_symbol]


def validate_contracts_before_consolidation(
    proposal: ChangeProposal,
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
) -> None:
    """Bloqueia consolidação final quando spokes locais apresentam `CONTRACT_DRIFT`."""
    raw_text = change_path.read_text(encoding="utf-8")
    _, body = extract_yaml_frontmatter(raw_text)
    amendments = extract_ast_amendments_from_markdown(body)
    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    checked_spokes: set[Path] = set()
    for wave in proposal.execution_waves:
        spoke_dir = resolve_spoke_dir_for_wave(wave, workspace_root)
        if not spoke_dir.is_dir() or spoke_dir.resolve() in checked_spokes:
            continue
        checked_spokes.add(spoke_dir.resolve())
        relevant_contracts = collect_relevant_contracts(capabilities, spoke_dir)
        effective_contracts = apply_pending_amendments_to_contracts(
            relevant_contracts, amendments
        )
        if not effective_contracts:
            continue
        result = verify_contracts_against_ast(effective_contracts, spoke_dir)
        if not result.valid:
            details = "; ".join(result.errors)
            raise ValueError(
                f"verify-contracts falhou para {spoke_dir.name} antes de consolidar "
                f"{proposal.change_id} (CONTRACT_DRIFT): {details}. "
                f"Execute 'harness sync code-to-spec --repo-dir {spoke_dir} "
                f"--change {change_path}'."
            )


def finish_change_wave(
    change_path: Path,
    spec_hub_dir: Path,
    wave_number: int | None = None,
    state_store: Any | None = None,
    prompt_promoter: Callable[[list[str]], tuple[bool, list[str]]] | None = None,
    hub_repo: str | None = None,
    issue_closer: Callable[[int, str, str], bool] | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Registra conclusão da onda (`FROZEN`) e consolida no Gate 5 quando final."""
    proposal = load_change_proposal(change_path)
    tracking_issue_num, _ = extract_tracking_issue(change_path)
    wave = select_wave(proposal, wave_number)
    if wave is None:
        raise ValueError(f"Nenhuma onda pendente encontrada em {change_path.name}.")

    remaining_after = [
        w.wave
        for w in proposal.execution_waves
        if w.wave != wave.wave and w.status.upper() not in COMPLETED_WAVE_STATES
    ]
    if not remaining_after and workspace_root is not None:
        validate_contracts_before_consolidation(
            proposal=proposal,
            change_path=change_path,
            spec_hub_dir=spec_hub_dir,
            workspace_root=workspace_root,
        )
    promoted_prompts: list[str] = []
    pending_prompts: list[str] = []
    if not remaining_after and proposal.prompts:
        promo_ok, promoted_prompts, pending_prompts = promote_change_prompts_if_configured(
            proposal.prompts,
            prompt_promoter=prompt_promoter,
        )
        if not promo_ok:
            raise RuntimeError(
                "Promoção atômica de prompts Langfuse falhou no Gate 5; "
                f"fechamento abortado para {proposal.change_id}."
            )

    outcome = record_wave_completion(change_path, wave.wave, spec_hub_dir)
    refresh_frozen_wave_lockfile(
        proposal=proposal,
        wave=wave,
        wave_status=outcome.wave_status,
        workspace_root=workspace_root,
    )
    if state_store is not None and hasattr(state_store, "update_change_wave"):
        ecosystem = resolve_hub_ecosystem(spec_hub_dir)
        run_coroutine_sync_safe(
            update_change_wave_with_store_lifecycle(
                state_store,
                proposal.change_id,
                wave.wave,
                outcome.wave_status,
                ecosystem,
            )
        )
    closed_tracking_issue: int | None = None
    if outcome.should_close_origin_issue:
        closed_tracking_issue = maybe_close_change_tracking_issue(
            tracking_issue_num=tracking_issue_num,
            change_id=outcome.change_id,
            spec_hub_dir=spec_hub_dir,
            hub_repo=hub_repo,
            issue_closer=issue_closer,
        )
    return {
        "change_id": outcome.change_id,
        "wave": outcome.wave,
        "wave_status": outcome.wave_status,
        "lifecycle_event": outcome.lifecycle_event,
        "is_final_wave": outcome.is_final_wave,
        "consolidated": outcome.consolidated,
        "should_close_origin_issue": outcome.should_close_origin_issue,
        "closed_tracking_issue": closed_tracking_issue,
        "unblocked_waves": list(outcome.unblocked_waves),
        "updated_paths": [str(path) for path in outcome.updated_paths],
        "promoted_prompts": promoted_prompts,
        "pending_prompts": pending_prompts,
    }
