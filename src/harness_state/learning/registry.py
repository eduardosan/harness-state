"""Registro durável de aprendizados em `learnings/LRN-*.md` (REQ-BL-02)."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from harness_state.learner import (
    STAGE_PRIORITY_MAP,
    coerce_utc_timestamp,
    parse_escape_stage,
)
from harness_state.models import LearningRecord, LearningStatus
from harness_state.spec.lifecycle import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
    slugify,
)

LEARNING_ID_PATTERN = re.compile(r"LRN-(\d+)", re.IGNORECASE)


def normalize_learning_signature(signature: str) -> str:
    """Normaliza a assinatura de aprendizado para deduplicação determinística.

    Args:
        signature: Assinatura bruta (ex: `'  SENSOR_GAP:Missing_Check  '`).

    Returns:
        Assinatura em minúsculas, sem espaços redundantes e com separador `:` preservado.
    """
    cleaned = re.sub(r"\s+", " ", signature.strip().lower())
    parts = [re.sub(r"[\s]+", "_", part.strip()) for part in cleaned.split(":")]
    return ":".join(parts)


def normalize_string_list(raw_value: object) -> list[str]:
    """Converte valor de frontmatter ou iterável em lista deduplicada de strings."""
    if not isinstance(raw_value, list):
        return []
    result: list[str] = []
    for item in raw_value:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def union_ordered_strings(first: list[str], second: list[str]) -> list[str]:
    """Retorna a união deduplicada preservando ordem de inserção."""
    merged: list[str] = []
    for item in (*first, *second):
        cleaned = str(item).strip()
        if cleaned and cleaned not in merged:
            merged.append(cleaned)
    return merged


def parse_learning_status_value(raw_value: object) -> LearningStatus:
    """Converte valor de frontmatter em `LearningStatus`, com fallback `PROPOSED`."""
    cleaned = str(raw_value or LearningStatus.PROPOSED.value).strip().lower()
    valid_values = {item.value for item in LearningStatus}
    return (
        LearningStatus(cleaned) if cleaned in valid_values else LearningStatus.PROPOSED
    )


def frontmatter_str(
    frontmatter: Mapping[str, object],
    key: str,
    default: str = "",
) -> str:
    """Extrai string limpa de uma chave do frontmatter com fallback."""
    return str(frontmatter.get(key) or default).strip()


def frontmatter_int(
    frontmatter: Mapping[str, object],
    key: str,
    default: int,
) -> int:
    """Extrai inteiro seguro de uma chave do frontmatter com fallback."""
    raw_value = frontmatter.get(key)
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str) and raw_value.strip().isdigit():
        return int(raw_value.strip())
    return default


def resolve_fallback_learning_id(file_path: Path) -> str:
    """Extrai o identificador `LRN-XXX` completo do nome do arquivo quando ausente."""
    match = LEARNING_ID_PATTERN.search(file_path.stem)
    if match:
        return f"LRN-{match.group(1)}"
    return file_path.stem


def learning_record_from_markdown(file_path: Path) -> LearningRecord | None:
    """Desserializa um arquivo `LRN-*.md` em `LearningRecord`.

    Args:
        file_path: Caminho do arquivo Markdown no diretório `learnings/`.

    Returns:
        `LearningRecord` válido ou `None` quando o frontmatter estiver vazio.
    """
    frontmatter, body = extract_yaml_frontmatter(file_path.read_text(encoding="utf-8"))
    if not frontmatter:
        return None
    now = datetime.now(UTC)
    stage = parse_escape_stage(
        frontmatter.get("escape_stage"),
        default=next(iter(STAGE_PRIORITY_MAP)),
    )
    status = parse_learning_status_value(frontmatter.get("status"))
    default_priority, default_repo, default_path = STAGE_PRIORITY_MAP[stage]
    learning_id = frontmatter_str(
        frontmatter,
        "learning_id",
        resolve_fallback_learning_id(file_path),
    )
    created_at = coerce_utc_timestamp(frontmatter.get("created_at")) or now
    last_reinforced_at = (
        coerce_utc_timestamp(frontmatter.get("last_reinforced_at")) or created_at
    )
    summary = frontmatter_str(frontmatter, "summary", body.strip())
    return LearningRecord(
        learning_id=learning_id,
        title=frontmatter_str(frontmatter, "title"),
        status=status,
        signature=normalize_learning_signature(
            frontmatter_str(frontmatter, "signature")
        ),
        summary=summary,
        proposed_action=frontmatter_str(frontmatter, "proposed_action"),
        escape_stage=stage,
        priority=frontmatter_int(frontmatter, "priority", default_priority),
        target_repo=frontmatter_str(frontmatter, "target_repo", default_repo),
        target_path=frontmatter_str(frontmatter, "target_path", default_path),
        occurrences=frontmatter_int(frontmatter, "occurrences", 1),
        affected_components=normalize_string_list(
            frontmatter.get("affected_components")
        ),
        source_events=normalize_string_list(frontmatter.get("source_events")),
        created_at=created_at,
        last_reinforced_at=last_reinforced_at,
        model_provenance=frontmatter_str(frontmatter, "model_provenance"),
        discard_reason=frontmatter_str(frontmatter, "discard_reason"),
        linked_change_id=frontmatter_str(frontmatter, "linked_change_id"),
        slack_thread_ts=frontmatter_str(frontmatter, "slack_thread_ts"),
    )


def render_learning_markdown(record: LearningRecord) -> str:
    """Serializa um `LearningRecord` em Markdown com frontmatter YAML canônico.

    Args:
        record: Registro de aprendizado a serializar.

    Returns:
        Conteúdo completo do arquivo `LRN-*.md`.
    """
    normalized_sig = normalize_learning_signature(record.signature)
    frontmatter: dict[str, object] = {
        "type": "learning",
        "learning_id": record.learning_id,
        "title": record.title,
        "status": record.status.value,
        "signature": normalized_sig,
        "summary": record.summary,
        "proposed_action": record.proposed_action,
        "escape_stage": record.escape_stage.value,
        "priority": record.priority,
        "target_repo": record.target_repo,
        "target_path": record.target_path,
        "occurrences": record.occurrences,
        "affected_components": record.affected_components,
        "source_events": record.source_events,
        "created_at": record.created_at.astimezone(UTC).isoformat(),
        "last_reinforced_at": record.last_reinforced_at.astimezone(UTC).isoformat(),
        "model_provenance": record.model_provenance,
        "discard_reason": record.discard_reason,
        "linked_change_id": record.linked_change_id,
        "slack_thread_ts": record.slack_thread_ts,
    }
    heading = record.title or normalized_sig or record.learning_id
    components_md = (
        "\n".join(f"- `{comp}`" for comp in record.affected_components)
        or "- (não especificado)"
    )
    events_md = (
        "\n".join(f"- `{event}`" for event in record.source_events) or "- (nenhum)"
    )
    action_text = (
        record.proposed_action or record.summary or "(ação preventiva a definir)"
    )
    body = (
        f"# {record.learning_id}: {heading}\n\n"
        f"## Resumo\n\n{record.summary or heading}\n\n"
        f"## Ação Proposta\n\n{action_text}\n\n"
        f"## Componentes Afetados\n\n{components_md}\n\n"
        f"## Eventos de Origem\n\n{events_md}\n"
    )
    return render_markdown_with_frontmatter(frontmatter, body)


def load_learnings(spec_hub_dir: Path) -> list[LearningRecord]:
    """Carrega todos os registros de aprendizado em `<spec_hub_dir>/learnings/`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.

    Returns:
        Lista ordenada de `LearningRecord` encontrados.
    """
    learnings_dir = spec_hub_dir / "learnings"
    if not learnings_dir.is_dir():
        return []
    records: list[LearningRecord] = []
    for file_path in sorted(learnings_dir.glob("LRN-*.md")):
        parsed = learning_record_from_markdown(file_path)
        if parsed is not None:
            records.append(parsed)
    return records


def next_learning_id(spec_hub_dir: Path) -> str:
    """Calcula o próximo identificador sequencial `LRN-XXX`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.

    Returns:
        Identificador formatado (ex.: `'LRN-001'`, `'LRN-002'`).
    """
    learnings_dir = spec_hub_dir / "learnings"
    if not learnings_dir.is_dir():
        return "LRN-001"
    highest = 0
    for file_path in sorted(learnings_dir.glob("LRN-*.md")):
        match = LEARNING_ID_PATTERN.search(file_path.stem)
        if match:
            highest = max(highest, int(match.group(1)))
        parsed = learning_record_from_markdown(file_path)
        if parsed is not None:
            id_match = LEARNING_ID_PATTERN.search(parsed.learning_id)
            if id_match:
                highest = max(highest, int(id_match.group(1)))
    return f"LRN-{highest + 1:03d}"


def find_learning_by_signature(
    spec_hub_dir: Path,
    signature: str,
) -> tuple[Path, LearningRecord] | None:
    """Localiza um aprendizado existente pela `signature` normalizada.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.
        signature: Assinatura a procurar (normalizada antes da comparação).

    Returns:
        Tupla `(path, record)` ou `None` quando não existir.
    """
    learnings_dir = spec_hub_dir / "learnings"
    if not learnings_dir.is_dir():
        return None
    target_sig = normalize_learning_signature(signature)
    for file_path in sorted(learnings_dir.glob("LRN-*.md")):
        record = learning_record_from_markdown(file_path)
        if record is not None and record.signature == target_sig:
            return file_path, record
    return None


def find_learning_by_id(
    spec_hub_dir: Path,
    learning_id: str,
) -> tuple[Path, LearningRecord] | None:
    """Localiza um aprendizado existente pelo `learning_id`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.
        learning_id: Identificador do registro (ex.: `'LRN-001'`).

    Returns:
        Tupla `(path, record)` ou `None` quando não existir.
    """
    learnings_dir = spec_hub_dir / "learnings"
    if not learnings_dir.is_dir():
        return None
    target_id = learning_id.strip().upper()
    for file_path in sorted(learnings_dir.glob("LRN-*.md")):
        record = learning_record_from_markdown(file_path)
        if record is not None and record.learning_id.upper() == target_id:
            return file_path, record
    return None


def merge_reinforced_learning(
    existing: LearningRecord,
    incoming: LearningRecord,
) -> LearningRecord:
    """Combina um novo evento ao registro existente preservando histórico e descarte.

    Args:
        existing: Registro já persistido no Spec Hub.
        incoming: Novo registro candidato com a mesma `signature` normalizada.

    Returns:
        `LearningRecord` atualizado com ocorrências incrementadas e união de metadados.
    """
    preserved_status = (
        LearningStatus.DISCARDED
        if existing.status == LearningStatus.DISCARDED
        else existing.status
    )
    return existing.model_copy(
        update={
            "status": preserved_status,
            "occurrences": existing.occurrences + max(incoming.occurrences, 1),
            "affected_components": union_ordered_strings(
                existing.affected_components, incoming.affected_components
            ),
            "source_events": union_ordered_strings(
                existing.source_events, incoming.source_events
            ),
            "created_at": existing.created_at,
            "last_reinforced_at": max(
                existing.last_reinforced_at, incoming.last_reinforced_at
            ),
            "model_provenance": incoming.model_provenance or existing.model_provenance,
            "discard_reason": existing.discard_reason or incoming.discard_reason,
            "linked_change_id": existing.linked_change_id or incoming.linked_change_id,
            "slack_thread_ts": existing.slack_thread_ts or incoming.slack_thread_ts,
        }
    )


def upsert_learning(
    spec_hub_dir: Path,
    record: LearningRecord,
) -> tuple[Path, bool]:
    """Cria novo `learnings/LRN-*.md` ou reforça registro existente pela `signature`.

    Quando a assinatura normalizada já existe em `status == discarded`,
    incrementa ocorrências e une metadados preservando `status == discarded`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.
        record: Registro de aprendizado a inserir ou reforçar.

    Returns:
        Tupla `(path_do_arquivo, True_se_criado_False_se_reforcado)`.
    """
    learnings_dir = spec_hub_dir / "learnings"
    learnings_dir.mkdir(parents=True, exist_ok=True)
    normalized_sig = normalize_learning_signature(record.signature)
    existing = find_learning_by_signature(spec_hub_dir, normalized_sig)
    if existing is not None:
        existing_path, existing_record = existing
        merged = merge_reinforced_learning(existing_record, record)
        existing_path.write_text(render_learning_markdown(merged), encoding="utf-8")
        return existing_path, False

    default_priority, default_repo, default_path = STAGE_PRIORITY_MAP[
        record.escape_stage
    ]
    new_record = record.model_copy(
        update={
            "signature": normalized_sig,
            "priority": record.priority or default_priority,
            "target_repo": record.target_repo or default_repo,
            "target_path": record.target_path or default_path,
        }
    )
    slug = slugify(new_record.title or normalized_sig.replace(":", "-") or "learning")
    file_path = learnings_dir / f"{new_record.learning_id}-{slug}.md"
    file_path.write_text(render_learning_markdown(new_record), encoding="utf-8")
    return file_path, True


def set_learning_status(
    spec_hub_dir: Path,
    learning_id: str,
    status: LearningStatus,
    *,
    discard_reason: str | None = None,
    linked_change_id: str | None = None,
    slack_thread_ts: str | None = None,
) -> tuple[Path, LearningRecord]:
    """Atualiza status e metadados de ciclo de vida de um `LRN-XXX`.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.
        learning_id: Identificador do registro (ex.: `'LRN-001'`).
        status: Novo estado em `LearningStatus`.
        discard_reason: Motivo opcional quando descartado.
        linked_change_id: ID opcional da `CHG-XXX` vinculada ao aprovar.
        slack_thread_ts: Timestamp opcional da thread no Slack.

    Returns:
        Tupla `(path_do_arquivo, registro_atualizado)`.

    Raises:
        FileNotFoundError: Quando `learning_id` não existir em `learnings/`.
    """
    found = find_learning_by_id(spec_hub_dir, learning_id)
    if found is None:
        raise FileNotFoundError(f"Aprendizado não encontrado: {learning_id}")
    file_path, record = found
    updates: dict[str, object] = {"status": status}
    if discard_reason is not None:
        updates["discard_reason"] = discard_reason
    if linked_change_id is not None:
        updates["linked_change_id"] = linked_change_id
    if slack_thread_ts is not None:
        updates["slack_thread_ts"] = slack_thread_ts
    updated = record.model_copy(update=updates)
    file_path.write_text(render_learning_markdown(updated), encoding="utf-8")
    return file_path, updated
