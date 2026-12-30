"""Scanner 0-token repo-wide de modularização e harness da linguagem (REQ-QG-06)."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.baseline_marker import (
    BASELINE_MARKER_REL,
    SUPPORTED_BASELINE_LANGUAGES,
    BaselineComponentState,
    RepoBaselineMarker,
    compute_language_pack_fingerprint,
    find_pending_baseline_repo_names,
    has_complete_baseline_marker,
    is_language_harness_installed,
    load_repo_baseline_marker,
    normalize_baseline_language,
    write_repo_baseline_marker,
)
from harness_state.capabilities import is_restricted_repo, load_manifest
from harness_state.installer import detect_project_language, discover_spec_hub_dir
from harness_state.sensors.ast_sensor import check_file as check_python_ast_file
from harness_state.sensors.complexity_sensor import run_complexity_sensor
from harness_state.sensors.modularity_graph import collect_repo_source_files
from harness_state.sensors.modularity_sensor import analyze_diff_modularity
from harness_state.spec_router import route_code_for_language

__all__ = [
    "BASELINE_MARKER_REL",
    "SUPPORTED_BASELINE_LANGUAGES",
    "BaselineComponentState",
    "RepoBaselineMarker",
    "RepoBaselineReport",
    "collect_python_static_offenders",
    "collect_routed_specs_for_files",
    "compute_language_pack_fingerprint",
    "find_pending_baseline_repo_names",
    "has_complete_baseline_marker",
    "is_language_harness_installed",
    "is_test_source_path",
    "load_repo_baseline_marker",
    "scan_repo_baseline",
    "scan_workspace_baselines",
    "write_repo_baseline_marker",
]

TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__"})


@dataclass(slots=True)
class RepoBaselineReport:
    """Relatório 0-token da situação de baseline de um repositório."""

    repo_name: str
    repo_path: Path
    language: str
    status: str
    marker_present: bool
    harness_installed: bool
    language_harness_applied: bool
    modularity_applied: bool
    total_source_files: int = 0
    ast_violation_count: int = 0
    complexity_violation_count: int = 0
    modularity_review_files: list[str] = field(default_factory=list)
    modularity_cycles: list[list[str]] = field(default_factory=list)
    routed_specs: list[str] = field(default_factory=list)
    pending_files: list[str] = field(default_factory=list)
    restricted_reason: str = ""

    def __repr__(self) -> str:
        """Representação concisa do relatório de baseline."""
        return (
            f"RepoBaselineReport(repo={self.repo_name!r}, status={self.status!r}, "
            f"pending={len(self.pending_files)})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Converte o relatório para dicionário JSON-serializável."""
        return {
            "repo_name": self.repo_name,
            "repo_path": str(self.repo_path),
            "language": self.language,
            "status": self.status,
            "marker_present": self.marker_present,
            "harness_installed": self.harness_installed,
            "language_harness_applied": self.language_harness_applied,
            "modularity_applied": self.modularity_applied,
            "total_source_files": self.total_source_files,
            "ast_violation_count": self.ast_violation_count,
            "complexity_violation_count": self.complexity_violation_count,
            "modularity_review_files": self.modularity_review_files,
            "modularity_cycles": self.modularity_cycles,
            "routed_specs": self.routed_specs,
            "pending_files": self.pending_files,
            "restricted_reason": self.restricted_reason,
        }


def is_test_source_path(rel_path: Path) -> bool:
    """Identifica arquivos de teste para evitar falsos positivos de LCOM4/Leiden."""
    if any(part.lower() in TEST_DIR_NAMES for part in rel_path.parts[:-1]):
        return True
    name = rel_path.name.lower()
    if name.startswith("test_") or name.endswith(("_test.py", "_test.go")):
        return True
    return ".test." in name or ".spec." in name


def collect_python_static_offenders(
    repo_dir: Path,
    source_files: list[Path],
) -> tuple[int, int, list[str]]:
    """Executa AST Sensor e complexipy sobre arquivos Python do repositório."""
    if not source_files:
        return 0, 0, []
    ast_count = 0
    offenders: list[str] = []
    seen: set[str] = set()
    for src_file in source_files:
        violations = check_python_ast_file(src_file)
        if not violations:
            continue
        ast_count += len(violations)
        rel = src_file.relative_to(repo_dir).as_posix()
        if rel not in seen:
            seen.add(rel)
            offenders.append(rel)

    complexity_violations = run_complexity_sensor(
        [str(path) for path in source_files], root_dir=repo_dir
    )
    for cv in complexity_violations:
        cv_path = Path(cv.file_path)
        rel = (
            cv_path.resolve().relative_to(repo_dir.resolve()).as_posix()
            if cv_path.is_absolute()
            else cv_path.as_posix()
        )
        if rel not in seen:
            seen.add(rel)
            offenders.append(rel)
    return ast_count, len(complexity_violations), offenders


