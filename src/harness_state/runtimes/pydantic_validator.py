"""Agente de validação tipado com Pydantic AI unificado em `AgentRole.VERIFIER` (REQ-AR-03).

Substitui o backend DeepEval por execução estruturada via `pydantic-ai-slim[openai]`,
com outputs Pydantic validados (`RuleVerdict`, `ValidationVerdict`, `ForcedChoiceVerdict`),
resolução canônica de tiers primário/fallback e escopo `READ_ONLY`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai.exceptions import UserError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from harness_state.runtimes.llm_tiers import (
    LLMTierKind,
    LLMTierSpec,
    build_tier_pydantic_model,
    resolve_llm_tier_chain,
)
from harness_state.runtimes.llm_tiers import run_typed_agent as run_tier_typed_agent

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

from harness_state.models import ChangeProposal, RequirementSpec
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    AgentRole,
    RoleBriefBuilder,
    RolePermission,
)
from harness_state.spec.judge_context import build_structured_judge_spec_context

VALIDATOR_DEFAULT_PRIMARY_MODEL = "opencode-go/deepseek-v4.1-flash"
VALIDATOR_DEFAULT_FALLBACK_MODEL = "agentic-qwen"
VALIDATOR_DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
VALIDATOR_DEFAULT_API_KEY = "ollama"

VALIDATOR_SYSTEM_PROMPT = (
    "You are the read-only Harness VERIFIER agent. "
    "Evaluate code strictly against the provided requirement or single guideline. "
    "Return only the structured verdict schema requested. "
    "Never invent requirements outside the provided specification."
)

FORCED_CHOICE_SYSTEM_PROMPT = (
    "You are the read-only Harness VERIFIER agent performing forced-choice A/B evaluation. "
    "Exactly one segment follows the guideline and exactly one violates it. "
    "Select choice 'A' or 'B' with a concise reason."
)


class RuleVerdict(BaseModel):
    """Veredito estruturado para avaliação de uma única regra normativa."""

    rule_name: str
    passed: bool
    score: int = Field(ge=0, le=100)
    reason: str


class ValidationVerdict(BaseModel):
    """Veredito estruturado emitido pelo agente `VERIFIER`."""

    approved: bool
    score: int = Field(ge=0, le=100)
    summary: str
    violations: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    rule_verdicts: list[RuleVerdict] = Field(default_factory=list)


class ForcedChoiceVerdict(BaseModel):
    """Resultado agregado de votação A/B em escolha forçada."""

    choice: Literal["A", "B"]
    votes_a: int = Field(ge=0)
    votes_b: int = Field(ge=0)
    majority_passed: bool
    summary: str


class SingleChoiceOutput(BaseModel):
    """Saída estruturada de um único voto A/B."""

    choice: Literal["A", "B"]
    reason: str = ""


@dataclass(slots=True)
class PydanticValidatorConfig:
    """Configuração tipada do agente de validação Pydantic AI.

    Attributes:
        primary_model: Modelo Tier 1 do validador.
        fallback_model: Modelo Tier 2 acionado em falha do Tier 1.
        base_url: Endpoint OpenAI-compatible ou Ollama.
        api_key: Chave de autenticação do endpoint LLM.
        threshold: Pontuação mínima (0–100) para aprovação.
        votes: Número padrão de votos para maioria.
        max_request_limit: Limite máximo de requisições por execução.
    """

    primary_model: str
    fallback_model: str
    base_url: str
    api_key: str
    threshold: int = 90
    votes: int = 3
    max_request_limit: int = 10


def resolve_pydantic_validator_settings(
    environ: Mapping[str, str] | None = None,
) -> PydanticValidatorConfig:
    """Resolve configuração do validador na ordem canônica de variáveis de ambiente.

    Args:
        environ: Mapa opcional de variáveis de ambiente (usa `os.environ` quando omitido).

    Returns:
        Instância configurada de `PydanticValidatorConfig`.
    """
    env_map = environ if environ is not None else os.environ
    primary_model = (
        env_map.get("JUDGE_MODEL", "")
        or env_map.get("LLM_JUDGE_MODEL", "")
        or env_map.get("HARNESS_JUDGE_MODEL", "")
        or env_map.get("LLM_MODEL", "")
        or VALIDATOR_DEFAULT_PRIMARY_MODEL
    )
    fallback_model = (
        env_map.get("LLM_JUDGE_FALLBACK_MODEL", "")
        or env_map.get("JUDGE_FALLBACK_MODEL", "")
        or VALIDATOR_DEFAULT_FALLBACK_MODEL
    )
    base_url = (
        env_map.get("OPENAI_BASE_URL", "")
        or env_map.get("OPENAI_API_BASE", "")
        or env_map.get("LLM_INTERNAL_BASE_URL", "")
        or env_map.get("LLM_BASE_URL", "")
        or env_map.get("LLM_EXTERNAL_BASE_URL", "")
        or env_map.get("OLLAMA_API_BASE", "")
        or VALIDATOR_DEFAULT_BASE_URL
    )
    api_key = (
        env_map.get("OPENAI_API_KEY", "")
        or env_map.get("LLM_API_KEY", "")
        or env_map.get("OLLAMA_API_KEY", "")
        or VALIDATOR_DEFAULT_API_KEY
    )
    return PydanticValidatorConfig(
        primary_model=primary_model,
        fallback_model=fallback_model,
        base_url=base_url,
        api_key=api_key,
    )


def is_ollama_endpoint(base_url: str, api_key: str) -> bool:
    """Identifica se o endpoint LLM configurado corresponde a um servidor Ollama."""
    normalized_url = base_url.lower()
    return (
        api_key.strip().lower() == "ollama"
        or ":1143" in normalized_url
        or "ollama" in normalized_url
    )


def build_pydantic_ai_model(
    model_name: str,
    base_url: str,
    api_key: str,
) -> OpenAIChatModel:
    """Instancia `OpenAIChatModel` com `OllamaProvider` ou `OpenAIProvider`.

    Args:
        model_name: Nome do modelo LLM configurado.
        base_url: URL base compatível com API OpenAI.
        api_key: Chave de API (ou placeholder local para Ollama).

    Returns:
        Instância de `OpenAIChatModel` pronta para uso no `Agent`.
    """
    provider: OllamaProvider | OpenAIProvider = (
        OllamaProvider(base_url=base_url, api_key=api_key)
        if is_ollama_endpoint(base_url, api_key)
        else OpenAIProvider(base_url=base_url, api_key=api_key)
    )
    return OpenAIChatModel(model_name, provider=provider)


def run_typed_agent[ModelT: BaseModel](
    model: object,
    output_type: type[ModelT],
    system_prompt: str,
    user_prompt: str,
) -> ModelT:
    """Executa um `Agent` Pydantic AI síncrono usando `PromptedOutput`.

    Usa `PromptedOutput(output_type)` para não enviar definições sintéticas de
    ferramenta (`final_result`) a modelos locais/Ollama, evitando o embrulho
    `{"name": "final_result", "arguments": ...}` em `TextPart`.

    Args:
        model: Modelo Pydantic AI (`OpenAIChatModel`, `FunctionModel`, etc.).
        output_type: Classe `BaseModel` esperada como saída estruturada.
        system_prompt: Instrução de sistema isolada do papel `VERIFIER`.
        user_prompt: Contexto avaliado nesta rodada.

    Returns:
        Instância validada de `output_type`.
    """
    return run_tier_typed_agent(
        result_type=output_type,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        model=model,
        retries=3,
        model_settings=ModelSettings(temperature=0.0),
    )


def build_requirement_prompt(
    req: RequirementSpec,
    diff_text: str,
    req_markdown: str = "",
) -> str:
    """Monta prompt enxuto de avaliação para um único `RequirementSpec`."""
    header = (
        f"Requirement: {req.req_id} (capability: {req.capability})\n"
        f"Contracts: {', '.join(req.contracts) or '(none)'}\n"
    )
    body = req_markdown.strip()
    spec_section = f"{header}\n{body}" if body else header
    return f"{spec_section}\n\nUnified diff to evaluate:\n{diff_text.strip()}"


def build_forced_choice_prompt(rule: str, segment_a: str, segment_b: str) -> str:
    """Monta prompt de escolha forçada A/B para uma única diretriz."""
    return (
        f"Guideline: {rule}\n\n"
        f"Segment A:\n{segment_a}\n\n"
        f"Segment B:\n{segment_b}\n\n"
        "Respond with the compliant segment choice ('A' or 'B') and a brief reason."
    )


def build_single_rule_prompt(
    rule_name: str,
    criteria: str,
    input_text: str,
    actual_output: str,
) -> str:
    """Monta prompt focado em uma única regra normativa."""
    return (
        f"Rule Name: {rule_name}\n"
        f"Criteria: {criteria}\n\n"
        f"Input:\n{input_text}\n\n"
        f"Actual Output:\n{actual_output}\n\n"
        "Evaluate strictly against this single rule and return a RuleVerdict "
        "with score as an integer on the 0-100 scale (100 and passed=true when "
        "no direct violation is found; 0 and passed=false for a direct violation)."
    )


def aggregate_forced_choice_votes(
    votes: list[tuple[Literal["A", "B"], str]],
) -> ForcedChoiceVerdict:
    """Agrega votos A/B por maioria simples em um `ForcedChoiceVerdict`.

    Args:
        votes: Lista de tuplas `(choice, reason)`.

    Returns:
        `ForcedChoiceVerdict` contendo contagem de votos e maioria.
    """
    votes_a = sum(1 for choice, _ in votes if choice == "A")
    votes_b = sum(1 for choice, _ in votes if choice == "B")
    winner: Literal["A", "B"] = "A" if votes_a >= votes_b else "B"
    majority_passed = votes_a != votes_b and max(votes_a, votes_b) > len(votes) / 2
    details = "; ".join(f"{choice}:{reason or 'ok'}" for choice, reason in votes)
    return ForcedChoiceVerdict(
        choice=winner,
        votes_a=votes_a,
        votes_b=votes_b,
        majority_passed=majority_passed,
        summary=f"Votos A={votes_a}, B={votes_b} ({details})",
    )


def normalize_rule_verdict_score(verdict: RuleVerdict) -> int:
    """Normaliza score legado 0-10 para 0-100 apenas quando `verdict.passed=True`."""
    if verdict.passed and 0 < verdict.score <= 10:
        return verdict.score * 10
    return min(max(verdict.score, 0), 100)


def aggregate_rule_verdicts(
    rule_name: str,
    verdicts: list[RuleVerdict],
    threshold: int = 90,
) -> RuleVerdict:
    """Agrega vereditos individuais de uma regra por maioria simples.

    Args:
        rule_name: Identificador da regra avaliada.
        verdicts: Lista de `RuleVerdict` coletados.
        threshold: Limiar mínimo de pontuação (0–100).

    Returns:
        `RuleVerdict` consolidado pela votação de maioria.
    """
    if not verdicts:
        return RuleVerdict(
            rule_name=rule_name,
            passed=False,
            score=0,
            reason="Nenhum voto recebido para a regra.",
        )
    normalized_scores = [normalize_rule_verdict_score(item) for item in verdicts]
    passed_count = sum(
        1
        for item, score in zip(verdicts, normalized_scores, strict=True)
        if item.passed and score >= threshold
    )
    majority_ok = passed_count > len(verdicts) / 2
    avg_score = round(sum(normalized_scores) / len(normalized_scores))
    reasons = "; ".join(item.reason for item in verdicts if item.reason.strip())
    return RuleVerdict(
        rule_name=rule_name,
        passed=majority_ok and avg_score >= threshold,
        score=avg_score,
        reason=reasons or f"Maioria {passed_count}/{len(verdicts)} para {rule_name}.",
    )


VerdictExecutor = Callable[[str, str], ValidationVerdict]
ChoiceExecutor = Callable[[str, str], SingleChoiceOutput]
RuleExecutor = Callable[[str, str], RuleVerdict]


class PydanticValidatorRunner:
    """Executor tipado Pydantic AI unificado para o papel `AgentRole.VERIFIER`."""

    role: AgentRole = AgentRole.VERIFIER
    permission: RolePermission = ROLE_PERMISSIONS[AgentRole.VERIFIER]

    def __init__(
        self,
        config: PydanticValidatorConfig | None = None,
        model_override: object | None = None,
        verdict_executor: VerdictExecutor | None = None,
        choice_executor: ChoiceExecutor | None = None,
        rule_executor: RuleExecutor | None = None,
        brief_builder: RoleBriefBuilder | None = None,
    ) -> None:
        """Inicializa o validador com configuração e executores injetáveis.

        Args:
            config: Configuração de modelos/endpoint ou None para resolução via ambiente.
            model_override: Modelo Pydantic AI opcional (ex.: `FunctionModel` em testes).
            verdict_executor: Executor customizado `(model_name, prompt) -> ValidationVerdict`.
            choice_executor: Executor customizado `(model_name, prompt) -> SingleChoiceOutput`.
            rule_executor: Executor customizado `(model_name, prompt) -> RuleVerdict`.
            brief_builder: Construtor de briefs isolados do papel `VERIFIER`.
        """
        self.config = config or resolve_pydantic_validator_settings()
        self.model_override = model_override
        self.verdict_executor = verdict_executor
        self.choice_executor = choice_executor
        self.rule_executor = rule_executor
        self.brief_builder = brief_builder or RoleBriefBuilder()

    def _build_tier_chain(self) -> list[Any]:
        """Monta a cadeia ordenada de tiers `opencode → openrouter → ollama`."""

        tiers = resolve_llm_tier_chain(
            for_judge=True,
            primary_model_override=self.config.primary_model,
            fallback_model_override=self.config.fallback_model,
            base_url_override=self.config.base_url,
            api_key_override=self.config.api_key,
        )
        # Business Rule: Preserva o par explícito (primary_model, fallback_model)
        # quando executores customizados são injetados em testes ou integrações.
        has_custom_executor = (
            self.verdict_executor is not None
            or self.choice_executor is not None
            or self.rule_executor is not None
        )
        if has_custom_executor:
            custom_tiers: list[LLMTierSpec] = []
            if self.config.primary_model:
                custom_tiers.append(
                    LLMTierSpec(
                        kind=LLMTierKind.OLLAMA,
                        provider_name="ollama",
                        model_name=self.config.primary_model,
                        base_url=self.config.base_url,
                        api_key=self.config.api_key,
                    )
                )
            if (
                self.config.fallback_model
                and self.config.fallback_model != self.config.primary_model
            ):
                custom_tiers.append(
                    LLMTierSpec(
                        kind=LLMTierKind.OLLAMA,
                        provider_name="ollama",
                        model_name=self.config.fallback_model,
                        base_url=self.config.base_url,
                        api_key=self.config.api_key,
                    )
                )
            if custom_tiers:
                return custom_tiers

        tiers = resolve_llm_tier_chain(
            for_judge=True,
            primary_model_override=self.config.primary_model,
            fallback_model_override=self.config.fallback_model,
            base_url_override=self.config.base_url,
            api_key_override=self.config.api_key,
        )
        return tiers

    def _run_with_fallback[ModelT: BaseModel](
        self,
        output_type: type[ModelT],
        system_prompt: str,
        user_prompt: str,
        custom_executor: Callable[[str, str], ModelT] | None = None,
    ) -> ModelT:
        """Executa seguindo failover `opencode → openrouter → ollama`."""

        if self.model_override is not None and custom_executor is None:
            return run_typed_agent(
                self.model_override, output_type, system_prompt, user_prompt
            )

        tiers = self._build_tier_chain()
        models = [tier.model_name for tier in tiers]
        last_error: Exception | None = None
        for tier in tiers:
            try:
                if custom_executor is not None:
                    return custom_executor(tier.model_name, user_prompt)
                model = self.model_override or build_tier_pydantic_model(tier)
                return run_typed_agent(model, output_type, system_prompt, user_prompt)
            except UserError:
                raise
            except Exception as exc:  # noqa: BLE001 — failover entre tiers LLM
                last_error = exc
        raise RuntimeError(
            f"Todos os tiers do validador falharam ({models}): {last_error}"
        ) from last_error

    def evaluate_requirement(
        self,
        req: RequirementSpec,
        diff_text: str,
        req_markdown: str = "",
    ) -> ValidationVerdict:
        """Avalia um `RequirementSpec` contra o diff retornando `ValidationVerdict`.

        Args:
            req: Requisito tipado alvo da verificação.
            diff_text: Diff unificado pertinente ao requisito.
            req_markdown: Conteúdo Markdown integral do `REQ-*.md`.

        Returns:
            `ValidationVerdict` tipado produzido sob permissão `READ_ONLY`.
        """
        if not diff_text.strip():
            return ValidationVerdict(
                approved=True,
                score=100,
                summary=f"skipped: sem diff de código pertinente ao requisito {req.req_id}.",
            )
        prompt = build_requirement_prompt(req, diff_text, req_markdown=req_markdown)
        verdict = self._run_with_fallback(
            ValidationVerdict,
            VALIDATOR_SYSTEM_PROMPT,
            prompt,
            custom_executor=self.verdict_executor,
        )
        normalized_approved = (
            verdict.approved and verdict.score >= self.config.threshold
        )
        return verdict.model_copy(update={"approved": normalized_approved})

    def evaluate_forced_choice(
        self,
        rule: str,
        segment_a: str,
        segment_b: str,
        votes: int = 3,
    ) -> ForcedChoiceVerdict:
        """Executa escolha forçada A/B com votação de maioria e fallback de tier.

        Args:
            rule: Diretriz normativa única avaliada.
            segment_a: Código candidato A.
            segment_b: Código candidato B.
            votes: Quantidade de votos independentes.

        Returns:
            `ForcedChoiceVerdict` agregado por maioria.
        """
        prompt = build_forced_choice_prompt(rule, segment_a, segment_b)
        collected: list[tuple[Literal["A", "B"], str]] = []
        for _ in range(max(1, votes)):
            single = self._run_with_fallback(
                SingleChoiceOutput,
                FORCED_CHOICE_SYSTEM_PROMPT,
                prompt,
                custom_executor=self.choice_executor,
            )
            collected.append((single.choice, single.reason))
        return aggregate_forced_choice_votes(collected)

    def evaluate_rule(
        self,
        rule_name: str,
        criteria: str,
        input_text: str,
        actual_output: str,
        threshold: int = 90,
        votes: int = 3,
    ) -> RuleVerdict:
        """Avalia uma única regra normativa com votação de maioria e fallback.

        Args:
            rule_name: Nome identificador da regra.
            criteria: Critério normativo objetivo da regra.
            input_text: Contexto/entrada da avaliação.
            actual_output: Saída ou trecho de código avaliado.
            threshold: Pontuação mínima exigida (0–100).
            votes: Quantidade de votos independentes.

        Returns:
            `RuleVerdict` consolidado por maioria.
        """
        prompt = build_single_rule_prompt(
            rule_name, criteria, input_text, actual_output
        )
        verdicts: list[RuleVerdict] = []
        for _ in range(max(1, votes)):
            verdict = self._run_with_fallback(
                RuleVerdict,
                VALIDATOR_SYSTEM_PROMPT,
                prompt,
                custom_executor=self.rule_executor,
            )
            verdicts.append(verdict)
        return aggregate_rule_verdicts(rule_name, verdicts, threshold=threshold)

    def verify_change(
        self,
        change: ChangeProposal,
        brief: str,
        spoke_dir: Path,
        diff: str = "",
        change_path: Path | None = None,
        spec_hub_dir: Path | None = None,
    ) -> ValidationVerdict:
        """Executa a etapa `AgentRole.VERIFIER` para um `ChangeProposal` no pipeline.

        Args:
            change: Proposta de mudança em execução.
            brief: Brief isolado do papel `VERIFIER`.
            spoke_dir: Raiz local do repositório spoke.
            diff: Diff unificado atual da rodada.
            change_path: Caminho opcional do Change Proposal para contexto estruturado.
            spec_hub_dir: Raiz opcional do `<project>-spec-hub` para resolução de links.

        Returns:
            `ValidationVerdict` tipado da verificação.
        """
        if not diff.strip():
            return ValidationVerdict(
                approved=True,
                score=100,
                summary=f"skipped: sem diff para verificar em {change.change_id} ({spoke_dir.name}).",
            )
        spec_context = (
            build_structured_judge_spec_context(change_path, spec_hub_dir)
            if change_path is not None and change_path.is_file()
            else ""
        )
        prefix = f"{spec_context}\n\n{brief}" if spec_context else brief
        user_prompt = f"{prefix}\n\nUnified diff:\n{diff.strip()}"
        verdict = self._run_with_fallback(
            ValidationVerdict,
            VALIDATOR_SYSTEM_PROMPT,
            user_prompt,
            custom_executor=self.verdict_executor,
        )
        normalized_approved = (
            verdict.approved and verdict.score >= self.config.threshold
        )
        return verdict.model_copy(update={"approved": normalized_approved})
