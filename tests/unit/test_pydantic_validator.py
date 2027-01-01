"""Testes unitários do agente de validação Pydantic AI (`REQ-AR-03`)."""

import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from harness_state.models import ChangeProposal, RequirementSpec, SubTask
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.pydantic_validator import (
    ForcedChoiceVerdict,
    PydanticValidatorConfig,
    PydanticValidatorRunner,
    RuleVerdict,
    SingleChoiceOutput,
    ValidationVerdict,
    aggregate_rule_verdicts,
    build_pydantic_ai_model,
    resolve_pydantic_validator_settings,
)
from harness_state.runtimes.roles import AgentRole, RolePermission


def respond_with_verdict(
    messages: list[ModelMessage],
    info: AgentInfo,
) -> ModelResponse:
    """Resposta determinística em `TextPart` garantindo `PromptedOutput` sem tools."""
    assert info.output_tools == [], "PromptedOutput não deve enviar tool final_result"
    prompt_text = str(messages[0]) if messages else ""
    if "Segment A:" in prompt_text:
        payload = {"choice": "A", "reason": "Segment A segue a regra."}
    else:
        payload = {
            "approved": True,
            "score": 95,
            "summary": "Requisito atendido.",
            "violations": [],
            "recommendations": [],
            "rule_verdicts": [],
        }
    return ModelResponse(parts=[TextPart(json.dumps(payload))])


def respond_with_fenced_verdict(
    messages: list[ModelMessage],
    info: AgentInfo,
) -> ModelResponse:
    """Simula modelo local/Ollama devolvendo JSON em bloco Markdown fenced."""
    assert info.output_tools == [], "PromptedOutput não deve enviar tool final_result"
    payload = {"choice": "B", "reason": "Segment B segue a diretriz."}
    return ModelResponse(parts=[TextPart(f"```json\n{json.dumps(payload)}\n```")])


def sample_verdict_executor(model_name: str, prompt: str) -> ValidationVerdict:
    """Executor stub que valida presença do REQ-ID e devolve veredito aprovado."""
    assert "REQ-AR-03" in prompt
    return ValidationVerdict(
        approved=True,
        score=96,
        summary=f"aprovado por {model_name}",
        rule_verdicts=[
            RuleVerdict(
                rule_name="typed-output",
                passed=True,
                score=96,
                reason="Schema Pydantic válido.",
            )
        ],
    )


class FallbackChoiceRecorder:
    """Stub determinístico que falha no Tier 1 e vota 'B' no Tier 2."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, model_name: str, prompt: str) -> SingleChoiceOutput:
        self.calls.append(model_name)
        if model_name == "primary-m":
            raise ConnectionError("tier 1 indisponível")
        return SingleChoiceOutput(choice="B", reason="Segment B cumpre a diretriz.")


class PipelineVerdictRecorder:
    """Stub determinístico que registra o modelo chamado pelo `VERIFIER`."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, model_name: str, prompt: str) -> ValidationVerdict:
        self.calls.append(model_name)
        return ValidationVerdict(
            approved=True,
            score=94,
            summary="Pipeline validado pelo VERIFIER Pydantic AI.",
        )


@pytest.mark.spec("REQ-AR-03")
def test_validator_config_resolves_canonical_judge_tiers() -> None:
    """Business Rule: Validador resolve tiers primário, fallback e endpoint canônicos."""
    cfg = resolve_pydantic_validator_settings(
        environ={
            "LLM_JUDGE_MODEL": "tier1-judge-model",
            "LLM_JUDGE_FALLBACK_MODEL": "tier2-fallback-model",
            "LLM_INTERNAL_BASE_URL": "http://judge.internal:11434/v1",
            "OPENAI_API_KEY": "test-key",
        }
    )
    assert cfg.primary_model == "tier1-judge-model"
    assert cfg.fallback_model == "tier2-fallback-model"
    assert cfg.base_url == "http://judge.internal:11434/v1"
    assert cfg.api_key == "test-key"
    assert cfg.threshold == 90


@pytest.mark.spec("REQ-AR-03")
def test_validator_runner_enforces_read_only_verifier_and_typed_verdict() -> None:
    """Business Rule: VERIFIER opera READ_ONLY e emite ValidationVerdict tipado."""
    req = RequirementSpec(
        req_id="REQ-AR-03",
        capability="agent-runtime",
        contracts=[
            "harness-state:src/harness_state/runtimes/pydantic_validator.py::PydanticValidatorRunner.evaluate_requirement"
        ],
    )
    runner = PydanticValidatorRunner(
        config=PydanticValidatorConfig(
            primary_model="primary-m",
            fallback_model="fallback-m",
            base_url="http://mock/v1",
            api_key="k",
        ),
        verdict_executor=sample_verdict_executor,
    )
    assert runner.role == AgentRole.VERIFIER
    assert runner.permission == RolePermission.READ_ONLY

    skipped = runner.evaluate_requirement(req, diff_text="   ")
    assert skipped.approved is True
    assert "skipped:" in skipped.summary

    verdict = runner.evaluate_requirement(
        req,
        diff_text="+class PydanticValidatorRunner:\n+    pass\n",
        req_markdown="## Cenário\nRetornar ValidationVerdict tipado.",
    )
    assert isinstance(verdict, ValidationVerdict)
    assert verdict.approved is True
    assert verdict.score == 96
    assert verdict.rule_verdicts[0].rule_name == "typed-output"