def collect_routed_specs_for_files(
    source_files: list[Path],
    language: str,
) -> list[str]:
    """Coleta identificadores de deep specs do `spec_router` acionados pelos arquivos."""
    specs: set[str] = set()
    for src_file in source_files:
        try:
            content = src_file.read_text(encoding="utf-8")
        except OSError:
            continue
        specs.update(route_code_for_language(content, language).specs)
    return sorted(specs)


def scan_repo_baseline(
    repo_dir: Path,
    language: str | None = None,
    *,
    restricted_reason: str = "",
    include_restricted: bool = False,
) -> RepoBaselineReport:
    """Executa auditoria determinística 0-token de baseline em um repositório."""
    resolved = repo_dir.resolve()
    raw_lang = language or detect_project_language(resolved)
    norm_lang = normalize_baseline_language(raw_lang)

    if restricted_reason and not include_restricted:
        return RepoBaselineReport(
            repo_name=resolved.name,
            repo_path=resolved,
            language=norm_lang,
            status="skipped_restricted",
            marker_present=has_complete_baseline_marker(resolved),
            harness_installed=False,
            language_harness_applied=False,
            modularity_applied=False,
            restricted_reason=restricted_reason,
        )

    if norm_lang not in SUPPORTED_BASELINE_LANGUAGES:
        return RepoBaselineReport(
            repo_name=resolved.name,
            repo_path=resolved,
            language=norm_lang,
            status="not_applicable",
            marker_present=False,
            harness_installed=False,
            language_harness_applied=False,
            modularity_applied=False,
        )

    marker = load_repo_baseline_marker(resolved)
    harness_ok = is_language_harness_installed(resolved, norm_lang)
    lh_applied = bool(marker and marker.language_harness.applied)
    mod_applied = bool(marker and marker.modularity.applied)

    raw_source_files = collect_repo_source_files(resolved, norm_lang)
    source_files = [
        path
        for path in raw_source_files
        if not any(
            part.startswith(".")
            for part in path.resolve().relative_to(resolved).parts
        )
    ]
    prod_files = [
        path
        for path in source_files
        if not is_test_source_path(path.resolve().relative_to(resolved))
    ]
    mod_report = analyze_diff_modularity(
        repo_dir=resolved,
        target_files=prod_files,
        language=norm_lang,
    )
    review_files = sorted(
        Path(item.file_path).resolve().relative_to(resolved).as_posix()
        for item in mod_report.files
        if item.gate == "REVIEW"
    )
    ast_count, cc_count, static_offenders = (
        collect_python_static_offenders(resolved, source_files)
        if norm_lang == "python"
        else (0, 0, [])
    )
    pending_files = list(dict.fromkeys([*static_offenders, *review_files]))
    routed_specs = collect_routed_specs_for_files(source_files, norm_lang)
    return RepoBaselineReport(
        repo_name=resolved.name,
        repo_path=resolved,
        language=norm_lang,
        status="complete" if (lh_applied and mod_applied) else "pending",
        marker_present=marker is not None,
        harness_installed=harness_ok,
        language_harness_applied=lh_applied,
        modularity_applied=mod_applied,
        total_source_files=len(source_files),
        ast_violation_count=ast_count,
        complexity_violation_count=cc_count,
        modularity_review_files=review_files,
        modularity_cycles=mod_report.cycles,
        routed_specs=routed_specs,
        pending_files=pending_files,
        restricted_reason=restricted_reason,
    )


def scan_workspace_baselines(
    workspace_root: Path,
    spec_hub_dir: Path | None = None,
    *,
    include_restricted: bool = False,
) -> list[RepoBaselineReport]:
    """Audita todos os repositórios declarados no `manifest.yaml` (ou subdiretórios)."""
    resolved_ws = workspace_root.resolve()
    resolved_hub = (
        spec_hub_dir.resolve()
        if spec_hub_dir is not None
        else discover_spec_hub_dir(resolved_ws)
    )
    manifest_path = (resolved_hub / "manifest.yaml") if resolved_hub else None
    if manifest_path is not None and manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        reports: list[RepoBaselineReport] = []
        for repo_meta in manifest.repositories:
            repo_dir = resolved_ws / repo_meta.name
            if not repo_dir.is_dir():
                continue
            reason = (
                f"{repo_meta.ownership}/{repo_meta.modification_policy}"
                if is_restricted_repo(repo_meta)
                else ""
            )
            reports.append(
                scan_repo_baseline(
                    repo_dir,
                    language=repo_meta.language,
                    restricted_reason=reason,
                    include_restricted=include_restricted,
                )
            )
        return reports

    if not resolved_ws.is_dir():
        return []
    return [
        scan_repo_baseline(child, include_restricted=include_restricted)
        for child in sorted(resolved_ws.iterdir())
        if child.is_dir() and not child.name.startswith(".")
    ]
