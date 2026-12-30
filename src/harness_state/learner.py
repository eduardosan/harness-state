"""Motor de melhoria contínua orientado por sensores e RCAs de bugs (REQ-BL-02)."""

import json
import os
import sys
import urllib.error
import urllib.request
import warnings
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, overload

import yaml

from harness_state.capabilities import build_catalog, generate_obsidian_base
from harness_state.config import get_active_config
from harness_state.models import EscapeStage, LearningProposal
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)

DEFAULT_LEARNER_EPOCH = "2026-12-30T00:00:00Z"
HOTSPOT_BUG_THRESHOLD = 2


class LearnerTelemetryUnavailableError(RuntimeError):
    """Levantada quando o Elasticsearch está configurado mas falha na consulta."""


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


@overload
def parse_escape_stage(
    raw_value: object,
    *,
    default: EscapeStage,
) -> EscapeStage: ...


@overload
def parse_escape_stage(
    raw_value: object,
    *,
    default: None = None,
) -> EscapeStage | None: ...


def parse_escape_stage(
    raw_value: object,
    *,
    default: EscapeStage | None = None,
) -> EscapeStage | None:
    """Converte valor bruto para `EscapeStage` ou `default` quando ausente/inválido."""
    if isinstance(raw_value, EscapeStage):
        return raw_value
    if not raw_value:
        return default
    try:
        return EscapeStage(str(raw_value).strip().lower())
    except ValueError:
        return default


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
        cap = str(
            event.get("primary_capability") or event.get("capability") or ""
        ).strip()
        if not cap:
            continue
        counts[cap] = counts.get(cap, 0) + 1
    return counts


def classify_modularity_event(
    event: dict[str, Any],
) -> tuple[int, EscapeStage, str] | None:
    """Classifica eventos do ``MODULARITY_REVIEWER`` em P2 (Language Pack) ou P4 (Role Prompt)."""
    tool = str(event.get("tool") or "").strip().lower()
    violation = (
        str(event.get("violation_type") or event.get("code") or "").strip().upper()
    )
    is_modularity = tool == "modularity_reviewer" or violation.startswith(
        ("MOD_", "PARNAS", "OUSTERHOUT", "CONNASCENCE", "LCOM4", "DIVERGENT_CHANGE")
    )
    if not is_modularity:
        return None
    raw_stage = str(event.get("escape_stage") or "").strip().lower()
    if raw_stage == EscapeStage.ROLE_PROMPT_GAP.value:
        return 4, EscapeStage.ROLE_PROMPT_GAP, "src/harness_state/runtimes/roles.py"
    lang = str(event.get("language") or "python").strip().lower() or "python"
    return (
        2,
        EscapeStage.LANGUAGE_PACK_GAP,
        f"src/harness_state/catalog/languages/{lang}/",
    )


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
        detail = (
            preventions[0] if preventions else f"Tratar recorrência de {stage.value}."
        )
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
    proposals.sort(
        key=lambda item: (item.priority, -item.evidence_count, item.escape_stage.value)
    )
    return proposals


def resolve_learner_epoch(environ: Mapping[str, str] | None = None) -> datetime:
    """Resolve o timestamp UTC mínimo (`LEARNER_EPOCH`) considerado pelo Learner v2.

    Args:
        environ: Mapa opcional de variáveis de ambiente (default: `os.environ`).

    Returns:
        `datetime` timezone-aware em UTC representando o epoch ativo.
    """
    env_map = environ if environ is not None else os.environ
    raw_epoch = env_map.get("LEARNER_EPOCH", "").strip() or DEFAULT_LEARNER_EPOCH
    normalized = f"{raw_epoch[:-1]}+00:00" if raw_epoch.endswith("Z") else raw_epoch
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def coerce_utc_timestamp(raw_value: Any) -> datetime | None:
    """Converte `datetime` ou string ISO 8601 para `datetime` UTC, ou `None`."""
    if isinstance(raw_value, datetime):
        return (
            raw_value.astimezone(UTC)
            if raw_value.tzinfo is not None
            else raw_value.replace(tzinfo=UTC)
        )
    text = str(raw_value).strip()
    if not text:
        return None
    normalized = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return (
        parsed.astimezone(UTC)
        if parsed.tzinfo is not None
        else parsed.replace(tzinfo=UTC)
    )


def parse_frontmatter_timestamp(frontmatter: dict[str, Any]) -> datetime | None:
    """Extrai timestamp UTC de `finished_at`, `closed_at` ou `updated_at`."""
    for field_name in ("finished_at", "closed_at", "updated_at"):
        raw_value = frontmatter.get(field_name)
        if not raw_value:
            continue
        parsed = coerce_utc_timestamp(raw_value)
        if parsed is not None:
            return parsed
    return None


def compute_learner_window_start(
    days: int,
    environ: Mapping[str, str] | None = None,
) -> datetime:
    """Calcula o início efetivo da janela temporal respeitando `LEARNER_EPOCH`."""
    epoch = resolve_learner_epoch(environ)
    if days <= 0:
        return epoch
    rolling_cutoff = datetime.now(UTC) - timedelta(days=days)
    return max(rolling_cutoff, epoch)


