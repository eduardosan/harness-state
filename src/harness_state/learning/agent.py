"""Agente cognitivo `AgentRole.LEARNER` com saída tipada e failover LLM (REQ-AR-02, REQ-BL-02)."""

import json
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from harness_state.learner import STAGE_PRIORITY_MAP
from harness_state.learning.registry import (
    normalize_learning_signature,
    normalize_string_list,
)
from harness_state.models import EscapeStage, LearningRecord, LearningStatus
from harness_state.runtimes.llm_tiers import (
    LLMTierSpec,
    resolve_llm_tier_chain,
    run_typed_agent_with_failover,
)
from harness_state.runtimes.roles import ROLE_TOKEN_BUDGETS, AgentRole

LEARNER_SYSTEM_PROMPT = (
    "You are the Federated SDD LEARNER agent (WRITE_SPECS). "
    "Analyze recurring sensor violations, archived bugs/RCAs, and existing learnings "
    "to propose durable, deduplicated preventive learnings. "
    "Follow the Prevention Hierarchy strictly: "
    "(1) sensor_gap -> deterministic AST/CI/CD sensor; "
    "(2) language_pack_gap -> Language Pack rule; "
    "(3) spec_gap / test_gap / infra_env_gap -> spec, eval, or workflow hardening; "
    "(4) role_prompt_gap -> role brief refinement. "
    "Always emit a normalized signature in the form '<escape_stage>:<short_slug>'. "
    "When checking a new bug against existing learnings, populate matched_learning_ids. "
    "When allowed_repos is provided, keep all proposals strictly scoped to repositories listed in allowed_repos. "
    "If evidence does not justify a new or reinforced learning, set should_learn=false. "
    "Never recommend error masking (except: pass, nested try-except, or || true)."
)


class LearnerVerdict(BaseModel):
    """Veredito estruturado emitido pelo agente `LEARNER`."""

    should_learn: bool = True
    title: str = ""
    signature: str = ""
    summary: str = ""
    proposed_action: str = ""
    escape_stage: EscapeStage = EscapeStage.SENSOR_GAP
    target_repo: str = ""
    affected_components: list[str] = Field(default_factory=list)
    matched_learning_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reasoning: str = ""


def build_learner_context(
    sensor_events: list[dict[str, Any]],
    bug_events: list[dict[str, Any]],
    existing_learnings: list[LearningRecord],
    *,
    mode: str = "synthesize",
    allowed_repos: Collection[str] | None = None,
) -> str:
    """Consolida sensores, bugs/RCAs e aprendizados existentes em prompt estruturado.

    Args:
        sensor_events: Eventos agregados de violações de sensores.
        bug_events: Eventos estruturados de bugs arquivados ou bug em análise.
        existing_learnings: Aprendizados duráveis já registrados no Spec Hub.
        mode: Modo de execução (`synthesize`, `check` ou `record`).
        allowed_repos: Escopo opcional de repositórios permitidos no Spec Hub.

    Returns:
        Contexto textual pronto para envio ao agente `LEARNER`.
    """
    existing_payload = [
        {
            "learning_id": item.learning_id,
            "status": item.status.value,
            "signature": item.signature,
            "title": item.title,
            "escape_stage": item.escape_stage.value,
            "occurrences": item.occurrences,
            "affected_components": item.affected_components,
            "discard_reason": item.discard_reason,
        }
        for item in existing_learnings
    ]
    payload: dict[str, Any] = {
        "mode": mode,
        "sensor_events": sensor_events,
        "bug_events": bug_events,
        "existing_learnings": existing_payload,
    }
    if allowed_repos:
        payload["allowed_repos"] = sorted(allowed_repos)
    return f"[mode={mode}]\n{json.dumps(payload, indent=2, ensure_ascii=False)}"


def run_learner(
    context: str,
    *,
    tiers: list[LLMTierSpec] | None = None,
    token_budget: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[LearnerVerdict, LLMTierSpec]:
    """Executa o agente `LEARNER` com failover `opencode -> openrouter -> ollama`.

    O orçamento de tokens (`ROLE_TOKEN_BUDGETS[AgentRole.LEARNER]`) é aplicado
    exclusivamente no fallback Ollama.

    Args:
        context: Contexto consolidado (com modo embutido por `build_learner_context`).
        tiers: Lista opcional de tiers LLM para override/teste.
        token_budget: Limite opcional de tokens aplicado apenas no fallback Ollama.
        environ: Mapa opcional de variáveis de ambiente para resolução de tiers.

    Returns:
        Tupla `(LearnerVerdict, LLMTierSpec)` indicando o veredito e o tier ativo.
    """
    resolved_budget = (
        token_budget
        if token_budget is not None
        else ROLE_TOKEN_BUDGETS[AgentRole.LEARNER]
    )
    resolved_tiers = (
        tiers
        if tiers is not None
        else (resolve_llm_tier_chain(environ=environ) if environ is not None else None)
    )
    return run_typed_agent_with_failover(
        result_type=LearnerVerdict,
        system_prompt=LEARNER_SYSTEM_PROMPT,
        user_prompt=context,
        tiers=resolved_tiers,
        token_budget=resolved_budget,
    )


def verdict_to_record(
    verdict: LearnerVerdict,
    learning_id: str,
    tier: LLMTierSpec,
    source_events: list[str],
) -> LearningRecord:
    """Converte `LearnerVerdict` em `LearningRecord` pronto para persistência.

    Args:
        verdict: Saída estruturada do agente `LEARNER`.
        learning_id: Identificador `LRN-XXX` atribuído ao novo registro.
        tier: Tier LLM que produziu o veredito (proveniência auditável).
        source_events: IDs de bugs/eventos que originaram o aprendizado.

    Returns:
        `LearningRecord` com status `PROPOSED` e `signature` normalizada.
    """
    now = datetime.now(UTC)
    priority, target_repo, target_path = STAGE_PRIORITY_MAP[verdict.escape_stage]
    normalized_sig = normalize_learning_signature(
        verdict.signature
        or f"{verdict.escape_stage.value}:{verdict.title or learning_id}"
    )
    return LearningRecord(
        learning_id=learning_id,
        title=verdict.title.strip(),
        status=LearningStatus.PROPOSED,
        signature=normalized_sig,
        summary=verdict.summary.strip(),
        proposed_action=verdict.proposed_action.strip() or verdict.summary.strip(),
        escape_stage=verdict.escape_stage,
        priority=priority,
        target_repo=verdict.target_repo.strip() or target_repo,
        target_path=target_path,
        occurrences=1,
        affected_components=normalize_string_list(verdict.affected_components),
        source_events=normalize_string_list(source_events),
        created_at=now,
        last_reinforced_at=now,
        model_provenance=f"{tier.kind.value}/{tier.model_name}",
    )
