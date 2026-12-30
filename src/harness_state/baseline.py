"""Fachada pública do baseline inicial de modularização e harness da linguagem (REQ-QG-06)."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness_state.baseline_planner import (
    BaselinePlanResult,
    BaselineWaveBatch,
    create_baseline_change_proposal,
    partition_repo_baseline_batches,
    render_baseline_change_markdown,
)
from harness_state.baseline_scanner import (
    BASELINE_MARKER_REL,
    SUPPORTED_BASELINE_LANGUAGES,
    BaselineComponentState,
    RepoBaselineMarker,
    RepoBaselineReport,
    compute_language_pack_fingerprint,
    find_pending_baseline_repo_names,
    has_complete_baseline_marker,
    is_language_harness_installed,
    load_repo_baseline_marker,
    scan_repo_baseline,
    scan_workspace_baselines,
    write_repo_baseline_marker,
)
from harness_state.installer import install_module_harness

__all__ = [
    "BASELINE_MARKER_REL",
    "SUPPORTED_BASELINE_LANGUAGES",
    "BaselineComponentState",
    "BaselinePlanResult",
    "BaselineWaveBatch",
    "RepoBaselineMarker",
    "RepoBaselineReport",
    "apply_repo_baseline",
    "compute_language_pack_fingerprint",
    "create_baseline_change_proposal",
    "find_pending_baseline_repo_names",
    "get_repo_head_sha",
    "has_complete_baseline_marker",
    "is_language_harness_installed",
    "load_repo_baseline_marker",
    "partition_repo_baseline_batches",
    "render_baseline_change_markdown",
    "scan_repo_baseline",
    "scan_workspace_baselines",
    "write_repo_baseline_marker",
]


def get_repo_head_sha(repo_dir: Path) -> str:
    """Retorna o commit SHA `HEAD` curto do repositório, ou `'local'`."""
    if not (repo_dir / ".git").exists():
        return "local"
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else "local"


def collect_baseline_blockers(
    report: RepoBaselineReport,
    *,
    accept_residual: bool,
) -> list[str]:
    """Identifica bloqueadores objetivos que impedem a certificação do baseline."""
    blockers: list[str] = []
    if report.ast_violation_count > 0:
        blockers.append(f"ast_violations={report.ast_violation_count}")
    if report.complexity_violation_count > 0:
        blockers.append(f"complexity_violations={report.complexity_violation_count}")
    if report.modularity_cycles:
        blockers.append(f"modularity_cycles={len(report.modularity_cycles)}")
    if report.modularity_review_files and not accept_residual:
        blockers.append(f"modularity_review_files={len(report.modularity_review_files)}")
    return blockers


def apply_repo_baseline(
    repo_dir: Path,
    *,
    language: str | None = None,
    spec_hub_dir: Path | None = None,
    mark_only: bool = False,
    accept_residual: bool = False,
    live_execution: bool = False,
    max_waves: int = 1,
    runner: Any | None = None,
) -> dict[str, Any]:
    """Instala o harness da linguagem, valida sensores e certifica `.harness/baseline.json`.

    Args:
        repo_dir: Diretório raiz do repositório alvo.
        language: Linguagem explícita opcional.
        spec_hub_dir: Diretório opcional do Spec Hub.
        mark_only: Se True, não instala artefatos — apenas valida e grava marcador.
        accept_residual: Se True, aceita apenas `modularity_review_files` residuais
            quando AST, complexidade e ciclos estiverem zerados.
        live_execution: Se True, permite acionar `runner` para até `max_waves` ondas.
        max_waves: Quantidade máxima de ondas executadas quando `live_execution=True`.
        runner: Runner opcional injetado para testes ou execução real.

    Returns:
        Dicionário contendo `certified`, `marker_path` (quando certificado),
        `blockers`, `batches` e `report`.
    """
    resolved = repo_dir.resolve()
    initial = scan_repo_baseline(resolved, language=language)
    if initial.status == "not_applicable":
        return {
            "certified": False,
            "blockers": [f"unsupported_language={initial.language}"],
            "batches": [],
            "report": initial.to_dict(),
        }

    if not mark_only and not is_language_harness_installed(resolved, initial.language):
        install_module_harness(
            project_root=resolved,
            language=initial.language,
            with_superpowers=False,
            spec_hub_dir=spec_hub_dir,
        )

    report = scan_repo_baseline(resolved, language=initial.language)
    batches = partition_repo_baseline_batches(
        report,
        repo_slug=resolved.name,
        batch_size=3,
    )
    if live_execution and runner is not None and report.pending_files:
        for batch in batches[: max(1, max_waves)]:
            runner(repo_dir=resolved, batch=batch)
        report = scan_repo_baseline(resolved, language=initial.language)

    blockers = collect_baseline_blockers(report, accept_residual=accept_residual)
    if blockers:
        return {
            "certified": False,
            "marker_path": "",
            "blockers": blockers,
            "batches": [batch.to_dict() for batch in batches],
            "report": report.to_dict(),
        }

    now_iso = datetime.now(UTC).isoformat()
    commit_sha = get_repo_head_sha(resolved)
    marker = RepoBaselineMarker(
        schema_version="1.0",
        language=report.language,
        language_harness=BaselineComponentState(
            applied=True,
            applied_at=now_iso,
            verified_commit=commit_sha,
            pack_fingerprint=compute_language_pack_fingerprint(report.language),
        ),
        modularity=BaselineComponentState(
            applied=True,
            applied_at=now_iso,
            verified_commit=commit_sha,
            waves_completed=len(batches),
        ),
    )
    marker_path = write_repo_baseline_marker(resolved, marker)
    updated_report = scan_repo_baseline(resolved, language=report.language)
    return {
        "certified": True,
        "marker_path": str(marker_path),
        "blockers": [],
        "batches": [],
        "report": updated_report.to_dict(),
    }
