"""Motor de melhoria contínua orientado por sensores e RCAs de bugs (REQ-BL-02)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from harness_state.models import EscapeStage, LearningProposal
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)

HOTSPOT_BUG_THRESHOLD = 2

STAGE_PRIORITY_MAP: dict[EscapeStage, tuple[int, str, str]] = {
    EscapeStage.SENSOR_GAP: (
        1,
        "harness-state",
        "src/harness_state/sensors/",
    ),
    EscapeStage.LANGUAGE_PACK_GAP: (
        2,
        "harness-state",
        "src/harness_state/catalog/languages/python/",
    ),
    EscapeStage.SPEC_GAP: (
        3,
        "harness-spec-hub",
        "capabilities/",
    ),
    EscapeStage.TEST_GAP: (
        3,
        "harness-spec-hub",
        "capabilities/",
    ),
    EscapeStage.INFRA_ENV_GAP: (
        3,
        "agentic-flywheel",
        ".github/workflows/",
    ),
    EscapeStage.ROLE_PROMPT_GAP: (
        4,
        "harness-state",
        "src/harness_state/runtimes/roles.py",
    ),
}


def parse_escape_stage(raw_value: Any) -> EscapeStage | None:
    """Converte string bruta para `EscapeStage` ou `None` quando inválida."""
    if isinstance(raw_value, EscapeStage):
        return raw_value
    if not raw_value:
        return None
    try:
        return EscapeStage(str(raw_value).strip().lower())
    except ValueError:
        return None


def group_bug_events_by_escape_stage(
    bug_events: list[dict[str, Any]],
) -> dict[EscapeStage, list[dict[str, Any]]]:
    """Agrupa eventos de bugs por `EscapeStage`."""
    grouped: dict[EscapeStage, list[dict[str, Any]]] = {}
    for event in bug_events:
        stage = parse_escape_stage(event.get("escape_stage"))
        if stage is None:
            continue
        grouped.setdefault(stage, []).append(event)
    return grouped


def count_bugs_by_capability(bug_events: list[dict[str, Any]]) -> dict[str, int]:
    """Conta ocorrências de bugs por `primary_capability`."""
    counts: dict[str, int] = {}
    for event in bug_events:
        cap = str(event.get("primary_capability") or event.get("capability") or "").strip()
        if not cap:
            continue
        counts[cap] = counts.get(cap, 0) + 1
    return counts


def collect_sensor_proposals(
    sensor_events: list[dict[str, Any]],
) -> list[LearningProposal]:
    """Gera propostas de Prioridade 1 a partir de violações recorrentes de sensores."""
    proposals: list[LearningProposal] = []
    for event in sensor_events:
        violation = str(event.get("violation_type") or event.get("code") or "unknown")
        tool = str(event.get("tool") or "sensor")
        count = int(event.get("count") or 1)
        repo = str(event.get("target_repo") or "harness-state")
        proposals.append(
            LearningProposal(
                priority=1,
                escape_stage=EscapeStage.SENSOR_GAP,
                target_repo=repo,
                target_path="src/harness_state/sensors/",
                summary=(
                    f"Reforçar regra determinística para {violation} ({tool}) "
                    f"após {count} ocorrência(s)."
                ),
                evidence_count=count,
            )
        )
    return proposals


def collect_bug_stage_proposals(
    grouped: dict[EscapeStage, list[dict[str, Any]]],
) -> list[LearningProposal]:
    """Gera propostas pela Hierarquia de Prevenção (Prioridades 1 → 4)."""
    proposals: list[LearningProposal] = []
    for stage, events in grouped.items():
        priority, target_repo, target_path = STAGE_PRIORITY_MAP[stage]
        preventions = [
            str(item.get("proposed_prevention") or "").strip()
            for item in events
            if str(item.get("proposed_prevention") or "").strip()
        ]
        detail = preventions[0] if preventions else f"Tratar recorrência de {stage.value}."
        proposals.append(
            LearningProposal(
                priority=priority,
                escape_stage=stage,
                target_repo=target_repo,
                target_path=target_path,
                summary=f"[{stage.value}] {detail}",
                evidence_count=len(events),
            )
        )
    return proposals


def collect_hotspot_proposals(
    cap_counts: dict[str, int],
    threshold: int,
) -> list[LearningProposal]:
    """Gera propostas de Prioridade 3 marcando `capability_hotspot: true`."""
    proposals: list[LearningProposal] = []
    for cap_id, count in sorted(cap_counts.items()):
        if count < threshold:
            continue
        proposals.append(
            LearningProposal(
                priority=3,
                escape_stage=EscapeStage.SPEC_GAP,
                target_repo="harness-spec-hub",
                target_path=f"capabilities/{cap_id}/{cap_id}.md",
                summary=(
                    f"Marcar capability_hotspot: true em {cap_id} após {count} "
                    "bugs reincidentes na janela."
                ),
                evidence_count=count,
            )
        )
    return proposals


def synthesize_learning_proposals(
    sensor_events: list[dict[str, Any]],
    bug_events: list[dict[str, Any]],
) -> list[LearningProposal]:
    """Sintetiza propostas de melhoria contínua pela Hierarquia de Prevenção (1 → 4).

    Args:
        sensor_events: Eventos agregados de violações de sensores.
        bug_events: Eventos estruturados de RCAs/bugs encerrados.

    Returns:
        Lista ordenada por prioridade (1=sensor, 2=language_pack, 3=spec/hotspot, 4=role_brief).
    """
    proposals: list[LearningProposal] = []
    proposals.extend(collect_sensor_proposals(sensor_events))
    grouped_bugs = group_bug_events_by_escape_stage(bug_events)
    proposals.extend(collect_bug_stage_proposals(grouped_bugs))
    cap_counts = count_bugs_by_capability(bug_events)
    proposals.extend(collect_hotspot_proposals(cap_counts, HOTSPOT_BUG_THRESHOLD))
    proposals.sort(key=lambda item: (item.priority, -item.evidence_count, item.escape_stage.value))
    return proposals


def load_archived_bug_events(spec_hub_dir: Path, days: int = 7) -> list[dict[str, Any]]:
    """Carrega eventos estruturados de `changes/archive/BUG-*.md` dentro da janela."""
    archive_dir = spec_hub_dir / "changes" / "archive"
    if not archive_dir.is_dir():
        return []
    cutoff = datetime.now(UTC) - timedelta(days=days)
    events: list[dict[str, Any]] = []
    for bug_file in sorted(archive_dir.glob("BUG-*.md")):
        mtime = datetime.fromtimestamp(bug_file.stat().st_mtime, tz=UTC)
        if days > 0 and mtime < cutoff:
            continue
        frontmatter, _ = extract_yaml_frontmatter(bug_file.read_text(encoding="utf-8"))
        if not frontmatter:
            continue
        events.append(
            {
                "change_id": str(frontmatter.get("change_id") or bug_file.stem),
                "primary_capability": str(frontmatter.get("primary_capability") or ""),
                "escape_stage": str(frontmatter.get("escape_stage") or ""),
                "ishikawa_axis": str(frontmatter.get("ishikawa_axis") or ""),
                "root_cause_category": str(frontmatter.get("root_cause_category") or ""),
                "proposed_prevention": str(frontmatter.get("proposed_prevention") or ""),
            }
        )
    return events


def apply_hotspot_flag(spec_hub_dir: Path, capability_id: str) -> Path | None:
    """Atualiza `capability_hotspot: true` no frontmatter de `<cap>/<cap>.md`."""
    cap_file = spec_hub_dir / "capabilities" / capability_id / f"{capability_id}.md"
    if not cap_file.is_file():
        return None
    frontmatter, body = extract_yaml_frontmatter(cap_file.read_text(encoding="utf-8"))
    if not frontmatter:
        return None
    frontmatter["capability_hotspot"] = True
    cap_file.write_text(
        render_markdown_with_frontmatter(frontmatter, body),
        encoding="utf-8",
    )
    return cap_file


def format_learning_proposals_markdown(proposals: list[LearningProposal]) -> str:
    """Renderiza propostas de aprendizado contínuo em lista Markdown."""
    if not proposals:
        return "Nenhuma proposta de prevenção identificada na janela."
    lines = ["# Propostas de Melhoria Contínua"]
    for prop in proposals:
        lines.append(
            f"- **P{prop.priority}** (`{prop.escape_stage.value}`, "
            f"evidências={prop.evidence_count}) → `{prop.target_repo}:{prop.target_path}`: "
            f"{prop.summary}"
        )
    return "\n".join(lines)
