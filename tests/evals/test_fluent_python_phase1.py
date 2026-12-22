"""Suíte de avaliação por regra da Fase 1 de Python Fluente (PY-01/05/06)."""

import os
from pathlib import Path

import pytest

from harness_state.judge import (
    PydanticJudgeModel,
    PydanticRuleMetric,
    build_judge_model,
)
from harness_state.runtimes.pydantic_validator import PydanticValidatorRunner

# As suítes de avaliação exercitam o LLM real do harness. Em runners sem
# endpoint (ex.: test.yml em ubuntu-latest) a suíte se autopula; o gate
# roda nos releases (job fluent-python-eval / preview dispatchado).
pytestmark = pytest.mark.skipif(
    not (
        os.environ.get("OPENAI_BASE_URL", "")
        or os.environ.get("LLM_BASE_URL", "")
        or os.environ.get("LLM_INTERNAL_BASE_URL", "")
    ),
    reason="sem endpoint LLM configurado (OPENAI_BASE_URL/LLM_*_BASE_URL)",
)


PHASE1_SPECS = [
    "SPEC-PY-01-data-model.md",
    "SPEC-PY-05-data-class-builders.md",
    "SPEC-PY-06-references-and-mutability.md",
]


@pytest.mark.parametrize("spec_filename", PHASE1_SPECS)
def test_phase1_spec_files_exist_and_follow_template(spec_filename: str) -> None:
    """Business Rule: specs da Fase 1 devem existir e seguir o molde canonico.

    Cada spec deve conter as secoes: Fonte, Regras normativas,
    Anti-padrao -> forma idiomatica, Enforcement e Excecoes,
    alem de indicar a origem [Livro] ou [Politica].
    """
    spec_path = Path("specs/python") / spec_filename
    assert spec_path.is_file(), f"Arquivo nao encontrado: {spec_path}"

    content = spec_path.read_text(encoding="utf-8")
    assert "## 1. Fonte" in content
    assert "## 2. Regras normativas" in content
    assert "## 3. Anti-padrão → forma idiomática" in content
    assert "## 4. Enforcement" in content
    assert "## 5. Exceções" in content
    assert "[Livro]" in content or "[Política]" in content


RULE_CASES: list[tuple[str, str, str]] = [
    (
        "Never use mutable default parameter values (e.g., def f(items=[])); use None and build the list inside the body.",
        "def collect(items: list[str] | None = None) -> list[str]:\n    return list(items) if items is not None else []\n",
        "def collect(items: list[str] = []) -> list[str]:\n    items.append('x')\n    return items\n",
    ),
    (
        "Domain entities must use @dataclass(slots=True, kw_only=True) with field(default_factory=...) for mutable attributes (or NamedTuple), instead of hand-rolled dict subclasses.",
        "from dataclasses import dataclass, field\n\n\n@dataclass(slots=True, kw_only=True)\nclass Order:\n    id: int\n    items: list[str] = field(default_factory=list)\n",
        "class Order(dict):\n    def __init__(self, id, items=None):\n        self['items'] = items or []\n",
    ),
    (
        "Classes representing collections must implement Python Data Model dunders (e.g., __len__, __repr__) instead of Java-style accessor methods.",
        'class Cart:\n    def __init__(self) -> None:\n        self._items: list[str] = []\n\n    def __len__(self) -> int:\n        return len(self._items)\n\n    def __repr__(self) -> str:\n        return f"Cart({len(self)})"\n',
        "class Cart:\n    def __init__(self) -> None:\n        self._items: list[str] = []\n\n    def get_size(self):\n        return len(self._items)\n",
    ),
]


def build_single_rule_metric(
    model: PydanticJudgeModel,
    rule: str,
    name: str,
) -> PydanticRuleMetric:
    """Cria uma metrica Pydantic AI de regra única para avaliar conformidade pontual."""
    return PydanticRuleMetric(
        name=name,
        criteria=(
            "Assess the code against exactly ONE guideline, stated below. "
            "Guideline: "
            + rule
            + " Judge only compliance with this guideline. The size or "
            "structure of the code is irrelevant: a snippet may contain "
            "any number of functions and classes."
        ),
        evaluation_steps=[
            "1. Identify the one guideline stated in the criteria.",
            "2. Decide whether the code follows or violates that guideline.",
            (
                "3. Do not penalize the absence of anything unrelated to "
                "the guideline; never require the snippet to be a "
                "single function."
            ),
            (
                "4. On the 0-10 scale, award 10 if the guideline is followed; "
                "deduct points only for a direct violation of it."
            ),
        ],
        model=model,
        threshold=0.9,
    )


def build_phase1_metric(model: PydanticJudgeModel) -> PydanticRuleMetric:
    """Compat: metrica agregada da fase (mantida p/ testes de estrutura)."""
    return build_single_rule_metric(
        model,
        RULE_CASES[0][0],
        "Fluent Python Phase 1 Rule 1",
    )


def test_phase1_metric_factory_uses_single_rule_and_strict_threshold() -> None:
    """Business Rule: cada metrica de avaliacao carrega UMA regra com
    threshold 0.9 e nome da fase — granularidade e o contrato anti-aleucinacao."""
    metric = build_single_rule_metric(
        build_judge_model(), "Test rule text.", "Fluent Python Phase 1 Rule X"
    )
    assert metric.threshold == 0.9
    criteria = metric.criteria or ""
    assert "Test rule text." in criteria
    assert "Phase 1" in metric.name


def test_phase1_real_llm_forced_choice_discriminates_each_rule() -> None:
    """Business Rule: para TODAS as regras da Fase 1 o juiz identifica o
    segmento idiomático em escolha forçada A/B com maioria de 3 votos.

    Este canal substitui definitivamente a aprovação por score absoluto:
    previews com gemma4:e2b e qwen2.5-coder:14b provaram que modelos locais
    fabulam requisitos fora da diretriz ("exige tratar lista vazia", "exige
    comentários", "tem de ser função única") e zeram exemplares corretos —
    canal não-confiável removido, não calibrado. Escolher o exemplar é,
    simultaneamente, aprová-lo e reprovar o anti-padrão."""
    runner = PydanticValidatorRunner()
    failures: list[str] = []
    for index, (rule, good, bad) in enumerate(RULE_CASES, start=1):
        name = f"Fluent Python Phase 1 Rule {index}"
        if index % 2 == 1:
            expected_choice = "A"
            seg_a, seg_b = good, bad
        else:
            expected_choice = "B"
            seg_a, seg_b = bad, good
        verdict = runner.evaluate_forced_choice(rule, seg_a, seg_b, votes=3)
        if not verdict.majority_passed or verdict.choice != expected_choice:
            failures.append(
                f"{name}: esperado={expected_choice} obtido={verdict.choice} ({verdict.summary})"
            )
    assert not failures, "escolha forçada falhou:\n" + "\n".join(failures)
