---
name: bug-workflow
description: >
  Fluxo canônico unificado de resolução de bugs guiado por Living Capability Specs:
  logs via WIF (< 500ms), ancoragem `code_owners -> capability + REQ-ID`,
  `changes/active/BUG-XXX.md`, classificação Tipo A vs Tipo B, bloqueio anti-drift,
  TDD Fail-First (`@spec` + `@bug`), RCA isolada (`harness-rca-investigator` + `escape_stage`),
  ondas compostas, labels `bug:*`, failover `opencode -> openrouter -> ollama` e `harness learn synthesize`.
---

# Fluxo Canônico Unificado de Bugs (`harness bug` + Living Capability Specs)

Alinhado a `docs/architecture/bug-lifecycle-sdd-flow.md` e `docs/architecture/federated-sdd-platform.md`.

## 1. Princípios Inegociáveis

1. **Superpowers & Simetria CLI ↔ `harness-mcp`:** Inicie com `using-superpowers` → `systematic-debugging` → `test-driven-development`. Use a CLI `harness bug` e `harness-mcp` para todas as transições determinísticas.
2. **Orquestração Multi-Agente Real (Claude & Gemini):** Delegue cada papel isolado com `get_role_brief`:
   - **Claude Code:** `Agent`/`Task` com `.claude/agents/harness-*.md` (`harness-navigator`, `harness-spec-architect`, `harness-test-engineer`, `harness-rca-investigator`, `harness-coder`, `harness-idiom-reviewer`, `harness-verifier`).
   - **Gemini / Antigravity:** `invoke_subagent` (`EnableWriteTools=false` para papéis `READ_ONLY`, inclusive `RCA_INVESTIGATOR`).
3. **Failover LLM & Budget de Tokens:** Todos os agentes e o Judge seguem **`opencode -> openrouter -> ollama`**. O limite/compactação de tokens aplica-se **somente** no fallback `ollama`.
4. **Logs via WIF (`< 500ms`):** Consulte `harness bug logs` usando `manifest.yaml::cloud_environments` e grave **somente** o trecho curado (`--cloud-log`) em `BUG-XXX.md` / Issue.
5. **Ancoragem & Classificação Formal:** Todo bug vira `changes/active/BUG-XXX.md` ancorado em `capability` + `REQ-ID` via `code_owners`, classificado como **Tipo A (`type_a_violation`)** ou **Tipo B (`type_b_spec_gap`, exige Gate 2 humano)**.
6. **Anti-Drift:** Alterar contrato público durante um bug Tipo A é bloqueado — exige promoção explícita para Tipo B + Gate 2.
7. **TDD Fail-First (`@spec` + `@bug`):** `TEST_ENGINEER` gera teste com `@pytest.mark.spec("REQ-...")`, `@pytest.mark.bug("ISSUE-...")` e docstring `Business Rule:`, comprovando falha `Red` antes de editar `src/`.
8. **RCA Isolada (Sem Mascaramento):** Somente `RCA_INVESTIGATOR` carrega `rca_guidelines.md` (esporadicidade, Ishikawa 6 eixos, 5 Porquês e `escape_stage`). Proibido `except: pass`, `try...except` aninhados ou `|| true`.

## 2. Labels Canônicas (`bug:*`)

`bug:planned` → `bug:triage-needed` → `bug:ready` (gatilho) → `bug:reproducing` → `bug:reproduced` / `bug:repro-failed` → `bug:spec-approval-needed` (Tipo B) → `bug:fixing` → `bug:wave-merged` / `bug:frozen` (multi-onda) → `bug:resolved` → fechada na última onda.

## 3. Comandos Canônicos

```bash
# 1. Logs curados via WIF (< 500ms)
harness bug logs --container <c> --since 1h --severity ERROR --out /tmp/curated_log.json

# 2. Bug Intake (ancora em capability + REQ-ID e gera changes/active/BUG-XXX.md)
harness bug plan --prompt "<sintoma>" --cloud-log /tmp/curated_log.json

# 3. Gatilho canônico & execução multi-agente
harness bug ready <ISSUE-ID>
harness bug verify-repro tests/unit/test_<bug>.py
harness bug run <ISSUE-ID>
harness bug rca <ISSUE-ID>

# 4. Branch canônica (single-wave ou multi-onda: agent/bug-issue-{N}-w{W}-{slug}) e PR
git push -u origin agent/bug-issue-<N>-<slug>
gh pr create --title "fix(<escopo>): ..." --body "... Fixes #<issue> Ref: BUG-XXX"

# 5. Fechamento transacional (preserva FROZEN em onda intermediária; consolida na última)
harness bug finish <ISSUE-ID> --pr <NUM> --escape-stage <stage> --ishikawa-axis "<eixo>" --root-cause "<cat>" --prevention "<acao>"

# 6. Melhoria contínua (Prioridades 1 -> 4)
harness learn synthesize --days 7
```

- **Antes de abrir ou fechar o PR:** execute as skills da linguagem (`fluent-python` + `python-style`, `go-idioms`, `ts-react`, `tdd-workflow`, `cicd-strictness`, `harness-judge-verification`) e garanta `just verify` verde. Proibido criar/enviar tags (`git tag`).
- **Logs WIF & Reconciliação (`roles/logging.viewer`):** **Cenário A** (alterar spec + Gate 2), **Cenário B** (nova spec + Gate 2), **Cenário C** (spec vigente preservada); declare `prompts:` com `symbol` e `§3.5` (Langfuse SSOT) quando houver impacto LLM.
