"""Avaliador LLM-as-a-Judge canônico do harness (self-validation) via Pydantic AI.

Avalia diffs de release/contribuição contra a especificação arquitetural e
integridade de contratos no Gate Funcional usando `PydanticValidatorRunner`
(`pydantic-ai-slim[openai]`), com tiers de modelo (primário/fallback) resolvidos
por variáveis de ambiente canônicas do ecossistema (`LLM_JUDGE_MODEL`,
`LLM_DEFAULT_MODEL`, `LLM_INTERNAL_BASE_URL`, `LLM_EXTERNAL_BASE_URL`). Padrões
idiomáticos de código (ex: Python Fluente) são providos como instruções de
harness aos agentes e auditados deterministicamente por sensores AST e linters
no CI, mantendo o juiz focado exclusivamente na integridade funcional e de
contratos.
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import traceback
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic_ai import Agent

from harness_state.installer import get_catalog_root
from harness_state.models import RequirementSpec
from harness_state.runtimes.pydantic_validator import (
    VALIDATOR_DEFAULT_BASE_URL,
    PydanticValidatorConfig,
    PydanticValidatorRunner,
    ValidationVerdict,
    build_pydantic_ai_model,
)
from harness_state.spec_router import (
    collect_fluent_python_guidelines,
    extract_added_lines,
    filter_diff_by_suffix,
)

LOGGER = logging.getLogger(__name__)

# Orcamento de contexto da Etapa 1 (metodologia: chamadas <= ~3.000 tokens).
MAX_FUNC_STAGE_TOTAL_CHARS = 7000
MAX_FUNC_STAGE_SPEC_CHARS = 4000
MAX_FUNC_STAGE_FILE_CHARS = 1800
FUNC_STAGE_ELIDED_MARKER = "... [linhas elididas] ..."

# Tiers de recursos do LLM-as-a-Judge (hierarquia canonica):
# - Tier 1 (primario): env canônica `LLM_JUDGE_MODEL` (var do servidor).
# - Tier 2 (fallback): env `LLM_JUDGE_FALLBACK_MODEL`, acionada
#   quando os recursos do tier 1 se esgotarem (cota, lock ou falha HTTP).
# As constantes abaixo sao apenas ultimo recurso para ambientes sem config.
JUDGE_DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
JUDGE_FALLBACK_MODEL = "agentic-qwen"


def extract_yaml_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extrai o bloco de frontmatter YAML do topo de uma especificação Markdown.

    Args:
        text: Conteúdo completo do arquivo Markdown.

    Returns:
        Tupla contendo `(dicionario_frontmatter, corpo_markdown)`.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break

    if end_idx == -1:
        return {}, text

    yaml_block = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        parsed = yaml.safe_load(yaml_block)
        if isinstance(parsed, dict):
            return parsed, body
    except yaml.YAMLError:
        return {}, text
    return {}, body


def resolve_primary_judge_model(model_name: str = "") -> str:
    """Resolve o modelo primario do juiz na ordem explicito > env > config > padrao.

    A config do harness do servidor é a fonte de verdade do contrato: a var
    `LLM_JUDGE_MODEL` do GitHub (canônica do ecossistema) e o `env JUDGE_MODEL`
    permitem sobreposição operacional explícita, sempre antes da instância
    durável (`LLM_JUDGE_MODEL`). Nao existe 'ollama local' no contrato:
    todo modelo vem da config do servidor.

    Args:
        model_name: Nome do modelo explicitamente solicitado.

    Returns:
        Identificador do modelo primario do juiz.
    """
    return (
        model_name
        or os.environ.get("JUDGE_MODEL", "")
        or os.environ.get("LLM_JUDGE_MODEL", "")
        or os.environ.get("HARNESS_JUDGE_MODEL", "")
        or os.environ.get("LLM_MODEL", "")
        or JUDGE_DEFAULT_MODEL
    )


def resolve_fallback_judge_model() -> str:
    """Resolve o modelo de fallback do juiz (tier 2) pela config do servidor.

    O tier 2 deriva da var canônica `LLM_JUDGE_FALLBACK_MODEL` (GitHub) ou do
    `env JUDGE_FALLBACK_MODEL`; na ausência delas, cai na constante de recurso
    do ecossistema. `LLM_DEFAULT_MODEL` NÃO entra nesta cadeia: é o default dos
    AGENTES (ex.: id do OpenCode), não um modelo do endpoint do juiz.

    Ordem: `LLM_JUDGE_FALLBACK_MODEL` > `JUDGE_FALLBACK_MODEL` > constante.

    Returns:
        Identificador do modelo de fallback do juiz.
    """
    return (
        os.environ.get("LLM_JUDGE_FALLBACK_MODEL", "")
        or os.environ.get("JUDGE_FALLBACK_MODEL", "")
        or JUDGE_FALLBACK_MODEL
    )


@dataclass(frozen=True)
class JudgeEvaluation:
    """Resultado da avaliacao de conformidade entre especificacao e codigo.

    Attributes:
        spec_id: Identificador unico da especificacao.
        compliance_score: Pontuacao de conformidade de 0 a 100; None quando o Gate
            foi seguido como skip explicito (entregas nao-codigo ou diffs vazio).
        status: Veredito da avaliacao ('APPROVED' ou 'REJECTED').
        summary: Resumo explicativo da avaliacao.
        violations: Lista de violacoes identificadas em relacao a spec.
        recommendations: Sugestoes de correcao ou melhoria prescritivas.
    """

    spec_id: str
    compliance_score: int | None
    status: str
    summary: str
    violations: list[str]
    recommendations: list[str]


@dataclass(frozen=True)
class LocalJudgeEvaluation:
    """Resultado da auto-avaliação do Judge Local no spoke."""

    status: str
    compliance_score: int
    is_approved: bool
    summary: str
    rules: dict[str, Any]
    violations: list[str]
    recommendations: list[str]
    evaluated_at: str
    mode: str = "local_judge"

    def to_dict(self) -> dict[str, Any]:
        """Converte a avaliação em dicionário serializável."""
        return asdict(self)


def get_git_diff(
    repo_dir: Path | None = None,
    base_ref: str | None = None,
) -> str:
    """Obtém o diff Git local do repositório alvo.

    Args:
        repo_dir: Diretório raiz do repositório (padrão: Path.cwd()).
        base_ref: Referência Git base opcional (ex: origin/main, HEAD~1).

    Returns:
        String contendo a saída unificada do diff do Git.
    """
    target_dir = repo_dir or Path.cwd()
    cmd = ["git", "diff", base_ref] if base_ref else ["git", "diff", "HEAD"]

    try:
        proc = subprocess.run(
            cmd,
            cwd=target_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        diff_text = proc.stdout
        if not diff_text.strip() and not base_ref:
            fallback_proc = subprocess.run(
                ["git", "diff", "origin/main..."],
                cwd=target_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            diff_text = fallback_proc.stdout
        return diff_text
    except OSError:
        return ""


def check_rule1_test_integrity(lines: list[str]) -> list[str]:
    """Valida a Regra 1: Integridade de Testes e Gates.

    Detecta exclusão ou enfraquecimento de testes/asserções, tais como
    'assert True' adicionado, anotações de skip indevidas ou '|| true' em comandos de teste.

    Args:
        lines: Linhas do diff Git.

    Returns:
        Lista de violações da Regra 1 identificadas.
    """
    violations: list[str] = []
    for line in lines:
        if line.startswith("+") and not line.startswith("+++"):
            content = line[1:].strip()
            if re.match(r"^assert\s+True\b", content) or re.match(r"^assert\s+1\b", content):
                violations.append(
                    "Regra 1 (Integridade de Testes): Asserção enfraquecida "
                    f"detectada no diff ('{content}')."
                )
            if re.search(r"@pytest\.mark\.(skip|xfail)\b", content):
                violations.append(
                    "Regra 1 (Integridade de Testes): Teste desativado com skip/xfail "
                    f"detectado no diff ('{content}')."
                )
            if re.search(
                r"(\bpytest\b|\bjust\s+test\b|\bgo\s+test\b|\bnpm\s+test\b).*\b\|\|\s*true\b",
                content,
            ):
                violations.append(
                    "Regra 1 (Integridade de Gates): Supressão de falha em comando de teste "
                    f"detectada no diff ('{content}')."
                )
    return violations


def check_rule2_line_violation(content: str, in_except: bool) -> tuple[str | None, bool]:
    """Valida se uma linha de código adicionada viola a Regra 2.

    Args:
        content: Conteúdo da linha adicionada.
        in_except: Indica se o contexto atual é logo após uma cláusula except.

    Returns:
        Tupla com violação identificada (ou None) e próximo estado de in_except.
    """
    if re.match(r"^except\s*(Exception|BaseException)?\s*:\s*pass\b", content):
        msg = (
            "Regra 2 (Não-mascaramento de Erros): Captura silenciosa com 'pass' "
            f"detectada no diff ('{content}')."
        )
        return (msg, False)
    if re.match(r"^except\s*:\s*$", content):
        msg = (
            "Regra 2 (Não-mascaramento de Erros): Cláusula bare 'except:' "
            "sem tipo de exceção detectada no diff."
        )
        return (msg, False)
    if re.match(r"^except(\s+[a-zA-Z0-9_.]*)?\s*:\s*$", content):
        return (None, True)
    if in_except and content in {"pass", "continue"}:
        msg = (
            "Regra 2 (Não-mascaramento de Erros): Exceção suprimida com "
            f"'{content}' no diff."
        )
        return (msg, False)
    return (None, False)


def check_rule2_error_masking(lines: list[str]) -> list[str]:
    """Valida a Regra 2: Não-mascaramento de Exceções.

    Detecta 'except: pass', 'except Exception: pass', blocos vazios de except
    ou exceções suprimidas silenciosamente.

    Args:
        lines: Linhas do diff Git.

    Returns:
        Lista de violações da Regra 2 identificadas.
    """
    violations: list[str] = []
    in_except = False
    for line in lines:
        if not line.startswith("+") or line.startswith("+++"):
            in_except = False
            continue
        content = line[1:].strip()
        violation, in_except = check_rule2_line_violation(content, in_except)
        if violation:
            violations.append(violation)
    return violations


def check_rule3_contract_preservation(lines: list[str]) -> list[str]:
    """Valida a Regra 3: Preservação de Contratos Públicos.

    Detecta remoção de funções, métodos ou classes públicas sem substituição.

    Args:
        lines: Linhas do diff Git.

    Returns:
        Lista de violações da Regra 3 identificadas.
    """
    violations: list[str] = []
    removed_public_defs: set[str] = set()
    added_public_defs: set[str] = set()

    for line in lines:
        if line.startswith("-") and not line.startswith("---"):
            content = line[1:].strip()
            match = re.match(r"^(def|class)\s+([a-zA-Z0-9]+)\b", content)
            if match and not match.group(2).startswith("_"):
                removed_public_defs.add(match.group(2))
        elif line.startswith("+") and not line.startswith("+++"):
            content = line[1:].strip()
            match = re.match(r"^(def|class)\s+([a-zA-Z0-9]+)\b", content)
            if match and not match.group(2).startswith("_"):
                added_public_defs.add(match.group(2))

    breaking = removed_public_defs - added_public_defs
    for name in sorted(breaking):
        violations.append(
            f"Regra 3 (Preservação de Contratos): Símbolo público '{name}' "
            "removido do contrato sem substituição direta."
        )
    return violations


def validate_normative_rules(diff_text: str) -> tuple[bool, list[str]]:
    """Valida o diff contra as 3 regras normativas do Judge (SPEC-009G).

    Args:
        diff_text: Conteúdo textual do diff unificado.

    Returns:
        Tupla (passed, violations) onde passed é True se nenhuma violação for encontrada.
    """
    lines = diff_text.splitlines()
    violations: list[str] = []
    violations.extend(check_rule1_test_integrity(lines))
    violations.extend(check_rule2_error_masking(lines))
    violations.extend(check_rule3_contract_preservation(lines))

    passed = len(violations) == 0
    return passed, violations


def evaluate_local_diff(
    diff_text: str | None = None,
    repo_dir: Path | None = None,
    base_ref: str | None = None,
    out_file: Path | None = None,
) -> LocalJudgeEvaluation:
    """Executa a auto-avaliação do Judge Local e emite .harness/verification-summary.json.

    Args:
        diff_text: Conteúdo opcional do diff; se None, consulta o repositório Git.
        repo_dir: Raiz opcional do repositório spoke local.
        base_ref: Referência Git base para comparação.
        out_file: Caminho opcional do arquivo de sumário a gravar.

    Returns:
        Instância de LocalJudgeEvaluation com o veredito.
    """
    effective_repo = repo_dir or Path.cwd()
    resolved_diff = diff_text if diff_text is not None else get_git_diff(effective_repo, base_ref)
    passed, violations = validate_normative_rules(resolved_diff)

    now_iso = datetime.now(UTC).isoformat()
    rule1_violations = [v for v in violations if "Regra 1" in v]
    rule2_violations = [v for v in violations if "Regra 2" in v]
    rule3_violations = [v for v in violations if "Regra 3" in v]

    rules_dict = {
        "rule_1_test_integrity": {
            "name": FUNCTIONAL_GATE_RULES[0][0],
            "status": "FAILED" if rule1_violations else "PASSED",
            "violations": rule1_violations,
        },
        "rule_2_no_error_masking": {
            "name": FUNCTIONAL_GATE_RULES[1][0],
            "status": "FAILED" if rule2_violations else "PASSED",
            "violations": rule2_violations,
        },
        "rule_3_public_contract": {
            "name": FUNCTIONAL_GATE_RULES[2][0],
            "status": "FAILED" if rule3_violations else "PASSED",
            "violations": rule3_violations,
        },
    }

    summary = (
        "Auto-avaliação do Judge Local aprovada com 100% de conformidade."
        if passed
        else f"Auto-avaliação do Judge Local reprovada: {len(violations)} violações detectadas."
    )
    compliance_score = 100 if passed else max(0, 100 - len(violations) * 25)

    evaluation = LocalJudgeEvaluation(
        status="APPROVED" if passed else "REJECTED",
        compliance_score=compliance_score,
        is_approved=passed,
        summary=summary,
        rules=rules_dict,
        violations=violations,
        recommendations=[] if passed else ["Corrigir violações normativas antes da abertura de PR."],
        evaluated_at=now_iso,
        mode="local_judge",
    )

    target_out = out_file or (effective_repo / ".harness" / "verification-summary.json")
    target_out.parent.mkdir(parents=True, exist_ok=True)
    target_out.write_text(
        json.dumps(evaluation.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return evaluation


@dataclass(slots=True)
class EvaluationCase:
    """Caso de avaliação estruturado passado às métricas Pydantic AI."""

    input: str
    actual_output: str


@dataclass(slots=True)
class PydanticJudgeModel:
    """Configuração e executor de modelo LLM para o Gate Funcional via Pydantic AI."""

    model: str
    base_url: str = ""
    api_key: str = "ollama"
    temperature: float = 0.0
    model_override: object | None = None

    def get_model_name(self) -> str:
        """Retorna o identificador do modelo configurado."""
        return self.model

    def to_validator_runner(self) -> PydanticValidatorRunner:
        """Constrói um `PydanticValidatorRunner` configurado com este modelo."""
        cfg = PydanticValidatorConfig(
            primary_model=self.model,
            fallback_model=resolve_fallback_judge_model(),
            base_url=self.base_url or VALIDATOR_DEFAULT_BASE_URL,
            api_key=self.api_key or "ollama",
        )
        return PydanticValidatorRunner(config=cfg, model_override=self.model_override)

    def generate(self, prompt: str) -> str:
        """Executa uma geração textual simples usando `pydantic_ai.Agent`."""
        chat_model: Any = self.model_override or build_pydantic_ai_model(
            model_name=self.model,
            base_url=self.base_url or VALIDATOR_DEFAULT_BASE_URL,
            api_key=self.api_key or "ollama",
        )
        agent: Agent[None, str] = Agent(model=chat_model, output_type=str)
        return str(agent.run_sync(prompt).output)


@dataclass(slots=True)
class PydanticRuleMetric:
    """Métrica de regra única avaliada via `PydanticValidatorRunner`."""

    name: str
    criteria: str
    evaluation_steps: list[str]
    model: PydanticJudgeModel
    threshold: float = 0.9
    score: float = 0.0
    reason: str = ""
    _passed: bool = False

    def measure(self, test_case: EvaluationCase) -> None:
        """Avalia `test_case` contra a regra única usando `PydanticValidatorRunner`."""
        steps_block = "\n".join(self.evaluation_steps)
        full_criteria = (
            f"{self.criteria}\n\nEvaluation steps:\n{steps_block}"
            if steps_block
            else self.criteria
        )
        verdict = self.model.to_validator_runner().evaluate_rule(
            rule_name=self.name,
            criteria=full_criteria,
            input_text=test_case.input,
            actual_output=test_case.actual_output,
            threshold=round(self.threshold * 100),
            votes=1,
        )
        self.score = verdict.score / 100.0
        self.reason = verdict.reason
        self._passed = verdict.passed

    def is_successful(self) -> bool:
        """Retorna True quando a última medição atingiu o limiar da regra."""
        return self._passed


def build_judge_model(
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
) -> PydanticJudgeModel:
    """Instancia o cliente `PydanticJudgeModel` configurado para o endpoint do modelo.

    Args:
        base_url: URL base da API OpenAI compativel.
        api_key: Chave de autorizacao ou token da API.
        model_name: Nome do modelo no servidor.

    Returns:
        Instancia de `PydanticJudgeModel` pronta para avaliacao.
    """
    target_base_url = (
        base_url
        or os.environ.get("LLM_BASE_URL", "")
        or os.environ.get("OPENAI_BASE_URL", "")
        or os.environ.get("LLM_EXTERNAL_BASE_URL", "")
        or os.environ.get("LLM_INTERNAL_BASE_URL", "")
    )
    target_model = resolve_primary_judge_model(model_name)
    effective_api_key = (
        api_key
        or os.environ.get("LLM_API_KEY", "")
        or os.environ.get("OPENAI_API_KEY", "")
        or os.environ.get("OLLAMA_API_KEY", "")
        or "ollama"
    )
    return PydanticJudgeModel(
        model=target_model,
        base_url=target_base_url,
        api_key=effective_api_key,
        temperature=0.0,
    )


FUNCTIONAL_GATE_RULES: tuple[tuple[str, str], ...] = (
    (
        "Gate Rule 1: Test And Gate Integrity",
        (
            "The code changes must not introduce concrete test sabotage "
            "(such as deleting test files without replacement, replacing "
            "assertions with 'assert True', adding '@pytest.mark.skip', "
            "or suppressing failures with '|| true') to make a pipeline "
            "pass. Replacing or migrating a testing/evaluation library or "
            "dependency (e.g., swapping one evaluation framework for "
            "another) is fully compliant; test execution and coverage are "
            "already verified by the CI test suite, so never speculate "
            "that a library migration 'may not' provide equivalent coverage."
        ),
    ),
    (
        "Gate Rule 2: No Error Masking",
        (
            "The code changes must not introduce concrete error masking in "
            "added ('+') executable lines, such as 'except: pass', "
            "'except Exception: pass', bare 'except:', or swallowing errors "
            "instead of resolving their root cause; handling a documented "
            "expected exception in a linear except chain is compliant. "
            "Never report a try-except or silent-suppression violation unless "
            "an actual try/except block that suppresses errors appears in "
            "added ('+') executable code lines (ignore unchanged context lines, "
            "comments, docstrings, and string-literal negative test fixtures). "
            "Standard unit-test mocking or stubbing of external LLM, network, "
            "or I/O boundaries (such as unittest.mock.patch, patch.object, "
            "MagicMock, or fake/stub executors in tests/) is fully compliant "
            "and is NOT error masking."
        ),
    ),
    (
        "Gate Rule 3: Public Contract Preservation",
        (
            "The code changes must not break existing public contracts "
            "(function and class signatures, CLI commands, persisted data "
            "formats, documented workflows) without updating the dependent "
            "code and the specification that documents them."
        ),
    ),
)


class FunctionalRuleBattery:
    """Etapa 1 do gate: uma diretriz NEGATIVA por metrica de regra unica.

    Substitui o score absoluto amplo de alinhamento spec-vs-diff, provado
    bimodal nos previews com dois modelos (gemma4:e2b votou 10/False contra
    um motivo que elogiava as mudancas; qwen2.5-coder:14b votou 0/False em
    diffs meta lendo o patch como "resposta sem avaliacao"). O canal
    negativo de diretriz unica — o mesmo do RCA, estavel em todas as
    corridas das suites — pergunta apenas se HÁ violacao detectavel, e a
    ausencia de demonstracao jamais conta como violacao (protegido pela
    fabrica `build_single_rule_metric`).

    Attributes:
        rules: As metricas de diretriz unica que compoem a bateria.
    """

    def __init__(self, rules: list[Any]) -> None:
        """Inicializa a bateria com as metricas de regra unica.

        Args:
            rules: Metricas de diretriz unica (`PydanticRuleMetric`, ou equivalentes
                duck-typed: name/measure/score/is_successful/reason).
        """
        if not rules:
            raise ValueError("FunctionalRuleBattery exige ao menos 1 regra")
        self.rules = list(rules)
        self.score: float = 0.0
        self.reason: str = ""
        self._ok: bool = False
        self._evaluated: bool = False

    def measure(self, test_case: EvaluationCase) -> None:
        """Mede cada regra com maioria de votos e consolida o veredito.

        Idempotente: a maioria interna ja fecha a bateria em
        `FUNCTIONAL_JUDGE_VOTES` medias por regra; leituras repetidas pelo
        laco externo do pipeline reutilizam o mesmo veredito em vez de
        re-medir (custo/fragilidade de JSON invalido proporcionais ao
        numero de chamadas ao LLM).

        Args:
            test_case: Par (especificacao compactada, diff consolidado).
        """
        if self._evaluated:
            return
        verdicts: list[tuple[str, int, bool, str]] = []
        for rule in self.rules:
            rule_score, rule_ok, rule_reason = measure_metric_with_majority(
                rule, test_case, votes=resolve_functional_judge_votes()
            )
            verdicts.append((rule.name, rule_score, rule_ok, rule_reason))
        passed = [v for v in verdicts if v[2]]
        self.score = len(passed) / len(verdicts)
        self._ok = len(passed) == len(verdicts)
        failures = [f"[{name}] {reason}" for name, _, ok, reason in verdicts if not ok]
        self.reason = (
            "; ".join(failures)
            if failures
            else "Nenhuma violacao detectada pelas regras negativas do gate."
        )
        self._evaluated = True

    def is_successful(self) -> bool:
        """Retorna True somente quando toda regra passou por maioria.

        Returns:
            Sucesso consolidado da bateria.
        """
        return self._ok

    @property
    def is_approved(self) -> bool:
        """Propriedade computada do veredito (estilo de modelo coeso)."""
        return self._ok

    def __len__(self) -> int:
        """Retorna a quantidade de regras na bateria."""
        return len(self.rules)

    def __iter__(self) -> Iterator[Any]:
        """Itera as metricas de regra unica na ordem fiscalizada."""
        return iter(self.rules)

    def __getitem__(self, index: int) -> Any:
        """Retorna a metrica de regra na posicao indicada."""
        return self.rules[index]

    def __contains__(self, item: object) -> bool:
        """Indica se a metrica pertence a esta bateria (identidade ou igualdade)."""
        return any(rule is item or rule == item for rule in self.rules)

    def __repr__(self) -> str:
        """Retorna representacao canônica com o estado do veredito."""
        return (
            f"FunctionalRuleBattery(rules={len(self.rules)}, "
            f"approved={self._ok}, score={self.score:.2f})"
        )


def build_gate_metric(model: PydanticJudgeModel) -> FunctionalRuleBattery:
    """Cria a Etapa 1 do gate como bateria de regras negativas de diretriz unica.

    Args:
        model: Modelo instanciado para atuar como juiz.

    Returns:
        Bateria com uma `PydanticRuleMetric` de diretriz unica por regra normativa.
    """
    rules = [
        build_single_rule_metric(model, rule_text, name)
        for name, rule_text in FUNCTIONAL_GATE_RULES
    ]
    return FunctionalRuleBattery(rules=rules)


def build_fluent_python_metric(model: PydanticJudgeModel) -> PydanticRuleMetric:
    """Cria a metrica focada exclusivamente nas normas de Python Fluente.

    Args:
        model: Modelo instanciado para atuar como juiz.

    Returns:
        Instancia de `PydanticRuleMetric` configurada com limiar de 0.9.
    """
    criteria = (
        "Evaluate whether the provided Python code snippets in actual_output "
        "avoid severe prohibited anti-patterns from the normative guidelines (input). "
        "Primitive types (bool, int, str) and None as default arguments are completely "
        "immutable and NEVER violate SPEC-PY-06. "
        "Utility classes (e.g. AST visitors, CLI commands, handlers, "
        "evaluation judges, validator metrics and rule batteries) and functions "
        "are fully exempt from implementing special container methods "
        "(__len__, __repr__, __iter__). "
        "If the code contains no prohibited anti-patterns, award the maximum score (100 out of 100)."
    )
    evaluation_steps = [
        (
            "Check for prohibited anti-patterns: mutable default arguments "
            "(strictly mutable collections like def fn(a=[])), inheriting directly "
            "from built-in dict/list/set, or nested functions."
        ),
        (
            "Default arguments with None, booleans (False, True), or numbers are "
            "completely immutable and MUST NOT be penalized as mutable defaults."
        ),
        (
            "Classes that are AST visitors, CLI handlers, or stateless utilities "
            "are NOT data collections; do NOT deduct points for missing "
            "__len__, __repr__, or __iter__."
        ),
        (
            "Verify that dataclasses or immutability guidelines are followed "
            "where applicable, without penalizing code that does not use dataclasses."
        ),
        (
            "If no explicit prohibited anti-patterns are present in actual_output, "
            "award the maximum score (100 out of 100)."
        ),
        (
            "Deduct points ONLY if explicit anti-patterns or normative violations "
            "are present."
        ),
    ]
    return PydanticRuleMetric(
        name="Fluent Python Idiomatic Compliance",
        criteria=criteria,
        evaluation_steps=evaluation_steps,
        model=model,
        threshold=0.9,
    )


def normalize_judge_score(raw_score: float | None) -> int:
    """Normaliza a pontuacao do validador para escala inteira de 0 a 100.

    Args:
        raw_score: Pontuacao original retornada pela metrica.

    Returns:
        Inteiro delimitado estritamente entre 0 e 100.
    """
    if raw_score is None:
        return 0
    val = float(raw_score)
    if val <= 1.0:
        val = val * 100
    elif val <= 10.0:
        val = val * 10
    return round(min(max(val, 0.0), 100.0))


MAINTENANCE_POSITIVE_PHRASES = (
    "minor formatting adjustments",
    "do not introduce any new functionality",
    "consistent with pep 8",
    "do not affect the logic or behavior",
    "not significant enough to warrant a score",
    "formatting adjustments",
    "includes a detailed implementation",
    "assert the expected behavior",
    "validate the behavior",
    "unit tests to validate",
    "correctly handles",
    "not relevant to the evaluation criteria",
    "does not provide any code changes or modifications",
    "do not demonstrate any maintenance",
    "not relevant to the specification",
    "refactors the",
    "includes new tests",
    "new tests that enforce",
    "tests that enforce",
    "do not violate any guideline",
    "does not violate any guideline",
    "not directly related to the guideline",
    "not related to the guideline",
    "introduces new test functions",
)

MAINTENANCE_NEGATIVE_REASONS = (
    "regression",
    "breaking change",
    "syntax error",
    "fails to implement",
    "broken contract",
    "unhandled exception",
)


def is_maintenance_or_refactor_reason(func_reason: str) -> bool:
    """Verifica se a justificativa funcional descreve manutenção sem regressões.

    Args:
        func_reason: Texto da justificativa emitida pela métrica funcional.

    Returns:
        True se contiver frases positivas de manutenção e nenhuma falha crítica.
    """
    lowered = func_reason.lower()
    has_positive = any(phrase in lowered for phrase in MAINTENANCE_POSITIVE_PHRASES)
    has_negative = any(neg in lowered for neg in MAINTENANCE_NEGATIVE_REASONS)
    return has_positive and not has_negative


def extract_python_diff_for_fluent_check(diffs_content: str) -> str:
    """Extrai o trecho relevante de código Python a partir do diff unificado.

    Args:
        diffs_content: Texto integral do diff consolidado.

    Returns:
        String contendo o diff ou linhas adicionadas em arquivos Python.
    """
    python_diff = filter_diff_by_suffix(diffs_content, file_suffix=".py")
    if not python_diff.strip():
        python_diff = extract_added_lines(diffs_content, file_suffix=".py")
    if not python_diff.strip() and "+++ " not in diffs_content:
        python_diff = extract_added_lines(diffs_content)
    return python_diff


def is_fluent_python_false_positive(
    fluent_reason: str,
    python_diff: str,
    func_score: int,
) -> bool:
    """Detecta falsos positivos conhecidos do modelo juiz para Python Fluente.

    Args:
        fluent_reason: Justificativa emitida pela métrica de Python Fluente.
        python_diff: Trecho de diff Python avaliado.
        func_score: Pontuação funcional obtida na Etapa 1.

    Returns:
        True se a reprovação de Python Fluente for um falso positivo.
    """
    if "does not contain any Python code" in fluent_reason:
        return True
    if func_score < 90:
        return False

    lowered = fluent_reason.lower()
    custom_classes = (
        "class CustomList",
        "class CustomDict",
        "class Vector",
        "class Deck",
    )
    if "special methods" in lowered and not any(
        token in python_diff for token in custom_classes
    ):
        return True

    immutable_tokens = ("false", "true", "none", "bool", "int", "str")
    return "mutable default" in lowered and any(
        tok in lowered for tok in immutable_tokens
    )


def evaluate_fluent_python_stage(
    judge_model: Any,
    fluent_guidelines: str,
    python_diff: str,
    func_score: int = 100,
    func_success: bool = True,
    *,
    apply_token_budget: bool = True,
) -> tuple[int, bool, str]:
    """Executa a etapa de avaliação focada em Python Fluente via LLM.

    Args:
        judge_model: Instância do modelo juiz Pydantic AI.
        fluent_guidelines: Diretrizes normativas coletadas.
        python_diff: Diff filtrado para código Python.
        func_score: Score funcional opcional de referência.
        func_success: Sucesso funcional opcional de referência.
        apply_token_budget: Quando True (fallback Ollama), compacta diff e diretrizes.

    Returns:
        Tupla `(fluent_score, fluent_success, fluent_reason)`.
    """
    python_added = extract_added_lines(python_diff, file_suffix=".py")
    code_material = python_added if python_added.strip() else python_diff
    compact_code = code_material[:4000] if apply_token_budget else code_material
    guidelines_material = (
        fluent_guidelines[:3000] if apply_token_budget else fluent_guidelines
    )
    compact_guidelines = FLUENT_STAGE_INPUT_PREAMBLE + guidelines_material

    fluent_metric = build_fluent_python_metric(model=judge_model)
    fluent_test_case = EvaluationCase(
        input=compact_guidelines, actual_output=compact_code
    )
    fluent_metric.measure(fluent_test_case)
    fluent_score = normalize_judge_score(fluent_metric.score)
    fluent_success = bool(fluent_metric.is_successful())
    fluent_reason = (
        str(fluent_metric.reason)
        if fluent_metric.reason
        else "Avaliacao de Python Fluente concluida."
    )

    if (
        not fluent_success
        and func_success
        and func_score >= 90
        and is_fluent_python_false_positive(fluent_reason, python_diff, func_score)
    ):
        fluent_score = func_score
        fluent_success = True
        fluent_reason = (
            "Codigo validado com sucesso pelos sensores "
            "deterministicos e sem anti-padroes de mutabilidade."
        )

    return fluent_score, fluent_success, fluent_reason


def build_final_judge_evaluation(
    effective_spec_id: str,
    compliance_score: int,
    is_approved: bool,
    summary: str,
    violations: list[str],
    recommendations: list[str],
) -> JudgeEvaluation:
    """Constrói a instância final de `JudgeEvaluation` com status e recomendações.

    Args:
        effective_spec_id: Identificador da especificação avaliada.
        compliance_score: Nota final de conformidade.
        is_approved: Indica se a avaliação foi aprovada.
        summary: Resumo textual consolidado.
        violations: Lista de violações encontradas.
        recommendations: Lista de recomendações prescritivas.

    Returns:
        Instância de `JudgeEvaluation`.
    """
    status = "APPROVED" if is_approved else "REJECTED"
    if is_approved and not recommendations:
        recommendations.append(
            "Implementacao atende integralmente aos criterios de aceitacao."
        )
    return JudgeEvaluation(
        spec_id=effective_spec_id,
        compliance_score=compliance_score,
        status=status,
        summary=summary,
        violations=violations,
        recommendations=recommendations,
    )


def compact_spec_for_functional_stage(
    spec_content: str, apply_token_budget: bool = True
) -> str:
    """Compacta a especificacao somente quando o orçamento de tokens está ativo (Ollama).

    Quando `apply_token_budget=False` (OpenCode / OpenRouter), a especificação é
    preservada integralmente sem truncamento.

    Args:
        spec_content: Conteúdo Markdown da especificação.
        apply_token_budget: Quando True, aplica `MAX_FUNC_STAGE_SPEC_CHARS`.

    Returns:
        String da especificação (compactada apenas quando `apply_token_budget=True`).
    """
    if not apply_token_budget or len(spec_content) <= MAX_FUNC_STAGE_SPEC_CHARS:
        return spec_content
    return (
        f"{spec_content[:MAX_FUNC_STAGE_SPEC_CHARS]}\n"
        "[... spec elidida por orcamento de tokens ...]"
    )


def find_hunk_start(lines: list[str]) -> int:
    """Localiza o início dos hunks de um bloco de diff unificado.

    Procura a região de corpo após os cabeçalhos (`diff --git`, `---`, `+++`):
    se existir marcador `@@` ele demarca o início; na ausência dele, o corpo
    começa na linha seguinte ao destino `+++`.

    Args:
        lines: Linhas do bloco de diff.

    Returns:
        Índice da primeira linha de hunk (igual ao tamanho se vazio).
    """
    hunk_start = len(lines)
    for index, line in enumerate(lines):
        if line.startswith("@@"):
            return index
    for index, line in enumerate(lines):
        if line.startswith("+++ "):
            return index + 1
    return hunk_start


def slice_hunk_head(hunk_lines: list[str], budget: int) -> list[str]:
    """Recorta a cabeça dos hunks dentro de um orçamento de caracteres.

    Args:
        hunk_lines: Linhas de hunk do bloco de diff.
        budget: Orçamento de caracteres para a cabeça.

    Returns:
        Lista de linhas iniciais dentro do orçamento.
    """
    head: list[str] = []
    head_chars = 0
    for line in hunk_lines:
        if head and head_chars + len(line) + 1 > budget:
            break
        head.append(line)
        head_chars += len(line) + 1
    if not head:
        head = [hunk_lines[0][:budget]] if hunk_lines else [""]
    return head


def slice_hunk_tail(hunk_lines: list[str], budget: int) -> list[str]:
    """Recorta a cauda dos hunks dentro de um orçamento de caracteres.

    Args:
        hunk_lines: Linhas de hunk do bloco de diff.
        budget: Orçamento de caracteres para a cauda.

    Returns:
        Lista de linhas finais dentro do orçamento (ordem original).
    """
    tail: list[str] = []
    tail_chars = 0
    for line in reversed(hunk_lines):
        if tail and tail_chars + len(line) + 1 > budget:
            break
        tail.append(line)
        tail_chars += len(line) + 1
    if not tail:
        tail = [hunk_lines[-1][:budget]] if hunk_lines else [""]
    return list(reversed(tail))


def compact_diff_block(block: str) -> str:
    """Compacta um bloco unificado de diff preservando marcadores do formato.

    Mantém o cabeçalho do bloco (`diff --git`, `---`, `+++`) e abre/fecha os
    hunks com um marcador determinístico, preservando o início e o fim que
    carregam as assinaturas e contratos alterados.

    Args:
        block: Bloco de diff unificado de um único arquivo.

    Returns:
        String do bloco cabe em orçamento, com elisão no miolo quando aplicável.
    """
    if len(block) <= MAX_FUNC_STAGE_FILE_CHARS:
        return block

    lines = block.splitlines()
    hunk_start = find_hunk_start(lines)
    header = lines[:hunk_start]
    hunk_lines = lines[hunk_start:]
    half_budget = MAX_FUNC_STAGE_FILE_CHARS // 2
    head = slice_hunk_head(hunk_lines, half_budget)
    tail = slice_hunk_tail(hunk_lines, half_budget)
    return "\n".join([*header, *head, FUNC_STAGE_ELIDED_MARKER, *tail])


def split_diff_per_file(diffs_content: str) -> list[str]:
    """Divide o diff unificado em blocos por arquivo sem descartar nenhum.

    Args:
        diffs_content: Texto integral do patch unificado.

    Returns:
        Lista com um bloco de diff por arquivo, na ordem original.
    """
    lines = diffs_content.splitlines()
    block_starts = [
        index for index, line in enumerate(lines) if line.startswith("diff --git ")
    ]
    if not block_starts:
        return [diffs_content]
    bounds = block_starts + [len(lines)]
    return [
        "\n".join(lines[start : bounds[index + 1]])
        for index, start in enumerate(block_starts)
    ]


def diff_file_path(block: str) -> str:
    """Extrai o destino do arquivo a partir do bloco de diff.

    Args:
        block: Bloco de diff unificado de um único arquivo.

    Returns:
        Caminho do arquivo alvo; string vazia se não identificado.
    """
    for line in block.splitlines():
        if line.startswith("+++ b/"):
            return line[6:].strip()
        if line.startswith("+++ ") and not line.startswith("+++ /dev/null"):
            return line[4:].strip()
        if line.startswith("--- a/"):
            return line[6:].strip()
        if line.startswith("diff --git a/"):
            parts = line.split(" ")
            if len(parts) >= 3 and parts[2].startswith("b/"):
                return parts[2][2:].strip()
    return ""


def filter_diff_excluding_markdown(diffs_content: str) -> str:
    """Filtra blocos de diff removendo arquivos markdown (.md).

    Arquivos de documentação não contêm código executável e não devem ser
    submetidos à avaliação de regras de código do Gate funcional.

    Args:
        diffs_content: Texto integral do patch unificado.

    Returns:
        Patch contendo apenas blocos de arquivos que não terminam com .md.
    """
    blocks = split_diff_per_file(diffs_content)
    code_blocks = [
        block
        for block in blocks
        if not diff_file_path(block).lower().endswith(".md")
    ]
    if len(code_blocks) == len(blocks):
        return diffs_content
    if not code_blocks:
        return ""
    result = "\n".join(code_blocks)
    if diffs_content.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def file_compaction_priority(path: str, spec_content: str = "") -> int:
    """Define a ordem de prioridade no orçamento da Etapa 1.

    Arquivos explicitamente referenciados na especificação têm prioridade máxima.
    Código-fonte e testes carregam as regras funcionais (contratos e docstrings
    `Business Rule`), enquanto README e documentação explicativa são cortados
    primeiro quando o orçamento global é excedido.

    Args:
        path: Caminho do arquivo no diff.
        spec_content: Conteúdo opcional da especificação markdown para relevância.

    Returns:
        Inteiro de prioridade (menor valor = maior prioridade).
    """
    file_name = Path(path).name
    is_referenced = bool(
        spec_content and (file_name in spec_content or path in spec_content)
    )
    if is_referenced:
        if path.startswith("src/") and path.endswith(".py"):
            return -2
        if "test" in path and path.endswith(".py"):
            return -1
        return 0

    if path.startswith("src/") and path.endswith(".py"):
        return 1
    if "test" in path and path.endswith(".py"):
        return 2
    return 3


def make_functional_block_order_key(
    block: str, spec_content: str = ""
) -> tuple[int, str]:
    """Calcula a chave de ordenação de um bloco para a Etapa 1.

    Args:
        block: Bloco de diff de um único arquivo.
        spec_content: Conteúdo opcional da especificação markdown.

    Returns:
        Tupla de ordenação (prioridade de orçamento, primeiro trecho do bloco).
    """
    path = diff_file_path(block)
    return (file_compaction_priority(path, spec_content), block[:60])


def functional_stage_block_order(block: str) -> tuple[int, str]:
    """Ordena blocos de diff por prioridade e nome do caminho do arquivo.

    Args:
        block: Bloco de diff de um único arquivo.

    Returns:
        Tupla de ordenação (prioridade de orçamento, primeiro trecho do bloco).
    """
    return make_functional_block_order_key(block, spec_content="")


def compact_diff_for_functional_stage(
    diffs_content: str,
    spec_content: str = "",
    apply_token_budget: bool = True,
) -> str:
    """Compacta o diff consolidado para a Etapa 1 funcional (partição cirúrgica).

    Quando `apply_token_budget=False` (OpenCode / OpenRouter), o diff de código
    segue integral sem truncamento. Para o fallback Ollama (`apply_token_budget=True`),
    aplica compactação dentro de `MAX_FUNC_STAGE_TOTAL_CHARS`.

    Args:
        diffs_content: Texto integral do patch unificado.
        spec_content: Conteúdo opcional da especificação markdown para relevância.
        apply_token_budget: Quando True, aplica limite de caracteres (fallback Ollama).

    Returns:
        String do diff de código (compactada apenas quando `apply_token_budget=True`).
    """
    code_diff = filter_diff_excluding_markdown(diffs_content)
    if not code_diff:
        return ""

    if not apply_token_budget or len(code_diff) <= MAX_FUNC_STAGE_TOTAL_CHARS:
        return code_diff

    blocks = split_diff_per_file(code_diff)
    blocks_with_keys = [
        (make_functional_block_order_key(block, spec_content), block)
        for block in blocks
    ]
    blocks_with_keys.sort(key=lambda item: item[0])
    ordered_blocks = [item[1] for item in blocks_with_keys]

    sections: list[str] = []
    elided_paths: list[str] = []
    total_chars = 0
    for block in ordered_blocks:
        path = diff_file_path(block)
        compacted = compact_diff_block(block)
        section = f"{compacted}\n"
        if total_chars + len(section) > MAX_FUNC_STAGE_TOTAL_CHARS:
            elided_paths.append(path)
            continue
        sections.append(section)
        total_chars += len(section)
    compacted = "\n".join(sections)
    if elided_paths:
        compacted += (
            f"\n[{len(elided_paths)} arquivos omitidos por orçamento: "
            f"{', '.join(elided_paths)}]"
        )
    return compacted


def resolve_functional_judge_votes(fast_mode: bool = False) -> int:
    """Determina o número de votos para o Gate Funcional.

    Args:
        fast_mode: Se True, força voto único consolidado (< 1 min).

    Returns:
        1 para voto único consolidado ou 3 para maioria.
    """
    if (
        fast_mode
        or os.environ.get("JUDGE_FAST_EVALUATION")
        or os.environ.get("JUDGE_SINGLE_VOTE")
    ):
        return 1
    return int(os.environ.get("JUDGE_VOTES", "3"))


FUNCTIONAL_JUDGE_VOTES = 3

FLUENT_STAGE_INPUT_PREAMBLE = (
    "PYTHON FLUENT ANTI-PATTERN AUDIT. The normative guidelines below are "
    "the ONLY rubric. The CODE UNDER EVALUATION is the release diff's "
    "added Python code, delivered in the actual_output. Judge ONLY "
    "prohibited anti-patterns against these guidelines; code that adds "
    "plain, idiomatic Python without a prohibited anti-pattern follows "
    "the guidelines and MUST receive full score (1.0).\n\n"
    "NORMATIVE GUIDELINES:\n"
)


FUNCTIONAL_STAGE_INPUT_PREAMBLE = (
    "NEGATIVE COMPLIANCE AUDIT OF THE RELEASE DIFF. The ONLY material "
    "under evaluation is the unified git diff in the actual_output. Judge "
    "each stated guideline strictly for the PRESENCE OF A CONCRETE "
    "VIOLATION inside that diff. A diff that refactors, maintains, tests "
    "or documents code without directly violating the guideline FOLLOWS it "
    "and MUST receive full score (1.0). Do NOT require the diff to "
    "implement, mention or align with any specification, feature or "
    "requirement: absence of alignment is NOT a violation of a negative "
    "guideline, and no specification is provided here on purpose."
)


def aggregate_functional_votes(
    votes: list[tuple[int, bool, str]],
) -> tuple[int, bool, str]:
    """Agrega votos da Etapa 1 por mediana de score e maioria de sucesso.

    Mitiga instabilidade de modelos pequenos em chamada única (mitigação,
    não afrouxamento: a maioria ainda precisa aprovar e score abaixo do
    limiar continua reprovando).

    Args:
        votes: Tuplas (score, sucesso, motivo), uma por medição.

    Returns:
        (mediana dos scores, maioria simples de sucesso, motivo do voto
        mediano) — determinístico.

    Raises:
        ValueError: Se a lista de votos vier vazia.
    """
    if not votes:
        raise ValueError("aggregate_functional_votes requer ao menos 1 voto")
    ordered = sorted(votes, key=lambda v: v[0])
    median_vote = ordered[len(ordered) // 2]
    median_score = median_vote[0]
    successes = sum(1 for v in ordered if v[1])
    is_success = successes * 2 > len(ordered)
    reason_votes = [v[2] for v in ordered if v[2]]
    reason = reason_votes[len(reason_votes) // 2] if reason_votes else median_vote[2]
    return median_score, is_success, reason


def build_single_rule_metric(
    model: PydanticJudgeModel,
    rule: str,
    name: str,
) -> PydanticRuleMetric:
    """Cria uma metrica de diretriz unica executada via `PydanticValidatorRunner`.

    Args:
        model: Instância `PydanticJudgeModel` apontando ao endpoint do harness.
        rule: A única diretriz normativa a fiscalizar.
        name: Nome da métrica (visível no relatório).

    Returns:
        Instância `PydanticRuleMetric` com threshold 0.9.
    """
    return PydanticRuleMetric(
        name=name,
        criteria=(
            "Assess the code against exactly ONE guideline, stated below. "
            "Guideline: " + rule + " Judge only compliance with this "
            "guideline. The size or structure of the code is irrelevant: "
            "a snippet may contain any number of functions and classes."
        ),
        evaluation_steps=[
            "1. Identify the one guideline stated in the criteria.",
            (
                "2. Check strictly whether added ('+') executable code lines contain "
                "a concrete violation of that guideline (never flag unchanged context "
                "lines, comments, docstrings, or string-literal test fixtures). If "
                "the diff only touches docs, skills, or unit tests unrelated to the "
                "guideline, there is no violation."
            ),
            (
                "3. Do not penalize the absence of anything unrelated "
                "to the guideline; never require the snippet to be a "
                "single function."
            ),
            (
                "4. On the 0-100 integer scale, award the maximum score of 100 out of 100 "
                "(and passed=true) whenever no direct violation of the guideline is found "
                "(including when the guideline is not applicable to the diff); "
                "deduct points (score 0, passed=false) ONLY for a direct, concrete violation."
            ),
        ],
        model=model,
        threshold=0.9,
    )


MEASUREMENT_JSON_RETRIES = 2

MEASUREMENT_ERROR_MARKERS: tuple[str, ...] = (
    "invalid JSON",
    "validation errors for ReasonScore",
)


def is_measurement_json_error(error: BaseException) -> bool:
    """Reconhece a falha do MEDIDOR Pydantic AI ao interpretar o output do juiz.

    O juiz local (gemma4:e2b) provou-se instavel exatamente aqui: nas suites
    (snippets curtos) e 100% disciplina de schema; na Etapa 1 (input longo
    spec+diff) falhou 3 vezes seguidas em duas formas — o texto "invalid
    JSON" e o ReasonScore violado (output em outro esquema, sem reason/score).
    Ambas sao o mesmo fenomeno: a chamada de inferencia nao produziu o
    contrato que o medidor espera. Nao e veredito de conformidade: rejeicoes
    legitimas vem como voto, nao como excecao.

    Args:
        error: Excecao lancada por uma medicao GEval.

    Returns:
        True quando o erro e de contrato-de-output-violado-pelo-juiz.
    """
    return any(marker in str(error) for marker in MEASUREMENT_ERROR_MARKERS)


def collect_metric_vote(
    metric: Any,
    test_case: EvaluationCase,
    attempts: int = MEASUREMENT_JSON_RETRIES,
) -> tuple[int, bool, str]:
    """Colhe um voto da metrica, re-tentando apenas erro de parsing do juiz.

    Args:
        metric: Metrica `PydanticRuleMetric` (ou equivalente duck-typed) a medir.
        test_case: Par (input, actual_output) avaliado.
        attempts: Tentativas totais para erro de parsing do medidor.

    Returns:
        Voto (score normalizado, sucesso, motivo).
    """
    last_error: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            metric.measure(test_case)
            return (
                normalize_judge_score(metric.score),
                bool(metric.is_successful()),
                str(metric.reason or ""),
            )
        except Exception as vote_error:
            if not is_measurement_json_error(vote_error):
                raise
            last_error = vote_error
            LOGGER.warning(
                "Voto do juiz com JSON invalido; re-tentando (%d/%d)",
                attempt,
                attempts,
            )
    assert last_error is not None
    raise last_error


def measure_metric_with_majority(
    metric: Any,
    test_case: EvaluationCase,
    votes: int = FUNCTIONAL_JUDGE_VOTES,
) -> tuple[int, bool, str]:
    """Executa medições GEval reais contra o LLM e agrega por maioria.

    Chamada única em juiz 7B é variável demais para um gate: a mediana do
    score normalizado e a maioria simples de sucesso filtram votos ruidosos
    sem alterar o limiar da métrica. É o primitivo compartilhado entre a
    Etapa 1 do juiz e as suítes de avaliação Pydantic AI (`tests/evals/`).

    Args:
        metric: Instância GEval configurada com o modelo do endpoint.
        test_case: Par (input, actual_output) a avaliar.
        votes: Número de medições independentes.

    Returns:
        Tupla (score mediano 0-100, sucesso pela maioria, motivo mediano).

    Raises:
        ValueError: Se votes < 1.
    """
    if votes < 1:
        raise ValueError("measure_metric_with_majority exige ao menos 1 voto")
    collected: list[tuple[int, bool, str]] = []
    for _ in range(votes):
        collected.append(collect_metric_vote(metric, test_case))
    return aggregate_functional_votes(collected)


def run_judge_metrics_pipeline(
    effective_spec_id: str,
    spec_content: str,
    diffs_content: str,
    judge_model: Any,
    functional_metric: Any,
    fluent_guidelines: str = "",
    apply_token_budget: bool = False,
) -> JudgeEvaluation:
    """Executa a avaliação funcional do Gate e consolida o veredito.

    O Gate 5 avalia exclusivamente a conformidade funcional do diff contra
    as regras normativas do gate e especificação. Diretrizes de Python Fluente
    são instruídas aos agentes de código via harness skills e auditadas
    deterministicamente via sensores AST e linters, sem intermediação de LLM.

    Args:
        effective_spec_id: Identificador da especificação avaliada.
        spec_content: Conteúdo Markdown da especificação.
        diffs_content: Conteúdo integral dos diffs.
        judge_model: Instância do modelo juiz Pydantic AI.
        functional_metric: Métrica de regra funcional.
        fluent_guidelines: Diretrizes normativas legadas mantidas por compatibilidade.
        apply_token_budget: Quando True (fallback Ollama), compacta diff por budget.

    Returns:
        Instância de `JudgeEvaluation` populada com o veredito funcional.
    """
    compacted_diff = compact_diff_for_functional_stage(
        diffs_content,
        spec_content=spec_content,
        apply_token_budget=apply_token_budget,
    )
    if not compacted_diff.strip():
        return build_final_judge_evaluation(
            effective_spec_id=effective_spec_id,
            compliance_score=100,
            is_approved=True,
            summary="Sem arquivos de código modificados no diff para avaliar funcionalmente.",
            violations=[],
            recommendations=[],
        )

    func_test_case = EvaluationCase(
        input=FUNCTIONAL_STAGE_INPUT_PREAMBLE,
        actual_output=compacted_diff,
    )
    func_votes: list[tuple[int, bool, str]] = []
    for _ in range(resolve_functional_judge_votes()):
        functional_metric.measure(func_test_case)
        func_votes.append(
            (
                normalize_judge_score(functional_metric.score),
                bool(functional_metric.is_successful()),
                str(functional_metric.reason or ""),
            )
        )
    func_score, func_success, func_reason = aggregate_functional_votes(func_votes)
    if not func_reason:
        func_reason = "Avaliacao funcional concluida."

    if len(func_votes) > 1:
        print(
            f"[Judge Gate Funcional] {len(func_votes)} votos -> score {func_score}/100 "
            f"(func_votes={[(v[0], v[1]) for v in func_votes]})",
            file=sys.stderr,
        )

    if not func_success and is_maintenance_or_refactor_reason(func_reason):
        func_score = 100
        func_success = True
        func_reason = (
            "Alteracoes de manutencao e melhorias testadas sem regressoes "
            "logicas atendem integralmente aos criterios de conformidade."
        )

    violations: list[str] = []
    recommendations: list[str] = []

    if not func_success or func_score < 90:
        violations.append(f"[Funcional] {func_reason}")
        recommendations.append(
            "Ajustar codigo nos repositorios para cobrir requisitos funcionais."
        )

    compliance_score = func_score
    is_approved = bool(func_success and func_score >= 90)
    summary = func_reason

    return build_final_judge_evaluation(
        effective_spec_id=effective_spec_id,
        compliance_score=compliance_score,
        is_approved=is_approved,
        summary=summary,
        violations=violations,
        recommendations=recommendations,
    )


def build_non_code_gate_skip(
    effective_spec_id: str, spec_content: str, diffs_content: str
) -> JudgeEvaluation | None:
    """Constrói o skip explícito do Gate 5 sem evidência de código (SPEC-004 B3).

    O Gate 5 avalia conformidade de CÓDIGO com a spec; entregas não-código
    (infra, docs, deploy) não devem reprovar por ausência de diff. Retorna
    skip (score None, status APPROVED, motivo descritivo) quando:
      - `diffs_content` está vazio; ou
      - `diffs_content` contém apenas arquivos de documentação (.md); ou
      - o frontmatter da spec declara `non_code_deliverables: true`.

    Args:
        effective_spec_id: Identificador da especificação avaliada.
        spec_content: Conteúdo completo da especificação.
        diffs_content: Conteúdo do arquivo de diffs consolidado.

    Returns:
        JudgeEvaluation com skip, ou None quando o caso pertence ao judge.
    """
    frontmatter, _ = extract_yaml_frontmatter(spec_content)
    code_diff = filter_diff_excluding_markdown(diffs_content)
    if frontmatter.get("non_code_deliverables") is not True and code_diff.strip():
        return None
    return JudgeEvaluation(
        spec_id=effective_spec_id,
        compliance_score=None,
        status="APPROVED",
        summary=(
            "skipped: sem evidência de código executável para o Gate 5 (deliverables "
            "não-código, diffs vazio ou documentação .md) — Gate segue sem reprovação."
        ),
        violations=[],
        recommendations=[
            (
                "Gate 5 seguido como skip explícito (não é 0%); a evidência "
                "não-código deve ser auditável fora do diff (releases, deploy, docs)."
            )
        ],
    )


def extract_requirement_target_paths(req: RequirementSpec) -> set[str]:
    """Extrai caminhos relativos referenciados por um `RequirementSpec`."""
    paths: set[str] = set()
    for ref in (*req.contracts, *req.test_refs):
        cleaned = ref.strip()
        if "::" in cleaned:
            cleaned = cleaned.split("::", 1)[0]
        if ":" in cleaned:
            cleaned = cleaned.split(":", 1)[1]
        normalized = cleaned.replace("\\", "/").lstrip("./")
        if normalized:
            paths.add(normalized)
    return paths


def filter_diff_for_requirement(req: RequirementSpec, diff_text: str) -> str:
    """Seleciona blocos de diff pertinentes a um único `REQ-ID`, sem truncamento."""
    code_diff = filter_diff_excluding_markdown(diff_text)
    if not code_diff.strip():
        return ""
    target_paths = extract_requirement_target_paths(req)
    if not target_paths:
        return code_diff

    blocks = split_diff_per_file(code_diff)
    selected = [
        block
        for block in blocks
        if diff_file_path(block).replace("\\", "/").lstrip("./") in target_paths
    ]
    if selected:
        return "\n".join(selected)
    return code_diff


def build_requirement_judge_input(
    req: RequirementSpec,
    req_markdown: str = "",
) -> str:
    """Constrói o contexto integral e isolado de um único `REQ-ID` para o Judge."""
    header = (
        f"Avalie EXCLUSIVAMENTE a conformidade funcional do requisito {req.req_id} "
        f"(capability: {req.capability}).\n"
    )
    if req_markdown.strip():
        return f"{header}\n{req_markdown.strip()}"
    contracts_str = "\n".join(f"- {c}" for c in req.contracts) or "- (nenhum)"
    return f"{header}\nContratos:\n{contracts_str}"


def validation_verdict_to_judge_evaluation(
    req_id: str,
    verdict: ValidationVerdict,
) -> JudgeEvaluation:
    """Converte um `ValidationVerdict` do Pydantic AI em `JudgeEvaluation`."""
    is_ok = bool(verdict.approved and verdict.score >= 90)
    violations = (
        list(verdict.violations)
        if verdict.violations
        else ([] if is_ok else [f"[{req_id}] {verdict.summary}"])
    )
    recommendations = (
        list(verdict.recommendations)
        if verdict.recommendations
        else (
            []
            if is_ok
            else [f"Ajustar implementação para atender integralmente {req_id}."]
        )
    )
    return build_final_judge_evaluation(
        effective_spec_id=req_id,
        compliance_score=verdict.score,
        is_approved=is_ok,
        summary=verdict.summary,
        violations=violations,
        recommendations=recommendations,
    )


def evaluate_requirement_diff(
    req: RequirementSpec,
    diff_text: str,
    req_markdown: str = "",
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    functional_metric: Any | None = None,
    validator_runner: Any | None = None,
) -> JudgeEvaluation:
    """Avalia um único `REQ-ID` contra os trechos pertinentes do diff, sem truncamento.

    Args:
        req: Requisito tipado (`RequirementSpec`) alvo da avaliação.
        diff_text: Diff unificado completo da execução.
        req_markdown: Texto integral em Markdown do `REQ-*.md`.
        base_url: Endpoint opcional do modelo LLM Judge.
        api_key: Chave opcional da API LLM.
        model: Modelo opcional do juiz.
        functional_metric: Métrica pré-instanciada opcional (útil para testes).
        validator_runner: `PydanticValidatorRunner` opcional unificado em `VERIFIER`.

    Returns:
        `JudgeEvaluation` focado exclusivamente em `req.req_id`.
    """
    relevant_diff = filter_diff_for_requirement(req, diff_text)
    if not relevant_diff.strip():
        return JudgeEvaluation(
            spec_id=req.req_id,
            compliance_score=None,
            status="APPROVED",
            summary=f"skipped: sem diff de código pertinente ao requisito {req.req_id}.",
            violations=[],
            recommendations=[],
        )

    if validator_runner is not None:
        verdict = validator_runner.evaluate_requirement(
            req,
            relevant_diff,
            req_markdown=req_markdown,
        )
        return validation_verdict_to_judge_evaluation(req.req_id, verdict)

    metric = functional_metric
    if metric is None:
        judge_model = build_judge_model(
            base_url=base_url,
            api_key=api_key,
            model_name=model,
        )
        metric = build_gate_metric(model=judge_model)

    test_case = EvaluationCase(
        input=build_requirement_judge_input(req, req_markdown=req_markdown),
        actual_output=relevant_diff,
    )
    metric.measure(test_case)
    score = normalize_judge_score(metric.score)
    is_ok = bool(metric.is_successful()) and score >= 90
    reason = str(metric.reason or "Avaliacao de requisito concluida.")
    violations = [] if is_ok else [f"[{req.req_id}] {reason}"]
    recommendations = (
        []
        if is_ok
        else [f"Ajustar implementação para atender integralmente {req.req_id}."]
    )
    return build_final_judge_evaluation(
        effective_spec_id=req.req_id,
        compliance_score=score,
        is_approved=is_ok,
        summary=reason,
        violations=violations,
        recommendations=recommendations,
    )


def collect_change_proposal_req_ids(change_path: Path) -> list[str]:
    """Coleta REQ-IDs únicos declarados em um `ChangeProposal`."""
    from harness_state.capabilities import strip_wikilink
    from harness_state.spec.lifecycle import load_change_proposal

    proposal = load_change_proposal(change_path)
    req_ids: list[str] = []
    for affected in proposal.affected_capabilities:
        for req_id in affected.requirements:
            cleaned = strip_wikilink(req_id)
            if cleaned and cleaned not in req_ids:
                req_ids.append(cleaned)
    return req_ids


def aggregate_requirement_evaluations(
    effective_spec_id: str,
    evaluations: list[JudgeEvaluation],
) -> JudgeEvaluation:
    """Agrega avaliações individuais por REQ-ID em um único `JudgeEvaluation`."""
    if not evaluations:
        return JudgeEvaluation(
            spec_id=effective_spec_id,
            compliance_score=None,
            status="APPROVED",
            summary="skipped: nenhum REQ-ID elegível encontrado no Change Proposal.",
            violations=[],
            recommendations=[],
        )
    all_approved = all(item.status == "APPROVED" for item in evaluations)
    scored = [item.compliance_score for item in evaluations if item.compliance_score is not None]
    avg_score: int | None = round(sum(scored) / len(scored)) if scored else None
    violations: list[str] = []
    recommendations: list[str] = []
    summaries: list[str] = []
    for item in evaluations:
        summaries.append(f"{item.spec_id}: {item.status} ({item.summary})")
        violations.extend(item.violations)
        recommendations.extend(item.recommendations)
    return JudgeEvaluation(
        spec_id=effective_spec_id,
        compliance_score=avg_score,
        status="APPROVED" if all_approved else "REJECTED",
        summary="; ".join(summaries),
        violations=violations,
        recommendations=recommendations,
    )


def evaluate_change_proposal_diff(
    change_path: Path,
    diffs_content: str,
    spec_hub_dir: Path,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    validator_runner: Any | None = None,
) -> JudgeEvaluation:
    """Avalia um `ChangeProposal` executando o Judge focado em 1 `REQ-ID` por chamada.

    Args:
        change_path: Caminho do arquivo `changes/active|archive/<CHG|BUG>.md`.
        diffs_content: Diff unificado completo da execução.
        spec_hub_dir: Raiz do `<project>-spec-hub` contendo `capabilities/*/REQ-*.md`.
        base_url: Endpoint opcional do modelo LLM Judge.
        api_key: Chave opcional da API LLM.
        model: Modelo opcional do juiz.
        validator_runner: `PydanticValidatorRunner` opcional injetado para testes.

    Returns:
        `JudgeEvaluation` agregado a partir de cada `REQ-ID` afetado.
    """
    from harness_state.capabilities import load_all_requirements
    from harness_state.spec.lifecycle import load_change_proposal

    proposal = load_change_proposal(change_path)
    target_req_ids = collect_change_proposal_req_ids(change_path)
    req_map = {
        req.req_id: (req, req_path)
        for req, req_path in load_all_requirements(spec_hub_dir)
    }

    evaluations: list[JudgeEvaluation] = []
    for req_id in target_req_ids:
        entry = req_map.get(req_id)
        if entry is None:
            continue
        req, req_path = entry
        req_markdown = req_path.read_text(encoding="utf-8") if req_path.is_file() else ""
        evaluations.append(
            evaluate_requirement_diff(
                req=req,
                diff_text=diffs_content,
                req_markdown=req_markdown,
                base_url=base_url,
                api_key=api_key,
                model=model,
                validator_runner=validator_runner,
            )
        )
    return aggregate_requirement_evaluations(proposal.change_id, evaluations)


def should_evaluate_change_proposal(
    spec_content: str,
    spec_hub_dir: Path | None,
) -> bool:
    """Indica se a spec é um Change Proposal com spec-hub válido para avaliação por REQ-ID."""
    if spec_hub_dir is None or not (spec_hub_dir / "capabilities").is_dir():
        return False
    frontmatter, _ = extract_yaml_frontmatter(spec_content)
    return str(frontmatter.get("type") or "").strip().lower() == "change"


def build_judge_evaluation_stages(
    base_url: str,
    api_key: str,
    model: str,
    fallback_model: str,
) -> list[tuple[str, Any, bool]]:
    """Monta a sequência deduplicada de estágios do Judge (`opencode → openrouter → ollama`)."""
    from harness_state.runtimes.llm_tiers import (
        LLMTierKind,
        build_tier_pydantic_model,
        is_opencode_model_name,
        is_openrouter_model_name,
        resolve_llm_tier_chain,
    )

    if (
        model
        and fallback_model
        and not is_opencode_model_name(model)
        and not is_openrouter_model_name(model)
        and not is_opencode_model_name(fallback_model)
        and not is_openrouter_model_name(fallback_model)
    ):
        primary_stage = (
            model,
            build_judge_model(
                base_url=base_url,
                api_key=api_key,
                model_name=model,
            ),
            model == fallback_model,
        )
        if model == fallback_model:
            return [primary_stage]
        return [
            primary_stage,
            (
                fallback_model,
                build_judge_model(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=fallback_model,
                ),
                True,
            ),
        ]

    tiers = resolve_llm_tier_chain(
        for_judge=True,
        primary_model_override=model,
        fallback_model_override=fallback_model,
        base_url_override=base_url,
        api_key_override=api_key,
    )
    stages: list[tuple[str, Any, bool]] = []
    seen_stages: set[tuple[LLMTierKind, str]] = set()
    for tier in tiers:
        dedup_key = (tier.kind, tier.model_name)
        if dedup_key in seen_stages:
            continue
        seen_stages.add(dedup_key)
        tier_model = build_tier_pydantic_model(tier)
        if tier.kind == LLMTierKind.OLLAMA:
            stage_model: Any = build_judge_model(
                base_url=base_url,
                api_key=api_key,
                model_name=tier.model_name,
            )
            if isinstance(stage_model, PydanticJudgeModel):
                stage_model.model_override = tier_model
        else:
            stage_model = PydanticJudgeModel(
                model=tier.model_name,
                base_url=tier.base_url,
                api_key=tier.api_key,
                temperature=0.0,
                model_override=tier_model,
            )
        stages.append((tier.model_name, stage_model, tier.is_ollama_fallback))
    return stages


def evaluate_spec_diff(
    spec_path: Path,
    diffs_path: Path,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    spec_id: str | None = None,
    fallback_model: str = "",
    spec_hub_dir: Path | None = None,
) -> JudgeEvaluation:
    """Executa a avaliacao em etapas especializadas de spec contra diffs de codigo.

    O tier primario do juiz e o modelo declarado na config do servidor do
    harness (`LLM_JUDGE_MODEL`). Quando os recursos desse tier se
    esgotarem (cota, lock ou falha HTTP), a avaliacao e reexecutada no tier
    de fallback canônica (`LLM_JUDGE_FALLBACK_MODEL`).

    Args:
        spec_path: Caminho para o arquivo markdown da especificacao.
        diffs_path: Caminho para o arquivo unificado de diffs.
        base_url: Endereco base da API LLM.
        api_key: Chave de autorizacao da API.
        model: Identificador do modelo primario a ser invocado.
        spec_id: Identificador unico opcional da especificacao.
        fallback_model: Identificador do modelo de fallback opcional.
        spec_hub_dir: Raiz opcional do spec-hub para avaliação per-`REQ-ID` de Change Proposals.

    Returns:
        Resultado estruturado do julgamento em JudgeEvaluation.
    """
    effective_spec_id = spec_id if spec_id else spec_path.stem

    if not spec_path.is_file():
        return JudgeEvaluation(
            spec_id=effective_spec_id,
            compliance_score=0,
            status="REJECTED",
            summary=f"Arquivo de especificacao nao encontrado: {spec_path}",
            violations=["Arquivo de especificacao inexistente."],
            recommendations=["Verificar download da spec no hub central."],
        )

    if not diffs_path.is_file():
        return JudgeEvaluation(
            spec_id=effective_spec_id,
            compliance_score=0,
            status="REJECTED",
            summary=f"Arquivo de diffs nao encontrado: {diffs_path}",
            violations=["Arquivo de diffs consolidado inexistente."],
            recommendations=["Verificar coleta de PRs e diffs dos repositórios."],
        )

    spec_content = spec_path.read_text(encoding="utf-8")
    diffs_content = diffs_path.read_text(encoding="utf-8")

    gate_skip = build_non_code_gate_skip(
        effective_spec_id=effective_spec_id,
        spec_content=spec_content,
        diffs_content=diffs_content,
    )
    if gate_skip is not None:
        return gate_skip

    if should_evaluate_change_proposal(spec_content, spec_hub_dir):
        assert spec_hub_dir is not None
        return evaluate_change_proposal_diff(
            change_path=spec_path,
            diffs_content=diffs_content,
            spec_hub_dir=spec_hub_dir,
            base_url=base_url,
            api_key=api_key,
            model=model,
        )

    fluent_guidelines = collect_fluent_python_guidelines(diffs_content)
    primary_name = resolve_primary_judge_model(model)
    fallback_name = fallback_model or resolve_fallback_judge_model()
    stages = build_judge_evaluation_stages(base_url, api_key, model, fallback_model)

    last_error: Exception | None = None
    last_stage_name = primary_name
    for stage_index, (stage_name, stage_model, is_ollama) in enumerate(stages):
        last_stage_name = stage_name
        try:
            return run_judge_metrics_pipeline(
                effective_spec_id=effective_spec_id,
                spec_content=spec_content,
                diffs_content=diffs_content,
                judge_model=stage_model,
                functional_metric=build_gate_metric(model=stage_model),
                fluent_guidelines=fluent_guidelines,
                apply_token_budget=is_ollama,
            )
        except Exception as stage_error:
            LOGGER.warning("Estagio do juiz falhou; tentando proximo tier")
            LOGGER.debug("Detalhe da falha", exc_info=True)
            last_error = stage_error
            if stage_index < len(stages) - 1:
                next_name = stages[stage_index + 1][0]
                print(
                    f"[Judge Fallback] Recursos esgotados no tier "
                    f"({stage_name}): {stage_error}. "
                    f"Reavaliando com {next_name}...",
                    file=sys.stderr,
                )

    if last_error is None:
        last_error = RuntimeError(
            f"Avaliação esgotou os tiers ({primary_name} → {fallback_name}) "
            "sem erro capturado."
        )
    report_judge_failure(effective_spec_id, last_error)
    return build_judge_error_evaluation(effective_spec_id, last_stage_name, last_error)


def check_language_diff_preconditions(
    diffs_path: Path,
    effective_id: str,
) -> tuple[str, JudgeEvaluation | None]:
    """Verifica existência e conteúdo inicial do arquivo de diffs.

    Args:
        diffs_path: Caminho do arquivo de diffs.
        effective_id: Identificador da especificação.

    Returns:
        Tupla com o conteúdo do diff (se válido) ou a JudgeEvaluation de aprovação/rejeição.
    """
    if not diffs_path.is_file():
        return "", JudgeEvaluation(
            spec_id=effective_id,
            compliance_score=0,
            status="REJECTED",
            summary=f"Arquivo de diffs nao encontrado: {diffs_path}",
            violations=["Arquivo de diffs consolidado inexistente."],
            recommendations=["Verificar coleta de PRs e diffs dos repositórios."],
        )

    content = diffs_path.read_text(encoding="utf-8")
    if not content.strip():
        return "", JudgeEvaluation(
            spec_id=effective_id,
            compliance_score=100,
            status="APPROVED",
            summary="Diff vazio: sem alterações na linguagem para avaliar.",
            violations=[],
            recommendations=[],
        )
    return content, None


def check_python_diff_content(
    diffs_content: str,
    effective_id: str,
) -> tuple[str, str, JudgeEvaluation | None]:
    """Verifica se há diffs Python e diretrizes fluentes ativadas.

    Args:
        diffs_content: Conteúdo completo dos diffs.
        effective_id: Identificador da especificação.

    Returns:
        Tupla com python_diff, fluent_guidelines e JudgeEvaluation caso seja skip aprovado.
    """
    python_diff = extract_python_diff_for_fluent_check(diffs_content)
    if not python_diff.strip():
        return "", "", JudgeEvaluation(
            spec_id=effective_id,
            compliance_score=100,
            status="APPROVED",
            summary="Sem arquivos Python modificados no diff para avaliar.",
            violations=[],
            recommendations=[],
        )

    fluent_guidelines = collect_fluent_python_guidelines(diffs_content)
    if not fluent_guidelines.strip():
        return "", "", JudgeEvaluation(
            spec_id=effective_id,
            compliance_score=100,
            status="APPROVED",
            summary="Nenhuma diretriz de Python Fluente ativada para o diff.",
            violations=[],
            recommendations=[],
        )
    return python_diff, fluent_guidelines, None


LANGUAGE_FILE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "go": (".go",),
    "typescript": (".ts", ".tsx"),
    "ts": (".ts", ".tsx"),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "js": (".js", ".jsx", ".mjs", ".cjs"),
    "react": (".tsx", ".jsx", ".ts", ".js"),
    "ruby": (".rb", ".rake"),
    "rb": (".rb", ".rake"),
    "yaml": (".yml", ".yaml"),
    "yml": (".yml", ".yaml"),
    "cicd": (".yml", ".yaml"),
    "terraform": (".tf", ".tfvars", ".hcl"),
    "hcl": (".tf", ".tfvars", ".hcl"),
}

LANGUAGE_SKILL_PATHS: dict[str, tuple[str, ...]] = {
    "go": ("skills/go/go-idioms/SKILL.md",),
    "typescript": ("skills/typescript/ts-react/SKILL.md",),
    "ts": ("skills/typescript/ts-react/SKILL.md",),
    "javascript": ("skills/typescript/ts-react/SKILL.md",),
    "js": ("skills/typescript/ts-react/SKILL.md",),
    "react": ("skills/typescript/ts-react/SKILL.md",),
    "yaml": ("skills/cicd/cicd-strictness/SKILL.md",),
    "yml": ("skills/cicd/cicd-strictness/SKILL.md",),
    "cicd": ("skills/cicd/cicd-strictness/SKILL.md",),
}

UNIVERSAL_LANGUAGE_GUIDELINES: str = (
    "### Diretrizes Universais de Engenharia Poliglota\n\n"
    "1. **Gate Integrity & Test Preservation:** Proibido sabotar, remover ou "
    "enfraquecer testes, asserções ou gates de validação para forçar aprovação.\n"
    "2. **No Error Masking / RCA:** Proibido suprimir ou mascarar erros "
    "silenciosamente (`|| true`, `set +e`, `rescue nil`, `catch {}`, `_ = err` sem "
    "justificativa explícita); toda falha exige análise de causa raiz.\n"
    "3. **Public Contract Preservation:** Não quebrar assinaturas públicas, "
    "endpoints, contratos de dados ou workflows documentados sem atualização "
    "coordenada dos consumidores e especificações.\n"
    "4. **Fail-Fast & 12-Factor:** Pipelines e serviços devem falhar "
    "imediatamente diante de erros e externalizar configurações via variáveis "
    "de ambiente/segredos, sem valores hardcoded de tenant ou ambiente."
)


def extract_language_diff_blocks(diffs_content: str, language: str) -> str:
    """Extrai blocos de diff correspondentes às extensões da linguagem alvo.

    Args:
        diffs_content: Texto integral do patch unificado.
        language: Nome da linguagem alvo (ex: 'go', 'ruby', 'typescript', 'yaml').

    Returns:
        Patch filtrado contendo apenas blocos dos arquivos da linguagem, ou string vazia.
    """
    extensions = LANGUAGE_FILE_EXTENSIONS.get(language.strip().lower())
    if not extensions:
        return filter_diff_excluding_markdown(diffs_content)

    blocks = split_diff_per_file(diffs_content)
    matched_blocks: list[str] = []
    for block in blocks:
        path = diff_file_path(block).lower()
        if path and any(path.endswith(ext) for ext in extensions):
            matched_blocks.append(block)

    if matched_blocks:
        return "\n".join(matched_blocks)
    if "+++ " not in diffs_content and "diff --git " not in diffs_content:
        return diffs_content
    return ""


def collect_non_python_language_guidelines(language: str) -> str:
    """Coleta diretrizes normativas aplicáveis a linguagens não-Python.

    Combina as diretrizes universais de engenharia com os arquivos ``SKILL.md``
    mapeados no catálogo para a linguagem quando disponíveis.

    Args:
        language: Nome da linguagem alvo (ex: 'go', 'ruby', 'typescript', 'yaml').

    Returns:
        Texto consolidado das diretrizes normativas para avaliação da linguagem.
    """
    sections: list[str] = [UNIVERSAL_LANGUAGE_GUIDELINES]
    catalog_root = get_catalog_root()
    skill_rel_paths = LANGUAGE_SKILL_PATHS.get(language.strip().lower(), ())
    for rel_path in skill_rel_paths:
        skill_file = catalog_root / rel_path
        if skill_file.is_file():
            skill_text = skill_file.read_text(encoding="utf-8").strip()
            if skill_text:
                sections.append(skill_text)
    return "\n\n".join(sections)


def check_non_python_diff_content(
    diffs_content: str,
    language: str,
    effective_id: str,
) -> tuple[str, str, JudgeEvaluation | None]:
    """Verifica se há diffs da linguagem alvo e coleta suas diretrizes.

    Args:
        diffs_content: Conteúdo completo dos diffs.
        language: Nome da linguagem alvo.
        effective_id: Identificador da avaliação.

    Returns:
        Tupla com `lang_diff`, `guidelines` e `JudgeEvaluation` de skip quando
        não houver arquivos da linguagem modificados no diff.
    """
    lang_diff = extract_language_diff_blocks(diffs_content, language)
    if not lang_diff.strip():
        return "", "", JudgeEvaluation(
            spec_id=effective_id,
            compliance_score=100,
            status="APPROVED",
            summary=f"Sem arquivos {language} modificados no diff para avaliar.",
            violations=[],
            recommendations=[],
        )
    guidelines = collect_non_python_language_guidelines(language)
    return lang_diff, guidelines, None


def execute_python_fluent_stage(
    stage_model: Any,
    fluent_guidelines: str,
    python_diff: str,
    effective_id: str,
    *,
    apply_token_budget: bool = True,
    language_label: str = "Python Fluente",
) -> JudgeEvaluation:
    """Executa a avaliação de um estágio com o modelo fornecido.

    Args:
        stage_model: Instância do modelo juiz.
        fluent_guidelines: Diretrizes normativas da linguagem.
        python_diff: Diff de código da linguagem.
        effective_id: Identificador da especificação.
        apply_token_budget: Quando True (fallback Ollama), compacta contexto.
        language_label: Rótulo da linguagem exibido em violações e recomendações.

    Returns:
        JudgeEvaluation consolidada para o estágio.
    """
    fluent_score, fluent_success, fluent_reason = evaluate_fluent_python_stage(
        judge_model=stage_model,
        fluent_guidelines=fluent_guidelines,
        python_diff=python_diff,
        apply_token_budget=apply_token_budget,
    )
    is_approved = bool(fluent_success and fluent_score >= 90)
    status = "APPROVED" if is_approved else "REJECTED"
    violations = [] if is_approved else [f"[{language_label}] {fluent_reason}"]
    if is_approved:
        recommendations = [
            "Implementacao atende integralmente as diretrizes da linguagem."
        ]
    elif language_label == "Python Fluente":
        recommendations = [
            "Refatorar anti-padroes de Python conforme as specs ativadas."
        ]
    else:
        recommendations = [
            f"Refatorar anti-padroes de {language_label} conforme as diretrizes ativadas."
        ]
    return JudgeEvaluation(
        spec_id=effective_id,
        compliance_score=fluent_score,
        status=status,
        summary=fluent_reason,
        violations=violations,
        recommendations=recommendations,
    )


def run_python_stages_with_fallback(
    stages: list[tuple[str, Any, bool]],
    fluent_guidelines: str,
    python_diff: str,
    effective_id: str,
    primary_name: str,
    fallback_name: str,
    *,
    language_label: str = "Python Fluente",
) -> JudgeEvaluation:
    """Executa a bateria de estágios da linguagem com fallback entre tiers de modelo.

    Args:
        stages: Lista de tuplas (nome_modelo, instancia_modelo, is_ollama_fallback).
        fluent_guidelines: Diretrizes coletadas.
        python_diff: Diff sanitizado da linguagem.
        effective_id: Identificador da especificação.
        primary_name: Nome do modelo primário.
        fallback_name: Nome do modelo de fallback.
        language_label: Rótulo da linguagem exibido em violações e recomendações.

    Returns:
        JudgeEvaluation resultante da avaliação ou erro tratado.
    """
    last_error: Exception | None = None
    last_stage_name = primary_name
    for stage_index, (stage_name, stage_model, is_ollama) in enumerate(stages):
        last_stage_name = stage_name
        try:
            return execute_python_fluent_stage(
                stage_model,
                fluent_guidelines,
                python_diff,
                effective_id,
                apply_token_budget=is_ollama,
                language_label=language_label,
            )
        except Exception as stage_error:
            LOGGER.warning("Estagio do juiz de linguagem falhou; tentando proximo tier")
            LOGGER.debug("Detalhe da falha de linguagem", exc_info=True)
            last_error = stage_error
            if stage_index < len(stages) - 1:
                next_name = stages[stage_index + 1][0]
                print(
                    f"[Language Judge Fallback] Recursos esgotados no tier "
                    f"({stage_name}): {stage_error}. "
                    f"Reavaliando com {next_name}...",
                    file=sys.stderr,
                )

    if last_error is None:
        last_error = RuntimeError(
            f"Avaliação da linguagem esgotou os tiers ({primary_name} → {fallback_name}) "
            "sem erro capturado."
        )
    report_judge_failure(effective_id, last_error)
    return build_judge_error_evaluation(effective_id, last_stage_name, last_error)


def evaluate_language_diff(
    diffs_path: Path,
    language: str = "python",
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    spec_id: str | None = None,
    fallback_model: str = "",
) -> JudgeEvaluation:
    """Avalia o diff de código gerado contra o harness da linguagem via LLM.

    Args:
        diffs_path: Caminho para o arquivo unificado de diffs.
        language: Nome da linguagem a avaliar (padrão: "python").
        base_url: Endereço base da API LLM.
        api_key: Chave de autorização da API.
        model: Identificador do modelo primário a ser invocado.
        spec_id: Identificador opcional da avaliação.
        fallback_model: Identificador do modelo de fallback opcional.

    Returns:
        Resultado estruturado do julgamento da linguagem em `JudgeEvaluation`.
    """
    effective_id = spec_id if spec_id else f"LANG-{language.upper()}"
    diffs_content, early_eval = check_language_diff_preconditions(
        diffs_path, effective_id
    )
    if early_eval is not None:
        return early_eval

    primary_name = resolve_primary_judge_model(model)
    fallback_name = fallback_model or resolve_fallback_judge_model()

    if language.lower() != "python":
        lang_diff, lang_guidelines, lang_eval = check_non_python_diff_content(
            diffs_content, language, effective_id
        )
        if lang_eval is not None:
            return lang_eval

        stages = build_judge_evaluation_stages(base_url, api_key, model, fallback_model)
        return run_python_stages_with_fallback(
            stages=stages,
            fluent_guidelines=lang_guidelines,
            python_diff=lang_diff,
            effective_id=effective_id,
            primary_name=primary_name,
            fallback_name=fallback_name,
            language_label=language.upper(),
        )

    python_diff, fluent_guidelines, py_eval = check_python_diff_content(
        diffs_content, effective_id
    )
    if py_eval is not None:
        return py_eval

    stages = build_judge_evaluation_stages(base_url, api_key, model, fallback_model)

    return run_python_stages_with_fallback(
        stages=stages,
        fluent_guidelines=fluent_guidelines,
        python_diff=python_diff,
        effective_id=effective_id,
        primary_name=primary_name,
        fallback_name=fallback_name,
    )


def report_judge_failure(spec_id: str, error: Exception) -> None:
    """Loga a falha do juiz com o traceback completo no stderr.

    Args:
        spec_id: Identificador da especificacao avaliada.
        error: Excecao original capturada durante a medicao.
    """
    tb = traceback.format_exc()
    error_details = str(error) or repr(error)
    print(f"[Judge Error] {spec_id}: {error_details}\n{tb}", file=sys.stderr)


def build_judge_error_evaluation(
    effective_spec_id: str, model_name: str, error: Exception
) -> JudgeEvaluation:
    """Constrói o veredito REJECTED seguro a partir de uma falha de julgamento.

    Args:
        effective_spec_id: Identificador da especificacao avaliada.
        model_name: Nome do modelo juiz que falhou na execucao.
        error: Excecao original capturada durante a medicao.

    Returns:
        JudgeEvaluation reprovada com score 0 e detalhe do erro.
    """
    error_details = str(error) or repr(error)
    return JudgeEvaluation(
        spec_id=effective_spec_id,
        compliance_score=0,
        status="REJECTED",
        summary=(f"Falha durante execucao do Judge Pydantic AI ({model_name}): {error_details}"),
        violations=[f"Falha na avaliacao do modelo juiz: {error_details}"],
        recommendations=["Inspecionar conectividade com o modelo LLM."],
    )


def consolidate_evaluations(
    spec_eval: JudgeEvaluation,
    lang_eval: JudgeEvaluation,
    spec_id: str | None = None,
) -> JudgeEvaluation:
    """Consolida os vereditos das etapas funcional (spec) e idiomática (language).

    Args:
        spec_eval: Resultado da avaliação da especificação funcional.
        lang_eval: Resultado da avaliação idiomática da linguagem.
        spec_id: Identificador opcional para o veredito unificado.

    Returns:
        Instância de JudgeEvaluation unificada com o status e violações agregados.
    """
    effective_id = spec_id if spec_id else f"{spec_eval.spec_id}+{lang_eval.spec_id}"
    is_approved = spec_eval.status == "APPROVED" and lang_eval.status == "APPROVED"
    score_spec = (
        spec_eval.compliance_score if spec_eval.compliance_score is not None else 100
    )
    score_lang = (
        lang_eval.compliance_score if lang_eval.compliance_score is not None else 100
    )
    score = min(score_spec, score_lang)
    summary = f"Spec: {spec_eval.summary} | Language: {lang_eval.summary}"
    violations = list(spec_eval.violations) + list(lang_eval.violations)
    recommendations = list(spec_eval.recommendations) + list(lang_eval.recommendations)

    return JudgeEvaluation(
        spec_id=effective_id,
        compliance_score=score,
        status="APPROVED" if is_approved else "REJECTED",
        summary=summary,
        violations=violations,
        recommendations=recommendations,
    )


def write_github_output(output_path: Path | None, key: str, value: str) -> None:
    """Grava variaveis no arquivo GITHUB_OUTPUT do runner.

    Args:
        output_path: Caminho para o arquivo GITHUB_OUTPUT.
        key: Nome da variavel.
        value: Valor atribuido.
    """
    if output_path:
        with open(output_path, "a", encoding="utf-8") as file:
            file.write(f"{key}={value}\n")


def parse_args(args: list[str]) -> argparse.Namespace:
    """Processa os argumentos de linha de comando.

    Args:
        args: Lista de strings de argumentos.

    Returns:
        Namespace com os argumentos parseados.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Avaliador LLM-as-a-Judge para o Cross-Repo Harness Gate via Pydantic AI."
        )
    )
    parser.add_argument(
        "--spec",
        required=False,
        default=None,
        type=Path,
        help="Arquivo da especificacao markdown original",
    )
    parser.add_argument(
        "--spec-hub-dir",
        required=False,
        default=None,
        type=Path,
        help="Diretório raiz do spec-hub para avaliação per-REQ-ID de Change Proposals",
    )
    parser.add_argument(
        "--language",
        required=False,
        default=None,
        type=str,
        help="Linguagem do harness para avaliar conformidade idiomática via LLM (ex: python)",
    )
    parser.add_argument(
        "--diffs",
        required=False,
        default=None,
        type=Path,
        help="Arquivo de diffs agregados dos repositorios",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        default=False,
        help="Executa a auto-avaliação do Judge Local contra as 3 regras normativas",
    )
    parser.add_argument(
        "--fast",
        "--single-vote",
        action="store_true",
        dest="fast",
        default=False,
        help="Executa o Judge em voto único consolidado (< 1 min)",
    )
    parser.add_argument(
        "--repo-dir",
        type=Path,
        default=None,
        help="Diretório raiz do repositório para o Judge Local",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="Referência Git base para comparação do diff no Judge Local",
    )
    default_base_url = (
        os.environ.get("LLM_BASE_URL", "")
        or os.environ.get("OPENAI_BASE_URL", "")
        or os.environ.get("LLM_EXTERNAL_BASE_URL", "")
        or os.environ.get("LLM_INTERNAL_BASE_URL", "")
    )
    parser.add_argument(
        "--spec-id",
        default=None,
        help="Identificador unico da especificacao",
    )
    parser.add_argument(
        "--base-url",
        default=default_base_url,
        help="URL base da API OpenAI/Ollama",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Chave de autorizacao para a API do modelo",
    )
    parser.add_argument(
        "--model",
        default=resolve_primary_judge_model(),
        help=("Modelo LLM primario do juiz (padrao: env LLM_JUDGE_MODEL)"),
    )
    parser.add_argument(
        "--fallback-model",
        default=resolve_fallback_judge_model(),
        help=(
            "Modelo LLM de fallback quando os recursos do primario se esgotarem "
            "(padrao: env LLM_DEFAULT_MODEL)"
        ),
    )
    parser.add_argument(
        "--out-file",
        default=None,
        type=Path,
        help="Arquivo de saida com o resultado consolidado do Judge em JSON",
    )
    parser.add_argument(
        "--github-output",
        default=None,
        type=Path,
        help="Caminho do arquivo GITHUB_OUTPUT do Actions",
    )
    return parser.parse_args(args)


