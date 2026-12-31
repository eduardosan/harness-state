"""Serviços compartilhados entre CLI e MCP para o ciclo de vida do Learner v2."""

import json
import sys
from collections.abc import Collection
from pathlib import Path

from harness_state.learner import (
    apply_hotspot_proposals,
    extract_bug_event_from_file,
    fetch_es_sensor_events,
    filter_sensor_events_by_scope,
    is_repo_in_scope,
    load_archived_bug_events,
    load_hub_repository_scope,
    synthesize_learning_proposals,
)
from harness_state.learning import agent as learning_agent
from harness_state.learning.registry import (
    find_learning_by_id,
    find_learning_by_signature,
    load_learnings,
    merge_reinforced_learning,
    next_learning_id,
    normalize_learning_signature,
    set_learning_status,
    upsert_learning,
)
from harness_state.models import LearningRecord, LearningStatus
from harness_state.runtimes.llm_tiers import LLMTierSpec
from harness_state.spec.lifecycle import (
    create_change_proposal,
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)


def resolve_bug_file_reference(bug_ref: str, spec_hub_dir: Path) -> Path:
    """Resolve um caminho direto ou identificador exato de bug no Spec Hub.

    Args:
        bug_ref: Caminho do arquivo `BUG-*.md` ou ID exato (`BUG-001`).
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        `Path` existente do arquivo do bug.

    Raises:
        FileNotFoundError: Quando nenhum arquivo correspondente é encontrado.
    """
    candidate = Path(bug_ref)
    if candidate.is_file():
        return candidate
    clean_ref = bug_ref.lstrip("#").strip()
    prefix = f"{clean_ref}-"
    for folder in ("active", "archive"):
        base_dir = spec_hub_dir / "changes" / folder
        if not base_dir.is_dir():
            continue
        for md_file in sorted(base_dir.glob("BUG-*.md")):
            if md_file.stem == clean_ref or md_file.stem.startswith(prefix):
                return md_file
    raise FileNotFoundError(f"Bug não encontrado para referência: {bug_ref}")


def match_existing_learnings(
    existing_learnings: list[LearningRecord],
    matched_ids: list[str],
    signature: str,
) -> list[LearningRecord]:
    """Filtra aprendizados correspondentes por ID retornado ou signature normalizada."""
    normalized_ids = {item.strip().upper() for item in matched_ids if item.strip()}
    normalized_sig = normalize_learning_signature(signature) if signature else ""
    matches: list[LearningRecord] = []
    for record in existing_learnings:
        id_hit = record.learning_id.upper() in normalized_ids
        sig_hit = bool(normalized_sig) and record.signature == normalized_sig
        if id_hit or sig_hit:
            matches.append(record)
    return matches


def persist_learner_verdict(
    spec_hub_dir: Path,
    verdict: learning_agent.LearnerVerdict,
    tier: LLMTierSpec,
    source_events: list[str],
) -> tuple[Path, LearningRecord, bool]:
    """Converte e persiste um `LearnerVerdict` retornando `(path, record, is_new)`.

    Mantém `upsert_learning` intacto com retorno `(path, is_new)` e evita
    releitura de disco para descobrir o `learning_id` efetivamente persistido.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        verdict: Saída estruturada emitida pelo agente `LEARNER`.
        tier: Tier LLM que gerou o veredito.
        source_events: Identificadores de bugs/sensores de origem.

    Returns:
        Tupla `(caminho_salvo, registro_efetivo, True_se_criado_False_se_reforcado)`.
    """
    incoming = learning_agent.verdict_to_record(
        verdict=verdict,
        learning_id=next_learning_id(spec_hub_dir),
        tier=tier,
        source_events=source_events,
    )
    existing = find_learning_by_signature(spec_hub_dir, incoming.signature)
    stored_path, created = upsert_learning(spec_hub_dir, incoming)
    if existing is not None:
        _, existing_record = existing
        effective = merge_reinforced_learning(existing_record, incoming)
        return stored_path, effective, created
    return stored_path, incoming, created


