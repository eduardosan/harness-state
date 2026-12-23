"""Orquestrador local de `ChangeProposal` (`harness change ...`) para Living Capabilities."""

import asyncio
import subprocess
from pathlib import Path
from typing import Any

from harness_state.capabilities import load_all_capability_nodes
from harness_state.contracts import verify_contracts_against_ast
from harness_state.mcp_server import create_mcp_server
from harness_state.models import (
    ChangeProposal,
    ContractSpec,
    ExecutionWave,
    SubTask,
)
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
    enrich_spec_lockfile,
    extract_yaml_frontmatter,
    generate_spec_lockfile,
    load_change_proposal,
    record_wave_completion,
    render_markdown_with_frontmatter,
    unblock_ready_waves,
    write_spec_lockfile,
)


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
    """Gera, enriquece e persiste `.harness/spec-lock.json` quando o spoke existir."""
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
    return write_spec_lockfile(spoke_dir, enriched)


def approve_change_proposal(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path | None = None,
    spec_hub_repo: str = "",
    spec_hub_sha: str = "",
) -> dict[str, Any]:
    """Aprova um `ChangeProposal` (Gate 2), desbloqueia ondas e emite lockfiles."""
    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    frontmatter["status"] = "APPROVED"
    waves_raw = frontmatter.get("execution_waves", [])
    if isinstance(waves_raw, list):
        unblock_ready_waves(waves_raw)
        frontmatter["execution_waves"] = waves_raw
    change_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8"
    )

    proposal = load_change_proposal(change_path)
    resolved_sha = spec_hub_sha or get_spec_hub_head_sha(spec_hub_dir)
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
                spec_hub_repo=spec_hub_repo,
                spec_hub_sha=resolved_sha,
            )
            if written is not None:
                lockfiles_written.append(str(written))

    return {
        "change_id": proposal.change_id,
        "status": "APPROVED",
        "spec_hub_sha": resolved_sha,
        "active_waves": [wave.wave for wave in active_waves],
        "lockfiles_written": lockfiles_written,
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


def run_change_wave(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    wave_number: int | None = None,
    live_execution: bool = False,
    enforce_fail_first: bool = True,
    runner: PydanticCoderRunner | None = None,
) -> dict[str, Any]:
    """Executa uma onda aprovada de `ChangeProposal` com lockfile e runner MCP."""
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

    spoke_dir = resolve_spoke_dir_for_wave(wave, workspace_root)
    lockfile_path = write_wave_lockfile(proposal, wave, spec_hub_dir, workspace_root)

    active_runner = runner or PydanticCoderRunner(
        live_execution=live_execution,
        include_test_engineer=enforce_fail_first,
        enforce_fail_first=enforce_fail_first,
    )
    if active_runner.mcp_server is None:
        active_runner.attach_mcp_server(create_mcp_server(spec_hub_dir, workspace_root))

    branch = f"change/{proposal.change_id.lower()}-w{wave.wave}"
    subtask = SubTask(
        id=f"{proposal.change_id}-W{wave.wave}",
        repo=wave.repo,
        wave=wave.wave,
        branch=branch,
    )
    exit_code, output = asyncio.run(
        active_runner.run_task(
            task=subtask,
            spec_path=change_path,
            spoke_dir=spoke_dir,
        )
    )
    return {
        "change_id": proposal.change_id,
        "wave": wave.wave,
        "repo": wave.repo,
        "exit_code": exit_code,
        "output": output,
        "lockfile_path": str(lockfile_path) if lockfile_path is not None else "",
        "blocked": False,
    }


def continue_change_proposal(
    change_path: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    live_execution: bool = False,
    enforce_fail_first: bool = True,
    runner: PydanticCoderRunner | None = None,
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
    )


def finish_change_wave(
    change_path: Path,
    spec_hub_dir: Path,
    wave_number: int | None = None,
) -> dict[str, Any]:
    """Registra conclusão da onda (`FROZEN`) e consolida no Gate 5 quando final."""
    proposal = load_change_proposal(change_path)
    wave = select_wave(proposal, wave_number)
    if wave is None:
        raise ValueError(f"Nenhuma onda pendente encontrada em {change_path.name}.")
    outcome = record_wave_completion(change_path, wave.wave, spec_hub_dir)
    return {
        "change_id": outcome.change_id,
        "wave": outcome.wave,
        "wave_status": outcome.wave_status,
        "lifecycle_event": outcome.lifecycle_event,
        "is_final_wave": outcome.is_final_wave,
        "consolidated": outcome.consolidated,
        "should_close_origin_issue": outcome.should_close_origin_issue,
        "unblocked_waves": list(outcome.unblocked_waves),
        "updated_paths": [str(path) for path in outcome.updated_paths],
    }