def extract_bug_event_from_file(
    bug_file: Path,
    *,
    include_summary: bool = False,
) -> dict[str, str]:
    """Extrai campos estruturados de um arquivo `BUG-*.md`.

    Args:
        bug_file: Caminho do arquivo `BUG-*.md` (ativo ou arquivado).
        include_summary: Quando True, inclui trecho do corpo Markdown em `summary`.

    Returns:
        Dicionário de strings com os metadados principais do bug.

    Raises:
        FileNotFoundError: Quando `bug_file` não existir.
    """
    if not bug_file.is_file():
        raise FileNotFoundError(f"Arquivo de bug não encontrado: {bug_file}")
    frontmatter, body = extract_yaml_frontmatter(bug_file.read_text(encoding="utf-8"))
    event: dict[str, str] = {
        "change_id": str(frontmatter.get("change_id") or bug_file.stem),
        "primary_capability": str(frontmatter.get("primary_capability") or ""),
        "escape_stage": str(frontmatter.get("escape_stage") or ""),
        "ishikawa_axis": str(frontmatter.get("ishikawa_axis") or ""),
        "root_cause_category": str(frontmatter.get("root_cause_category") or ""),
        "proposed_prevention": str(frontmatter.get("proposed_prevention") or ""),
    }
    if include_summary:
        event["summary"] = body.strip()[:800]
    return event