def load_sensor_events_input(
    sensor_events_file: Path | None,
    from_es: bool,
    days: int,
    allowed_repos: Collection[str] | None = None,
) -> list[dict[str, object]]:
    """Carrega eventos de sensores de arquivo JSON local ou do Elasticsearch."""
    if sensor_events_file is not None and sensor_events_file.is_file():
        loaded: object = json.loads(sensor_events_file.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            events = [item for item in loaded if isinstance(item, dict)]
            return (
                filter_sensor_events_by_scope(events, allowed_repos)
                if allowed_repos
                else events
            )
        return []
    if from_es:
        events = fetch_es_sensor_events(days=days, allowed_repos=allowed_repos)
        return (
            filter_sensor_events_by_scope(events, allowed_repos)
            if allowed_repos
            else events
        )
    return []


def collect_source_events(
    bug_events: list[dict[str, object]],
    sensor_events: list[dict[str, object]],
) -> list[str]:
    """Coleta IDs de bugs e tipos de violação como `source_events` auditáveis."""
    events = [
        str(ev.get("change_id") or "") for ev in bug_events if ev.get("change_id")
    ]
    events.extend(
        str(ev.get("violation_type") or "")
        for ev in sensor_events
        if ev.get("violation_type")
    )
    return events


def synthesize_learnings(
    spec_hub_dir: Path,
    *,
    days: int = 7,
    sensor_events_file: Path | None = None,
    from_es: bool = False,
    apply_hotspots: bool = False,
    write_learnings: bool = False,
) -> dict[str, object]:
    """Executa síntese periódica de aprendizados duráveis (`LRN-*`) via `LEARNER`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        days: Janela temporal em dias (respeitando `LEARNER_EPOCH`).
        sensor_events_file: Caminho JSON opcional com eventos de sensores.
        from_es: Consulta eventos de sensores diretamente no Elasticsearch.
        apply_hotspots: Aplica flags `capability_hotspot: true` quando aplicável.
        write_learnings: Persiste novo/reforçado `LRN-*.md` em `learnings/`.

    Returns:
        Dicionário contendo `new`, `reinforced` e `tier`.
    """
    allowed_repos = load_hub_repository_scope(spec_hub_dir)
    sensor_events = load_sensor_events_input(
        sensor_events_file, from_es, days, allowed_repos=allowed_repos
    )
    bug_events = load_archived_bug_events(spec_hub_dir, days=days)
    if allowed_repos and not sensor_events and not bug_events:
        return {"new": [], "reinforced": [], "tier": ""}

    proposals = synthesize_learning_proposals(sensor_events, bug_events)
    if apply_hotspots and proposals:
        apply_hotspot_proposals(spec_hub_dir, proposals)

    context = learning_agent.build_learner_context(
        sensor_events=sensor_events,
        bug_events=bug_events,
        existing_learnings=load_learnings(spec_hub_dir),
        mode="synthesize",
        allowed_repos=allowed_repos,
    )
    verdict, tier = learning_agent.run_learner(context)
    new_ids: list[str] = []
    reinforced_ids: list[str] = []
    if write_learnings and verdict.should_learn:
        if (
            allowed_repos
            and verdict.target_repo.strip()
            and not is_repo_in_scope(verdict.target_repo, allowed_repos)
        ):
            sys.stderr.write(
                f"Aviso: aprendizado ignorado pois target_repo '{verdict.target_repo}' "
                "está fora do escopo do manifest do Spec Hub.\n"
            )
        else:
            _, stored_record, created = persist_learner_verdict(
                spec_hub_dir=spec_hub_dir,
                verdict=verdict,
                tier=tier,
                source_events=collect_source_events(bug_events, sensor_events),
            )
            if created:
                new_ids.append(stored_record.learning_id)
            else:
                reinforced_ids.append(stored_record.learning_id)

    return {
        "new": new_ids,
        "reinforced": reinforced_ids,
        "tier": f"{tier.kind.value}/{tier.model_name}",
    }


def check_bug_learnings(
    bug_ref: str,
    spec_hub_dir: Path,
) -> dict[str, object]:
    """Avalia se um bug novo se relaciona a aprendizados já registrados.

    Args:
        bug_ref: Caminho do `BUG-*.md` ou referência exata no Spec Hub.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Dicionário contendo `bug_path`, `matches`, `tier` e `reasoning`.
    """
    bug_path = resolve_bug_file_reference(bug_ref, spec_hub_dir)
    bug_event = extract_bug_event_from_file(bug_path, include_summary=True)
    existing = load_learnings(spec_hub_dir)
    context = learning_agent.build_learner_context(
        sensor_events=[],
        bug_events=[bug_event],
        existing_learnings=existing,
        mode="check",
    )
    verdict, tier = learning_agent.run_learner(context)
    matched = match_existing_learnings(
        existing, verdict.matched_learning_ids, verdict.signature
    )
    return {
        "bug_path": str(bug_path),
        "matches": [
            {
                "learning_id": item.learning_id,
                "title": item.title,
                "signature": item.signature,
                "status": item.status.value,
            }
            for item in matched
        ],
        "tier": f"{tier.kind.value}/{tier.model_name}",
        "reasoning": verdict.reasoning,
    }


def record_bug_learning(
    bug_ref: str,
    spec_hub_dir: Path,
) -> dict[str, object]:
    """Registra ou reforça aprendizado a partir de um bug arquivado.

    Args:
        bug_ref: Caminho do arquivo arquivado `BUG-*.md` ou referência.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Dicionário com `created`, `learning_id`, `path` e `tier`.
    """
    bug_path = resolve_bug_file_reference(bug_ref, spec_hub_dir)
    bug_event = extract_bug_event_from_file(bug_path, include_summary=True)
    existing = load_learnings(spec_hub_dir)
    context = learning_agent.build_learner_context(
        sensor_events=[],
        bug_events=[bug_event],
        existing_learnings=existing,
        mode="record",
    )
    verdict, tier = learning_agent.run_learner(context)
    tier_label = f"{tier.kind.value}/{tier.model_name}"
    if not verdict.should_learn:
        return {"created": False, "learning_id": "", "path": "", "tier": tier_label}

    stored_path, stored_record, created = persist_learner_verdict(
        spec_hub_dir=spec_hub_dir,
        verdict=verdict,
        tier=tier,
        source_events=[bug_event["change_id"]],
    )
    return {
        "created": created,
        "learning_id": stored_record.learning_id,
        "path": str(stored_path),
        "tier": tier_label,
    }


def resolve_learning_primary_capability(
    record: LearningRecord,
    spec_hub_dir: Path,
) -> str:
    """Resolve uma capability existente para a `CHG-*` gerada ao aprovar aprendizado."""
    caps_dir = spec_hub_dir / "capabilities"
    for component in record.affected_components:
        leaf = component.split("/")[-1].strip()
        if leaf and (caps_dir / leaf).is_dir():
            return leaf
    return "bug-lifecycle"


def build_learning_chg_sections(record: LearningRecord) -> str:
    """Constrói seções Markdown determinísticas com sugestões e contexto do LRN.

    Args:
        record: Registro de aprendizado aprovado que originou o `CHG-XXX`.

    Returns:
        Bloco Markdown pronto para anexar ao corpo do `ChangeProposal`.
    """
    sections: list[str] = []
    proposed = record.proposed_action.strip()
    if proposed:
        sections.append(
            f"## Ação Proposta (Origem: `{record.learning_id}`)\n\n{proposed}"
        )

    context_lines = [
        f"- **Origem:** `{record.learning_id}` (`{record.signature}`)",
        (
            f"- **Escape stage:** `{record.escape_stage.value}` · "
            f"**Prioridade:** `P{record.priority}` · "
            f"**Ocorrências:** `{record.occurrences}`"
        ),
    ]
    if record.target_repo.strip():
        context_lines.append(f"- **Repositório alvo:** `{record.target_repo.strip()}`")
    if record.target_path.strip():
        context_lines.append(f"- **Caminho alvo:** `{record.target_path.strip()}`")
    sections.append("## Contexto do Aprendizado\n\n" + "\n".join(context_lines))

    if record.affected_components:
        comp_lines = "\n".join(f"- `{item}`" for item in record.affected_components)
        sections.append(f"### Componentes Afetados\n\n{comp_lines}")

    if record.source_events:
        event_lines = "\n".join(f"- `{item}`" for item in record.source_events)
        sections.append(f"### Eventos de Origem\n\n{event_lines}")

    return "\n\n".join(sections)


def approve_learning_record(
    learning_id: str,
    spec_hub_dir: Path,
) -> dict[str, str]:
    """Aprova `LRN-XXX`, cria `CHG-XXX` com `source_learning` e vincula ambos.

    Args:
        learning_id: Identificador do aprendizado a aprovar.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Dicionário com `learning_id`, `status`, `linked_change_id` e `change_path`.

    Raises:
        FileNotFoundError: Quando `learning_id` não existir.
    """
    found = find_learning_by_id(spec_hub_dir, learning_id)
    if found is None:
        raise FileNotFoundError(f"Aprendizado não encontrado: {learning_id}")
    _path, record = found
    primary_cap = resolve_learning_primary_capability(record, spec_hub_dir)
    chg_path = create_change_proposal(
        title=record.title or record.learning_id,
        primary_capability=primary_cap,
        spec_hub_dir=spec_hub_dir,
        change_type="feature",
        intent=record.summary or record.title or record.learning_id,
        delta_action="ADD_REQ",
    )
    frontmatter, body = extract_yaml_frontmatter(chg_path.read_text(encoding="utf-8"))
    frontmatter["source_learning"] = record.learning_id
    extra_sections = build_learning_chg_sections(record)
    enriched_body = f"{body.rstrip()}\n\n{extra_sections}\n" if extra_sections else body
    chg_path.write_text(
        render_markdown_with_frontmatter(frontmatter, enriched_body),
        encoding="utf-8",
    )
    change_id = str(frontmatter.get("change_id") or "")
    set_learning_status(
        spec_hub_dir,
        record.learning_id,
        LearningStatus.APPROVED,
        linked_change_id=change_id,
    )
    return {
        "learning_id": record.learning_id,
        "status": LearningStatus.APPROVED.value,
        "linked_change_id": change_id,
        "change_path": str(chg_path),
    }


def discard_learning_record(
    learning_id: str,
    reason: str,
    spec_hub_dir: Path,
) -> dict[str, str]:
    """Descarta `LRN-XXX` gravando `status: discarded` e `discard_reason`.

    Args:
        learning_id: Identificador do aprendizado.
        reason: Motivo explícito do descarte.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Dicionário com `learning_id`, `status`, `discard_reason` e `path`.
    """
    clean_reason = reason.strip()
    if not clean_reason:
        raise ValueError("O motivo de descarte (--reason) não pode ser vazio.")
    path, updated = set_learning_status(
        spec_hub_dir,
        learning_id,
        LearningStatus.DISCARDED,
        discard_reason=clean_reason,
    )
    return {
        "learning_id": updated.learning_id,
        "status": updated.status.value,
        "discard_reason": updated.discard_reason,
        "path": str(path),
    }