@pytest.mark.spec("REQ-AR-03")
def test_validator_forced_choice_majority_and_tier_fallback() -> None:
    """Business Rule: Escolha forçada A/B alterna para Tier 2 em falha e agrega maioria."""
    recorder = FallbackChoiceRecorder()
    runner = PydanticValidatorRunner(
        config=PydanticValidatorConfig(
            primary_model="primary-m",
            fallback_model="fallback-m",
            base_url="http://mock/v1",
            api_key="k",
        ),
        choice_executor=recorder,
    )
    result = runner.evaluate_forced_choice(
        rule="Evite default mutável.",
        segment_a="def f(x=[]): return x",
        segment_b="def f(x=None): return [] if x is None else x",
        votes=3,
    )
    assert isinstance(result, ForcedChoiceVerdict)
    assert result.choice == "B"
    assert result.votes_b == 3
    assert result.majority_passed is True
    assert recorder.calls == ["primary-m", "fallback-m"] * 3


@pytest.mark.spec("REQ-AR-03")
def test_pydantic_coder_pipeline_delegates_verifier_to_validator_runner(
    tmp_path: Path,
) -> None:
    """Business Rule: PydanticCoderRunner delega o papel VERIFIER ao PydanticValidatorRunner."""
    recorder = PipelineVerdictRecorder()
    validator = PydanticValidatorRunner(
        config=PydanticValidatorConfig(
            primary_model="judge-v2",
            fallback_model="judge-fb",
            base_url="http://mock/v1",
            api_key="k",
        ),
        verdict_executor=recorder,
    )
    coder = PydanticCoderRunner(validator_runner=validator)
    spec_path = tmp_path / "SPEC.md"
    spec_path.write_text("# Spec", encoding="utf-8")
    task = SubTask(id="t1", repo="harness-state", wave=2, branch="feat/w2")

    steps = coder.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff="+def compute() -> int:\n+    return 42\n",
    )
    verifier_step = steps[-1]
    assert verifier_step.role == AgentRole.VERIFIER
    assert verifier_step.permission == RolePermission.READ_ONLY
    assert "[VERIFIER:APPROVED 94/100]" in verifier_step.output
    assert recorder.calls == ["judge-v2"]

    change = ChangeProposal(
        change_id="CHG-002",
        primary_capability="agent-runtime",
    )
    skipped = validator.verify_change(change, "brief", tmp_path, diff="")
    assert skipped.approved is True
    assert "skipped:" in skipped.summary


@pytest.mark.spec("REQ-AR-03")
def test_validator_runner_executes_real_pydantic_ai_agent_with_function_model() -> None:
    """Business Rule: PydanticValidatorRunner executa pydantic_ai.Agent real com saída tipada."""
    model = FunctionModel(function=respond_with_verdict)
    runner = PydanticValidatorRunner(model_override=model)

    req = RequirementSpec(req_id="REQ-AR-03", capability="agent-runtime")
    verdict = runner.evaluate_requirement(req, diff_text="+x = 1\n")
    assert verdict.approved is True
    assert verdict.score == 95

    choice = runner.evaluate_forced_choice(
        rule="Prefira código direto.",
        segment_a="return a + b",
        segment_b="res = a + b; return res",
        votes=3,
    )
    assert choice.choice == "A"
    assert choice.votes_a == 3
    assert choice.majority_passed is True


@pytest.mark.spec("REQ-AR-03")
def test_validator_uses_ollama_provider_and_parses_fenced_prompted_output() -> None:
    """Business Rule: Endpoint Ollama usa OllamaProvider e PromptedOutput aceita JSON fenced sem tool_call."""
    ollama_model = build_pydantic_ai_model(
        model_name="agentic-qwen",
        base_url="http://127.0.0.1:11435/v1",
        api_key="ollama",
    )
    assert type(ollama_model.provider).__name__ == "OllamaProvider"

    openai_model = build_pydantic_ai_model(
        model_name="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        api_key="sk-real-key",
    )
    assert type(openai_model.provider).__name__ == "OpenAIProvider"

    runner = PydanticValidatorRunner(
        model_override=FunctionModel(function=respond_with_fenced_verdict)
    )
    choice = runner.evaluate_forced_choice(
        rule="Evite default mutável.",
        segment_a="def f(x=[]): return x",
        segment_b="def f(x=None): return [] if x is None else x",
        votes=3,
    )
    assert choice.choice == "B"
    assert choice.votes_b == 3
    assert choice.majority_passed is True


@pytest.mark.spec("REQ-AR-03")
def test_aggregate_rule_verdicts_normalizes_legacy_0_to_10_passing_score_only() -> None:
    """Business Rule: Normaliza score legado 0-10 apenas quando passed=True, sem mascarar falhas."""
    legacy_pass = aggregate_rule_verdicts(
        "Gate Rule 1",
        [RuleVerdict(rule_name="Gate Rule 1", passed=True, score=10, reason="No violation")],
    )
    assert legacy_pass.passed is True
    assert legacy_pass.score == 100

    legacy_fail = aggregate_rule_verdicts(
        "Gate Rule 1",
        [RuleVerdict(rule_name="Gate Rule 1", passed=False, score=10, reason="Violation")],
    )
    assert legacy_fail.passed is False
    assert legacy_fail.score == 10

    full_pass = aggregate_rule_verdicts(
        "Gate Rule 1",
        [RuleVerdict(rule_name="Gate Rule 1", passed=True, score=100, reason="No violation")],
    )
    assert full_pass.passed is True
    assert full_pass.score == 100

    zero_fail = aggregate_rule_verdicts(
        "Gate Rule 1",
        [RuleVerdict(rule_name="Gate Rule 1", passed=False, score=0, reason="Masked error")],
    )
    assert zero_fail.passed is False
    assert zero_fail.score == 0
