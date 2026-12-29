"""Motor de melhoria contínua orientado por sensores e RCAs de bugs (REQ-BL-02)."""

import json
import os
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from harness_state.capabilities import build_catalog, generate_obsidian_base
from harness_state.config import get_active_config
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


def classify_modularity_event(event: dict[str, Any]) -> tuple[int, EscapeStage, str] | None:
    """Classifica eventos do ``MODULARITY_REVIEWER`` em P2 (Language Pack) ou P4 (Role Prompt)."""
    tool = str(event.get("tool") or "").strip().lower()
    violation = str(event.get("violation_type") or event.get("code") or "").strip().upper()
    is_modularity = tool == "modularity_reviewer" or violation.startswith(
        ("MOD_", "PARNAS", "OUSTERHOUT", "CONNASCENCE", "LCOM4", "DIVERGENT_CHANGE")
    )
    if not is_modularity:
        return None
    raw_stage = str(event.get("escape_stage") or "").strip().lower()
    if raw_stage == EscapeStage.ROLE_PROMPT_GAP.value:
        return 4, EscapeStage.ROLE_PROMPT_GAP, "src/harness_state/runtimes/roles.py"
    lang = str(event.get("language") or "python").strip().lower() or "python"
    return 2, EscapeStage.LANGUAGE_PACK_GAP, f"src/harness_state/catalog/languages/{lang}/"


def collect_sensor_proposals(
    sensor_events: list[dict[str, Any]],
) -> list[LearningProposal]:
    """Gera propostas a partir de violações recorrentes de sensores e modularidade."""
    proposals: list[LearningProposal] = []
    for event in sensor_events:
        violation = str(event.get("violation_type") or event.get("code") or "unknown")
        tool = str(event.get("tool") or "sensor")
        count = int(event.get("count") or 1)
        repo = str(event.get("target_repo") or "harness-state")
        mod_class = classify_modularity_event(event)
        if mod_class is not None:
            priority, stage, target_path = mod_class
            proposals.append(
                LearningProposal(
                    priority=priority,
                    escape_stage=stage,
                    target_repo=repo,
                    target_path=target_path,
                    summary=(
                        f"Reforçar regra preventiva de modularidade para {violation} "
                        f"({tool}) após {count} ocorrência(s)."
                    ),
                    evidence_count=count,
                )
            )
            continue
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


def parse_es_sensor_aggregations(raw_response: dict[str, Any]) -> list[dict[str, Any]]:
    """Converte resposta de agregação do Elasticsearch em eventos de sensores."""
    buckets = (
        raw_response.get("aggregations", {})
        .get("by_violation", {})
        .get("buckets", [])
    )
    events: list[dict[str, Any]] = []
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        tool_buckets = bucket.get("by_tool", {}).get("buckets", [])
        repo_buckets = bucket.get("by_repo", {}).get("buckets", [])
        tool_name = str(tool_buckets[0].get("key", "sensor")) if tool_buckets else "sensor"
        target_repo = (
            str(repo_buckets[0].get("key", "harness-state"))
            if repo_buckets
            else "harness-state"
        )
        events.append(
            {
                "violation_type": str(bucket.get("key") or "unknown"),
                "tool": tool_name,
                "count": int(bucket.get("doc_count") or 1),
                "target_repo": target_repo,
            }
        )
    return events


