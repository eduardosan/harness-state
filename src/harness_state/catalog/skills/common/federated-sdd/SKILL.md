---
name: federated-sdd
description: >
  Orquestra o ciclo de vida de desenvolvimento federado guiado por Living Capability Specs
  integrado ao Superpowers (brainstorming, writing-plans, TDD, systematic-debugging) via
  `harness-mcp` e CLI `harness`, garantindo múltiplos agentes isolados no Claude e Gemini
  e heurística LLM `opencode -> openrouter -> ollama` (budget apenas no Ollama).
---

# Federated Spec-Driven Development (SDD) com Superpowers

Ponte operacional entre **Superpowers** e a **Plataforma Federada SDD** (`harness-state` + `agentic-flywheel`), conforme `docs/architecture/federated-sdd-platform.md` e `docs/architecture/bug-lifecycle-sdd-flow.md`.

## 1. Princípios Inegociáveis

1. **Superpowers, Workspace Sync & Control Plane Único:** Execute `workspace-sync` (`harness workspace sync` ou MCP `workspace_sync`) antes de qualquer agente e inicie sempre por `using-superpowers` → `hub-orchestration`. Use `harness-mcp` (12 tools) ou CLI `harness` para todas as transições determinísticas.
2. **Múltiplos Agentes Isolados (Obrigatório em Claude & Gemini):**
   - **Claude Code:** delegue via tool `Agent`/`Task` para os subagentes `.claude/agents/harness-*.md` (`harness-navigator`, `harness-spec-architect`, `harness-test-engineer`, `harness-rca-investigator`, `harness-coder`, `harness-idiom-reviewer`, `harness-verifier`).
   - **Gemini / Antigravity:** delegue via `invoke_subagent` (com `EnableWriteTools=false` para papéis `READ_ONLY` e `EnableWriteTools=true` para `SPEC_ARCHITECT`, `TEST_ENGINEER`, `CODER`) usando `harness-mcp::get_role_brief`.
3. **Failover LLM & Budget de Tokens:** Todos os agentes e o Judge usam **`opencode -> openrouter -> ollama`**. O limite/compactação de tokens (`ROLE_TOKEN_BUDGETS` / `MAX_FUNC_STAGE_*`) aplica-se **exclusivamente** ao fallback `ollama`; nos demais modelos não há limite de tokens.
4. **Living Capability Specs (SSOT):** Estado vigente em `<project>-spec-hub/capabilities/<id>/` e deltas em `changes/active/<CHG|BUG-ID>.md` → `changes/archive/`. Spokes recebem apenas `.harness/spec-lock.json` read-only.
5. **Governança de Prompts (Langfuse SSOT):** Sempre declare `prompts:` no frontmatter (`prompts: []` se sem impacto LLM). Pull prévio em `.harness/langfuse-ssot/`, `draft` durante a onda e promoção atômica para `production` no Gate 5.
6. **4 Travas Determinísticas + Judge:** Traceability (`@pytest.mark.spec` via AST), Contract-to-AST, Fail-First (`Red → Green`) e AST Drift antecedem o `PydanticValidatorRunner` (`FunctionalRuleBattery`, maioria de 3 votos, zero DeepEval).
7. **Proteção Git:** Nunca commite/push na `main` nem crie tags. Abra sempre PR via `gh pr create`.

## 2. Sequência de Execução

- **Features (`CHG-XXX`):** siga `sdd-workflow` (`init → propose/plan → implement → verify → gate → consolidate`).
- **Bugs (`BUG-XXX`):** siga `bug-workflow` (`harness bug logs` → `plan` Tipo A/B → `TEST_ENGINEER` Red → `RCA_INVESTIGATOR` isolado + `escape_stage` → `CODER` Green + anti-drift → `VERIFIER` → `harness bug finish` → `harness learn synthesize`).
- **Verificação pré-PR (antes de abrir ou fechar o PR):** revise o diff com as skills da linguagem (`fluent-python` + `python-style`, `go-idioms`, `ts-react`, `tdd-workflow`, `cicd-strictness`, `harness-judge-verification`), garanta `just verify` 100% verde, faça `git push -u origin <branch>` e abra PR via `gh pr create` com `Closes #<issue>`. Proibido `git tag`.
- **Compatibilidade legado (`SPEC-XXX`):** `harness spec plan --spec specs/SPEC-XXX-<slug>.md`, `harness spec fanout` (H3), `harness spec refine`, `harness spec sync-hub`, branch `spec/SPEC-XXX-<slug>`, onde `brainstorming` indicaria `docs/superpowers/specs/`, grave em `<project>-spec-hub/specs/SPEC-XXX.md` (`SPEC-XXX-<slug>.md`), atualize `capability.yaml` e declare `prompts:` com `target_repo`, `symbol` (ou `prompts: []` + `§3.5`).
