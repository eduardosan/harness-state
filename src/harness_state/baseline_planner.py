"""Planejador de ondas e gerador de `ChangeProposal` para baseline (REQ-QG-06)."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from harness_state.baseline_scanner import (
    RepoBaselineReport,
    scan_workspace_baselines,
)
from harness_state.capabilities import load_manifest
from harness_state.spec.proposals import get_next_change_id

__all__ = [
    "BaselinePlanResult",
    "BaselineWaveBatch",
    "create_baseline_change_proposal",
    "partition_repo_baseline_batches",
    "render_baseline_change_markdown",
]


@dataclass(slots=True)
class BaselineWaveBatch:
    """Lote pequeno de arquivos de um repositório para uma onda de baseline."""

    wave: int
    repo_name: str
    repo_slug: str
    language: str
    files: list[str] = field(default_factory=list)
    depends_on: list[int] = field(default_factory=list)
    focus: str = "language-harness-and-modularity"

    def __repr__(self) -> str:
        """Representação concisa da onda planejada."""
        return (
            f"BaselineWaveBatch(wave={self.wave}, repo={self.repo_name!r}, "
            f"files={len(self.files)})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Serializa o lote para saída JSON."""
        return {
            "wave": self.wave,
            "repo_name": self.repo_name,
            "repo_slug": self.repo_slug,
            "language": self.language,
            "files": list(self.files),
            "depends_on": list(self.depends_on),
            "focus": self.focus,
        }