def fetch_es_sensor_events(
    es_url: str = "",
    token: str | None = None,
    days: int = 7,
    index_name: str = "",
) -> list[dict[str, Any]]:
    """Consulta violações agregadas de sensores no Elasticsearch (12-Factor).

    Args:
        es_url: URL base opcional do Elasticsearch.
        token: Bearer token opcional (default: env `ES_TOKEN`).
        days: Janela temporal em dias.
        index_name: Nome do índice (default: `harness-sensor-telemetry`).

    Returns:
        Lista de eventos `{violation_type, tool, count, target_repo}` ou `[]`
        quando não configurado ou inacessível.
    """
    if es_url:
        target_es = es_url
        target_index = index_name or os.environ.get("ES_INDEX", "") or "harness-sensor-telemetry"
    else:
        cfg = get_active_config()
        target_es = (
            os.environ.get("ES_URL", "")
            or cfg.elasticsearch.external_url
            or cfg.elasticsearch.internal_url
        )
        target_index = (
            index_name
            or os.environ.get("ES_INDEX", "")
            or cfg.elasticsearch.index
            or "harness-sensor-telemetry"
        )
    if not target_es:
        return []
    query_body = {
        "size": 0,
        "query": {
            "bool": {
                "must": [
                    {
                        "range": {
                            "@timestamp": {
                                "gte": f"now-{days}d/d",
                                "lte": "now",
                            }
                        }
                    },
                    {"terms": {"status.keyword": ["FAILURE", "FAILED", "REJECTED"]}},
                ]
            }
        },
        "aggs": {
            "by_violation": {
                "terms": {"field": "primary_violation_type.keyword", "size": 10},
                "aggs": {
                    "by_tool": {"terms": {"field": "sensor_tool.keyword", "size": 3}},
                    "by_repo": {"terms": {"field": "repository.keyword", "size": 5}},
                },
            }
        },
    }
    request = urllib.request.Request(
        f"{target_es.rstrip('/')}/{target_index}/_search",
        data=json.dumps(query_body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    resolved_token = token if token is not None else os.environ.get("ES_TOKEN", "")
    if resolved_token:
        request.add_header("Authorization", f"Bearer {resolved_token}")

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw_payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError):
        return []
    if not isinstance(raw_payload, dict):
        return []
    return parse_es_sensor_aggregations(raw_payload)


def apply_hotspot_proposals(
    spec_hub_dir: Path,
    proposals: list[LearningProposal],
) -> list[Path]:
    """Aplica flags `capability_hotspot: true` e regenera `catalog.yaml` + `Dashboard.base`."""
    updated: list[Path] = []
    for proposal in proposals:
        if "capability_hotspot: true" not in proposal.summary:
            continue
        parts = Path(proposal.target_path).parts
        if len(parts) < 2:
            continue
        capability_id = parts[1]
        cap_file = apply_hotspot_flag(spec_hub_dir, capability_id)
        if cap_file is not None and cap_file not in updated:
            updated.append(cap_file)

    if updated:
        build_catalog(spec_hub_dir, write_file=True)
        updated.append(spec_hub_dir / "catalog.yaml")
        updated.append(generate_obsidian_base(spec_hub_dir))
    return updated


def group_proposals_by_target_repo(
    proposals: list[LearningProposal],
) -> dict[str, list[LearningProposal]]:
    """Agrupa propostas de melhoria contínua pelo repositório alvo do PR HITL."""
    grouped: dict[str, list[LearningProposal]] = {}
    for proposal in proposals:
        repo_key = proposal.target_repo.strip() or "harness-state"
        grouped.setdefault(repo_key, []).append(proposal)
    return grouped


def write_routed_learning_reports(
    proposals: list[LearningProposal],
    out_dir: Path,
) -> dict[str, Path]:
    """Grava relatórios Markdown e JSON separados por repositório alvo."""
    out_dir.mkdir(parents=True, exist_ok=True)
    grouped = group_proposals_by_target_repo(proposals)
    written: dict[str, Path] = {}
    for repo_key, items in sorted(grouped.items()):
        safe_name = repo_key.replace("/", "_")
        report_path = out_dir / f"{safe_name}.md"
        report_path.write_text(
            format_learning_proposals_markdown(items) + "\n",
            encoding="utf-8",
        )
        json_path = out_dir / f"{safe_name}.json"
        json_path.write_text(
            json.dumps(
                [item.model_dump(mode="json") for item in items],
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        written[repo_key] = report_path
    return written
