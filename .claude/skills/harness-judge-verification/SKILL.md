---
name: harness-judge-verification
description: >
  Protocolo de verificação pré-PR e pré-release: 4 travas determinísticas seguidas pelo
  LLM-as-a-Judge `PydanticValidatorRunner` (`FunctionalRuleBattery`, maioria de 3 votos,
  failover `opencode -> openrouter -> ollama`, budget de tokens apenas no fallback `ollama`,
  zero DeepEval), tools MCP `run_sensors`/`validate_diff`, `just judge-local` e override HITL
  auditável (`judge_override_reason`) exclusivo em `workflow_dispatch`.
---

# Harness Judge Verification (`PydanticValidatorRunner`)

Alinhado a `docs/architecture/federated-sdd-platform.md` §3.4 e §4.4.

## 1. As 4 Travas Determinísticas (Obrigatórias Antes do Judge)

O julgamento probabilístico **só executa depois** que todas as 4 travas determinísticas passam 100%:
1. **Traceability Gate:** `harness cap check-traceability --req REQ-...` (scan AST de `@pytest.mark.spec("REQ-...")`).
2. **Contract-to-AST Gate:** `harness cap verify-contracts` (AST real vs `contracts` da capability).
3. **Fail-First Proof:** teste `@pytest.mark.spec` falha antes (`Red`) e passa depois (`Green`).
4. **AST Drift Sensor:** `harness cap check-drift` (`CONTRACT_DRIFT` e `UNOWNED_CODE`).

## 2. As 3 Regras Normativas (`FunctionalRuleBattery` — Zero DeepEval)

1. **Integridade de Testes e Gates (`Gate Integrity & Test Preservation`):** sem `assert True`/`assert 1`, sem `@pytest.mark.skip` injustificado, sem `|| true`/`set +e`.
2. **Proibição de Mascaramento (`No Error Masking`):** sem `except: pass` ou silenciamento sem tratamento/log/re-raise; RCA antes de corrigir.
3. **Preservação de Contratos Públicos (`Public Contract Preservation`):** sem quebrar assinaturas públicas sem Change Proposal / ciclo de depreciação.

## 3. Heurística de Modelos & Budget de Tokens

- Todos os agentes e o Judge (`PydanticValidatorRunner` / `harness_state.judge`) seguem estritamente **`opencode -> openrouter -> ollama`**.
- A compactação/limite de tokens (`MAX_FUNC_STAGE_*` / `ROLE_TOKEN_BUDGETS`) é aplicada **somente** quando o estágio ativo é o fallback **`ollama`**. Nos tiers `opencode` e `openrouter` (bem como Claude e Gemini), spec e diff seguem integrais sem truncamento.

## 4. Execução Local (`just judge-local` / `harness-mcp`)

```bash
just judge-local
# ou:
uv run harness judge --local
```

No Chat/IDE via `harness-mcp`, use `run_sensors(repo_dir, files?)` e `validate_diff(repo_dir, req_ids?, diff?)`.
Em caso de violação, corrija a causa raiz estrutural antes de abrir o PR.

## 5. Gate Pré-Release (`PydanticValidatorRunner`) e Override HITL Auditável

- O `reusable-tag-evaluation.yml` / `reusable-cross-repo-gate.yml` executam **`PydanticValidatorRunner`** (`AgentRole.VERIFIER`, `pydantic-ai-slim[openai]` com `PromptedOutput` e `FunctionalRuleBattery`: 3 `PydanticRuleMetric` negativas com **maioria de 3 votos**, failover `opencode -> openrouter -> ollama` — **zero DeepEval**).
- Em `release.yml` (`reusable-release.yml` / `reusable-flywheel-release.yml`), o *escape hatch* HITL **`judge_override_reason`** é aceito **exclusivamente** via `workflow_dispatch` (ignorado em pushes automáticos) com registro de auditoria (`::warning::`).