@dataclass(slots=True)
class BaselinePlanResult:
    """Resultado da geração de um plano de baseline (`CHG-XXX`)."""

    change_id: str
    change_path: Path | None
    batches: list[BaselineWaveBatch] = field(default_factory=list)
    skipped_repos: list[str] = field(default_factory=list)
    reports: list[RepoBaselineReport] = field(default_factory=list)

    def __repr__(self) -> str:
        """Representação concisa do plano de baseline."""
        return (
            f"BaselinePlanResult(change_id={self.change_id!r}, "
            f"batches={len(self.batches)})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resultado do plano para saída JSON."""
        return {
            "change_id": self.change_id,
            "change_path": str(self.change_path) if self.change_path else "",
            "batches": [batch.to_dict() for batch in self.batches],
            "skipped_repos": list(self.skipped_repos),
            "pending_repos": [
                rep.repo_name for rep in self.reports if rep.status == "pending"
            ],
        }


def partition_repo_baseline_batches(
    report: RepoBaselineReport,
    repo_slug: str,
    batch_size: int = 3,
    start_wave: int = 1,
) -> list[BaselineWaveBatch]:
    """Particiona arquivos pendentes de um repositório em ondas sequenciais coesas."""
    safe_size = max(1, batch_size)
    cycle_members = {member for cyc in report.modularity_cycles for member in cyc}
    ordered_files = sorted(
        report.pending_files,
        key=lambda rel: (0 if any(m in rel for m in cycle_members) else 1, rel),
    )

    if not ordered_files:
        return [
            BaselineWaveBatch(
                wave=start_wave,
                repo_name=report.repo_name,
                repo_slug=repo_slug,
                language=report.language,
                files=[],
                depends_on=[],
                focus="certify-baseline-marker",
            )
        ]

    batches: list[BaselineWaveBatch] = []
    for offset in range(0, len(ordered_files), safe_size):
        wave_num = start_wave + len(batches)
        deps = [wave_num - 1] if batches else []
        batches.append(
            BaselineWaveBatch(
                wave=wave_num,
                repo_name=report.repo_name,
                repo_slug=repo_slug,
                language=report.language,
                files=ordered_files[offset : offset + safe_size],
                depends_on=deps,
                focus="modularity-and-language-pack",
            )
        )
    return batches


def render_baseline_change_markdown(
    change_id: str,
    batches: list[BaselineWaveBatch],
    skipped_repos: list[str],
) -> str:
    """Renderiza o Markdown completo de um `ChangeProposal` de baseline (`prompts: []`)."""
    execution_waves = [
        {
            "wave": batch.wave,
            "phase": 1,
            "capability": "quality-gates",
            "repo": batch.repo_slug,
            "requirements": ["REQ-QG-06"],
            "depends_on": batch.depends_on,
            "release_gate": False,
            "required_release": None,
            "status": "PENDING",
        }
        for batch in batches
    ]
    frontmatter = {
        "type": "change",
        "change_id": change_id,
        "change_type": "feature",
        "status": "DRAFT",
        "primary_capability": "quality-gates",
        "affected_capabilities": [
            {
                "capability": "[[quality-gates]]",
                "role": "upstream-contract",
                "requirements": ["[[REQ-QG-06]]"],
            }
        ],
        "prompts": [],
        "execution_waves": execution_waves,
        "tags": ["change", "baseline", "modularity", "language-pack"],
    }
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    lines = [
        "---",
        fm_yaml,
        "---",
        "",
        f"# {change_id}: Baseline Inicial de Modularização e Harness da Linguagem",
        "",
        "## 1. Objetivo",
        "",
        "Executar a passagem inicial de modularização e Language Pack em lotes pequenos,",
        "preservando fachadas/contratos e gravando `.harness/baseline.json` ao concluir cada repo.",
        "",
        "## 2. Ondas Planejadas",
        "",
    ]
    for batch in batches:
        file_list = (
            ", ".join(f"`{item}`" for item in batch.files)
            if batch.files
            else "*(nenhum arquivo pendente — apenas certificar marcador)*"
        )
        lines.append(
            f"- **Wave {batch.wave}** (`{batch.repo_slug}`, `{batch.language}`): {file_list}"
        )
    if skipped_repos:
        lines.extend(
            [
                "",
                "## Repositórios Ignorados",
                "",
                *[f"- `{name}`" for name in skipped_repos],
            ]
        )
    lines.extend(
        [
            "",
            "## §3.5. Governança de Prompts (Langfuse SSOT)",
            "",
            (
                "`prompts: []` — Mudança estrutural de modularização e conformidade de linguagem; "
                "nenhum prompt gerenciado no Langfuse é alterado."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def build_repo_slug_map(spec_hub_dir: Path) -> dict[str, str]:
    """Mapeia `name -> repo_slug` a partir de `manifest.yaml`."""
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return {}
    manifest = load_manifest(manifest_path)
    return {item.name: (item.repo or item.name) for item in manifest.repositories}


def create_baseline_change_proposal(
    spec_hub_dir: Path,
    workspace_root: Path,
    *,
    repo_filter: str | None = None,
    batch_size: int = 3,
    include_restricted: bool = False,
    write_file: bool = True,
) -> BaselinePlanResult:
    """Gera um `ChangeProposal` (`CHG-XXX`) em `changes/active/` para repos pendentes."""
    resolved_hub = spec_hub_dir.resolve()
    resolved_ws = workspace_root.resolve()
    reports = scan_workspace_baselines(
        resolved_ws,
        spec_hub_dir=resolved_hub,
        include_restricted=include_restricted,
    )
    slug_map = build_repo_slug_map(resolved_hub)

    pending_reports = [
        rep
        for rep in reports
        if rep.status == "pending"
        and (repo_filter is None or rep.repo_name == repo_filter)
    ]
    skipped = [
        f"{rep.repo_name} ({rep.status})"
        for rep in reports
        if rep.status in ("skipped_restricted", "not_applicable")
    ]

    batches: list[BaselineWaveBatch] = []
    next_wave = 1
    for rep in pending_reports:
        repo_slug = slug_map.get(rep.repo_name, rep.repo_name)
        repo_batches = partition_repo_baseline_batches(
            rep,
            repo_slug=repo_slug,
            batch_size=batch_size,
            start_wave=next_wave,
        )
        batches.extend(repo_batches)
        next_wave += len(repo_batches)

    if not batches:
        return BaselinePlanResult(
            change_id="",
            change_path=None,
            batches=[],
            skipped_repos=skipped,
            reports=reports,
        )

    change_id = get_next_change_id(resolved_hub, change_type="feature")
    change_path: Path | None = None
    if write_file:
        active_dir = resolved_hub / "changes" / "active"
        active_dir.mkdir(parents=True, exist_ok=True)
        change_path = active_dir / f"{change_id}-project-baseline.md"
        markdown = render_baseline_change_markdown(change_id, batches, skipped)
        change_path.write_text(markdown, encoding="utf-8")

    return BaselinePlanResult(
        change_id=change_id,
        change_path=change_path,
        batches=batches,
        skipped_repos=skipped,
        reports=reports,
    )