def load_archived_bug_events(
    spec_hub_dir: Path,
    days: int = 7,
    environ: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Carrega eventos de `changes/archive/BUG-*.md` filtrados por data do frontmatter.

    Usa exclusivamente `finished_at`, `closed_at` ou `updated_at` (nunca `mtime`),
    ignorando registros sem data ou anteriores a `max(now - days, LEARNER_EPOCH)`.
    """
    archive_dir = spec_hub_dir / "changes" / "archive"
    if not archive_dir.is_dir():
        return []
    window_start = compute_learner_window_start(days=days, environ=environ)
    events: list[dict[str, Any]] = []
    for bug_file in sorted(archive_dir.glob("BUG-*.md")):
        frontmatter, _ = extract_yaml_frontmatter(bug_file.read_text(encoding="utf-8"))
        if not frontmatter:
            continue
        event_ts = parse_frontmatter_timestamp(frontmatter)
        if event_ts is None or event_ts < window_start:
            continue
        event: dict[str, Any] = dict(extract_bug_event_from_file(bug_file))
        event["finished_at"] = event_ts.isoformat()
        events.append(event)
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
        raw_response.get("aggregations", {}).get("by_violation", {}).get("buckets", [])
    )
    events: list[dict[str, Any]] = []
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        tool_buckets = bucket.get("by_tool", {}).get("buckets", [])
        repo_buckets = bucket.get("by_repo", {}).get("buckets", [])
        tool_name = (
            str(tool_buckets[0].get("key", "sensor")) if tool_buckets else "sensor"
        )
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


def resolve_es_target(
    es_url: str,
    index_name: str,
    env_map: Mapping[str, str],
) -> tuple[str, str]:
    """Resolve URL base e índice alvo do Elasticsearch a partir de args/env/config."""
    if es_url:
        target_index = (
            index_name or env_map.get("ES_INDEX", "") or "harness-sensor-telemetry"
        )
        return es_url, target_index
    cfg = get_active_config()
    target_es = (
        env_map.get("ES_URL", "")
        or cfg.elasticsearch.external_url
        or cfg.elasticsearch.internal_url
    )
    target_index = (
        index_name
        or env_map.get("ES_INDEX", "")
        or cfg.elasticsearch.index
        or "harness-sensor-telemetry"
    )
    return target_es, target_index


def add_repo_scope_entries(scope: set[str], raw_name: object, raw_repo: object) -> None:
    """Adiciona `name`, `repo` completo e sufixo após `/` em lowercase ao conjunto."""
    if isinstance(raw_name, str) and raw_name.strip():
        scope.add(raw_name.strip().lower())
    if isinstance(raw_repo, str) and raw_repo.strip():
        cleaned_repo = raw_repo.strip().lower()
        scope.add(cleaned_repo)
        if "/" in cleaned_repo:
            suffix = cleaned_repo.rsplit("/", 1)[-1].strip()
            if suffix:
                scope.add(suffix)


def load_hub_repository_scope(spec_hub_dir: Path) -> set[str]:
    """Carrega o conjunto de repositórios permitidos declarados em `manifest.yaml`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.

    Returns:
        Conjunto lowercase contendo `name`, `repo` completo e sufixo após `/`
        de cada entrada em `repositories`, ou `set()` quando ausente/inválido.
    """
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return set()
    try:
        parsed: object = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return set()
    if not isinstance(parsed, dict):
        return set()
    repositories = parsed.get("repositories")
    if not isinstance(repositories, list):
        return set()
    scope: set[str] = set()
    for entry in repositories:
        if isinstance(entry, dict):
            add_repo_scope_entries(scope, entry.get("name"), entry.get("repo"))
    return scope


def is_repo_in_scope(repo_name: str, allowed_repos: Collection[str]) -> bool:
    """Verifica se `repo_name` pertence ao escopo permitido do Spec Hub.

    Args:
        repo_name: Nome curto ou slug `owner/repo` a verificar.
        allowed_repos: Coleção de identificadores permitidos (vazia = sem restrição).

    Returns:
        True quando `allowed_repos` está vazia ou `repo_name` (ou seu sufixo)
        corresponde em lowercase a uma entrada permitida.
    """
    normalized_allowed = {
        item.strip().lower() for item in allowed_repos if item.strip()
    }
    if not normalized_allowed:
        return True
    cleaned = repo_name.strip().lower()
    if cleaned in normalized_allowed:
        return True
    if "/" in cleaned:
        suffix = cleaned.rsplit("/", 1)[-1].strip()
        return suffix in normalized_allowed
    return False


def filter_sensor_events_by_scope(
    sensor_events: list[dict[str, Any]],
    allowed_repos: Collection[str],
) -> list[dict[str, Any]]:
    """Filtra eventos de sensores mantendo apenas os do escopo do Spec Hub."""
    if not allowed_repos:
        return sensor_events
    return [
        event
        for event in sensor_events
        if is_repo_in_scope(str(event.get("target_repo") or ""), allowed_repos)
    ]


def fetch_es_sensor_events(
    es_url: str = "",
    token: str | None = None,
    days: int = 7,
    index_name: str = "",
    environ: Mapping[str, str] | None = None,
    allowed_repos: Collection[str] | None = None,
) -> list[dict[str, Any]]:
    """Consulta violações agregadas de sensores no Elasticsearch (12-Factor).

    Args:
        es_url: URL base opcional do Elasticsearch.
        token: Bearer token opcional (default: env `ES_TOKEN`).
        days: Janela temporal em dias (limitada por `LEARNER_EPOCH`).
        index_name: Nome do índice (default: `harness-sensor-telemetry`).
        environ: Mapa opcional de variáveis de ambiente.
        allowed_repos: Escopo opcional de repositórios permitidos no Spec Hub.

    Returns:
        Lista de eventos `{violation_type, tool, count, target_repo}` ou `[]`
        quando o Elasticsearch não está configurado (com aviso explícito em stderr).

    Raises:
        LearnerTelemetryUnavailableError: Quando o ES está configurado e falha.
    """
    env_map = environ if environ is not None else os.environ
    target_es, target_index = resolve_es_target(es_url, index_name, env_map)
    if not target_es:
        sys.stderr.write(
            "Aviso: Elasticsearch não configurado para o Learner; "
            "telemetria de sensores ignorada.\n"
        )
        return []

    window_start = compute_learner_window_start(days=days, environ=env_map)
    must_clauses: list[dict[str, Any]] = [
        {
            "range": {
                "@timestamp": {
                    "gte": window_start.isoformat(),
                    "lte": "now",
                }
            }
        },
        {"terms": {"status.keyword": ["FAILURE", "FAILED", "REJECTED"]}},
    ]
    sorted_allowed = (
        sorted({item.strip().lower() for item in allowed_repos if item.strip()})
        if allowed_repos
        else []
    )
    if sorted_allowed:
        must_clauses.append({"terms": {"repository.keyword": sorted_allowed}})

    query_body = {
        "size": 0,
        "query": {"bool": {"must": must_clauses}},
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
    resolved_token = token if token is not None else env_map.get("ES_TOKEN", "")
    if resolved_token:
        request.add_header("Authorization", f"Bearer {resolved_token}")

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw_payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
        raise LearnerTelemetryUnavailableError(
            f"Falha ao consultar telemetria do Elasticsearch ({target_es}): {exc}"
        ) from exc
    if not isinstance(raw_payload, dict):
        return []
    events = parse_es_sensor_aggregations(raw_payload)
    if sorted_allowed:
        return filter_sensor_events_by_scope(events, sorted_allowed)
    return events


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
    """Agrupa propostas de melhoria contínua pelo repositório alvo do PR HITL.

    Deprecated:
        Mantido apenas por compatibilidade retroativa (CHG-017). Prefira o
        fluxo de registros duráveis em `harness_state.learning`.
    """
    warnings.warn(
        "group_proposals_by_target_repo está depreciado (CHG-017); "
        "prefira os registros duráveis em harness_state.learning.",
        DeprecationWarning,
        stacklevel=2,
    )
    grouped: dict[str, list[LearningProposal]] = {}
    for proposal in proposals:
        repo_key = proposal.target_repo.strip() or "harness-state"
        grouped.setdefault(repo_key, []).append(proposal)
    return grouped


def write_routed_learning_reports(
    proposals: list[LearningProposal],
    out_dir: Path,
) -> dict[str, Path]:
    """Grava relatórios Markdown e JSON separados por repositório alvo.

    Deprecated:
        Mantido apenas por compatibilidade retroativa (CHG-017). Prefira
        `harness learn synthesize --write-learnings`.
    """
    warnings.warn(
        "write_routed_learning_reports está depreciado (CHG-017); "
        "prefira 'harness learn synthesize --write-learnings'.",
        DeprecationWarning,
        stacklevel=2,
    )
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
