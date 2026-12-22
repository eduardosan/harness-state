"""Suíte de avaliação por regra da Fase 2 de Python Fluente (sequências, dicts, I/O)."""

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


PHASE2_SPECS = [
    "SPEC-PY-02-sequences-and-comprehensions.md",
    "SPEC-PY-03-dicts-and-sets.md",
    "SPEC-PY-04-text-and-bytes.md",
]


@pytest.mark.parametrize("spec_filename", PHASE2_SPECS)
def test_phase2_spec_files_exist_and_follow_template(spec_filename: str) -> None:
    """Business Rule: specs da Fase 2 devem existir e seguir o molde canonico.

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
        "Prefer list comprehensions or generator expressions over map/filter combined with lambda; comprehensions must be free of side effects.",
        "names = [row.split(',')[0] for row in rows if row.strip()]\n",
        "names = list(map(lambda r: r.split(',')[0], filter(lambda r: r, rows)))\n",
    ),
    (
        "Use modern dict handling (setdefault/defaultdict/UserDict) and never subclass built-in dict directly.",
        "from collections import defaultdict\n\ncounts: dict[str, int] = defaultdict(int)\nfor row in rows:\n    counts[row] += 1\n",
        "class CountedDict(dict):\n    def bump(self, key):\n        self[key] = self.get(key, 0) + 1\n",
    ),
    (
        "Always pass an explicit encoding when opening text files (Unicode sandwich).",
        "from pathlib import Path\n\ndef read_lines(path: Path) -> list[str]:\n    with path.open(encoding='utf-8') as handle:\n        return [line.strip() for line in handle]\n",
        "def read_lines(path):\n    return open(path).read().splitlines()\n",
    ),
    (
        "Prefer generator functions over loading entire large collections in memory when streaming file lines.",
        "def rows(path):\n    with path.open(encoding='utf-8') as handle:\n        for line in handle:\n            if line.strip():\n                yield line.strip()\n",
        "def rows(path):\n    data = open(path, encoding='utf-8').read()\n    return data.splitlines()\n",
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


def build_phase2_metric(model: PydanticJudgeModel) -> PydanticRuleMetric:
    """Compat: metrica agregada da fase (mantida p/ testes de estrutura)."""
    return build_single_rule_metric(
        model,
        RULE_CASES[0][0],
        "Fluent Python Phase 2 Rule 1",
    )


def test_phase2_metric_factory_uses_single_rule_and_strict_threshold() -> None:
    """Business Rule: cada metrica de avaliacao carrega UMA regra com
    threshold 0.9 e nome da fase — granularidade e o contrato anti-aleucinacao."""
    metric = build_single_rule_metric(
        build_judge_model(), "Test rule text.", "Fluent Python Phase 2 Rule X"
    )
    assert metric.threshold == 0.9
    criteria = metric.criteria or ""
    assert "Test rule text." in criteria
    assert "Phase 2" in metric.name


def test_phase2_real_llm_forced_choice_discriminates_each_rule() -> None:
    """Business Rule: para TODAS as regras da Fase 2 o juiz identifica o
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
        name = f"Fluent Python Phase 2 Rule {index}"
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
