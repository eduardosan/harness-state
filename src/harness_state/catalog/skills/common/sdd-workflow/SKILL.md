---
name: sdd-workflow
description: >
  Fluxo canônico de Spec-Driven Development (SDD) Capability-First e as 6 atividades
  simétricas (`init`, `propose/plan`, `implement`, `verify`, `gate`, `consolidate`) via
  `harness-mcp` e CLI `harness` (`harness-state`), com subagentes isolados e failover LLM
  `opencode -> openrouter -> ollama` (budget apenas no Ollama).
---

# Spec-Driven Development (SDD) — Capability-First (`harness`)

Alinhado a `docs/architecture/federated-sdd-platform.md`.

## As 6 Atividades Canônicas Simétricas (MCP ↔ CLI ↔ Cloud CT 109)

1. **`init`:**
   - Execute `workspace-sync` (`harness workspace sync --path .` ou MCP `workspace_sync`) antes de qualquer agente para atualizar instruções, skills multi-linguagem, subagentes e configs MCP na raiz do workspace.
   - `harness install --path . [--ci] [--no-superpowers] [--workspace-only]` (instala skills, `.claude/agents/harness-*.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` e sensores) e `harness mcp config --format opencode|mcp-json`.
   - Sincronize o Spec Hub e spokes na `main` e crie branch dedicada (`change/<CHG|BUG-ID>` ou `feat/...`).
2. **`propose / plan`:**
   - Invoque `using-superpowers` → `hub-orchestration` → `brainstorming`.
   - Delegue **`NAVIGATOR`** (`harness-navigator` / `invoke_subagent` read-only) para `cap_tree()` / `cap_get(id)`.
   - Delegue **`SPEC_ARCHITECT`** (`harness-spec-architect` / `invoke_subagent` write-specs) para criar delta em `<project>-spec-hub/changes/active/CHG-XXX.md` via `propose_change` / `harness cap change <cap-id> "<intenção>" --change-type feature` (com `prompts:` ou `prompts: []` + `§3.5`).
   - Calcula ondas compostas `(capability, repo)`, grava `.harness/spec-lock.json` read-only nos spokes e registra estado no Redis.
   - **Gate 2:** revisão e aprovação do PR em `changes/active/`.
3. **`implement` (Subagentes Isolados Obrigatórios):**
   - Nunca execute papéis especialistas inline. No **Claude Code**, use `Agent`/`Task` com `.claude/agents/harness-*.md`; no **Gemini/Antigravity**, use `invoke_subagent` com `get_role_brief`.
   - **`TEST_ENGINEER`** (`Red`, `@pytest.mark.spec`, `Business Rule:`) → **`CODER`** (Language Pack via `spec_router.py` até `Green`).
   - Se precisar alterar contrato público, invoque `propose_spec_amendment` (nunca edite `.harness/spec-lock.json`).
4. **`verify`:**
   - Execute `just verify`, `harness cap check-traceability`, `harness cap verify-contracts`, `harness cap check-drift` e **`IDIOM_REVIEWER`** condicional (`READ_ONLY`, grupos `A`–`E`).
   - Revise o diff com as skills da linguagem (`fluent-python` + `python-style`, `go-idioms`, `ts-react`, `tdd-workflow`, `cicd-strictness`, `harness-judge-verification`).
5. **`gate`:**
   - **4 Travas Determinísticas** (`Traceability`, `AST ↔ contracts`, `Fail-First`, `AST Drift`) → **`VERIFIER`** (`PydanticValidatorRunner`, `FunctionalRuleBattery`, maioria de 3 votos, failover **`opencode -> openrouter -> ollama`**; budget/compactação de tokens **somente** no fallback `ollama`).
   - **Gate 3:** revisão e merge humano do PR (`gh pr create` com `Closes #<issue>`). Ondas intermediárias transicionam para `WAVE_MERGED → FROZEN`.
6. **`consolidate` (Gate 5):**
   - Na onda final: consolida todas as `affected_capabilities`, arquiva `changes/active/CHG-XXX.md` em `changes/archive/`, regenera `catalog.yaml` + `Dashboard.base`, promove prompts `draft → production` no Langfuse e fecha Issues.

## Proteções Absolutas
- Proibido escrever, commitar ou dar push na `main` e proibido criar/enviar tags (`git tag`).
- Para bugs, siga a skill `bug-workflow`.
- **Antes de abrir ou fechar o PR:** execute as skills de linguagem (`fluent-python` + `python-style`, `go-idioms`, `ts-react`, `tdd-workflow`, `cicd-strictness`, `harness-judge-verification`), `git push -u origin <branch>` e `gh pr create` com `Closes #<issue>`. Legado `SPEC-XXX`: `harness spec plan --spec specs/SPEC-XXX-<slug>.md`, `<project>-spec-hub/specs/SPEC-XXX.md`, `capability.yaml`, branch `spec/SPEC-XXX-<slug>`, `target_repo:` / `symbol` em `prompts:` (ou `prompts: []` + `§3.5`).