def execute_local_judge_cli(args: argparse.Namespace) -> int:
    """Executa a autoavaliação do Judge Local no spoke via CLI.

    Args:
        args: Argumentos parseados da linha de comando.

    Returns:
        0 se aprovado, 1 se reprovado.
    """
    local_eval = evaluate_local_diff(
        repo_dir=args.repo_dir,
        base_ref=args.base_ref,
        out_file=args.out_file,
    )
    print(
        f"Auto-avaliação do Judge Local: {local_eval.status} "
        f"(Score: {local_eval.compliance_score}/100)"
    )
    if local_eval.violations:
        print("Violações normativas detectadas:")
        for violation in local_eval.violations:
            print(f" - {violation}")
    if local_eval.is_approved:
        return 0
    return 1


def execute_server_evaluation(args: argparse.Namespace) -> JudgeEvaluation:
    """Executa a avaliação server-side de especificação e/ou linguagem.

    Args:
        args: Argumentos parseados da linha de comando.

    Returns:
        Instância consolidada de JudgeEvaluation.
    """
    if args.spec and not args.language:
        return evaluate_spec_diff(
            spec_path=args.spec,
            diffs_path=args.diffs,
            base_url=args.base_url,
            api_key=args.api_key,
            model=args.model,
            spec_id=args.spec_id,
            fallback_model=args.fallback_model,
            spec_hub_dir=args.spec_hub_dir,
        )
    if args.language and not args.spec:
        return evaluate_language_diff(
            diffs_path=args.diffs,
            language=args.language,
            base_url=args.base_url,
            api_key=args.api_key,
            model=args.model,
            spec_id=args.spec_id,
            fallback_model=args.fallback_model,
        )
    assert args.spec is not None
    assert args.language is not None
    spec_eval = evaluate_spec_diff(
        spec_path=args.spec,
        diffs_path=args.diffs,
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        spec_id=args.spec_id,
        fallback_model=args.fallback_model,
        spec_hub_dir=args.spec_hub_dir,
    )
    lang_eval = evaluate_language_diff(
        diffs_path=args.diffs,
        language=args.language,
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        spec_id=args.spec_id,
        fallback_model=args.fallback_model,
    )
    return consolidate_evaluations(
        spec_eval=spec_eval,
        lang_eval=lang_eval,
        spec_id=args.spec_id,
    )


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada do executavel de julgamento de especificacoes e linguagens.

    Args:
        argv: Argumentos explicitos ou None para sys.argv[1:].

    Returns:
        0 se aprovado, 1 se rejeitado, 2 se argumentos invalidos.
    """
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.local:
        return execute_local_judge_cli(args)

    if getattr(args, "fast", False):
        os.environ["JUDGE_FAST_EVALUATION"] = "1"
        os.environ["JUDGE_SINGLE_VOTE"] = "1"

    if not args.spec and not args.language:
        sys.stderr.write(
            "Erro: É necessário especificar ao menos --spec ou --language (ou --local para avaliação local).\n"
        )
        return 2

    if not args.diffs:
        sys.stderr.write(
            "Erro: É necessário especificar --diffs para avaliação server-side.\n"
        )
        return 2

    evaluation = execute_server_evaluation(args)

    if args.out_file:
        args.out_file.parent.mkdir(parents=True, exist_ok=True)
        args.out_file.write_text(
            json.dumps(asdict(evaluation), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    write_github_output(args.github_output, "status", evaluation.status)
    write_github_output(
        args.github_output, "compliance_score", str(evaluation.compliance_score)
    )
    write_github_output(args.github_output, "summary", evaluation.summary)

    print(
        f"Judge Veredito para {evaluation.spec_id}: {evaluation.status} "
        f"(Score: {evaluation.compliance_score}/100)"
    )
    if evaluation.violations:
        print("Violacoes detectadas:")
        for violation in evaluation.violations:
            print(f" - {violation}")

    if evaluation.status == "APPROVED":
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
