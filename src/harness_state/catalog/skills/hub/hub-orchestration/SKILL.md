---
name: hub-orchestration
description: >
  MANDATÓRIO em qualquer fluxo de spec, mudança, planejamento ou atualização guiada por spec
  (no Spec Hub, spokes, Antigravity/Gemini, Claude Code ou Slack Bot). Garante Living Capability Specs,
  orquestração multi-agente real (subagentes isolados), heurística LLM `opencode -> openrouter -> ollama`
  (budget apenas no fallback ollama), governança de prompts (Langfuse SSOT), `harness-mcp` e simetria CLI.
---

# Orquestração no Spec Hub (`harness-mcp` + CLI `harness` + Multi-Agente)

Esta skill orienta qualquer agente operando no **Spec Hub** (`<project>-spec-hub`) — a Fonte Única da Verdade (SSOT) no GitHub com cockpit visual no Obsidian (Git-Backed Vault).

## 1. Disciplina Base (MCP-First + Multi-Agente + LLM Tiers)

1. **Superpowers, Workspace Sync e Simetria CLI ↔ `harness-mcp`:**
   - Execute `workspace-sync` (`harness workspace sync` ou tool MCP `workspace_sync`) como Passo 0 antes de qualquer execução de agente para manter instruções, skills multi-linguagem, subagentes e configs MCP atualizados na raiz do workspace.
   - Invoque `using-superpowers` no início de toda sessão.
   - Use **`harness-mcp`** (`harness mcp serve`, 12 tools) ou a CLI **`harness`** para toda descoberta, validação e transição de estado — **nunca** simule manualmente gates, lockfiles, Redis, WIF ou Langfuse.
   - **Fronteira de Desacoplamento:** 100% das regras, schemas, papéis, Language Packs e sensores vivem em `harness-state`; `agentic-flywheel` é exclusivamente execução/deploy.
2. **Orquestração Multi-Agente Real Obrigatória (Claude Code & Gemini/Antigravity):**
   - **Proibido** executar papéis especialistas inline no coordenador. Sempre delegue via `harness-mcp::get_role_brief(role, change_path, ...)`:
     - **Claude Code:** invoque a tool `Agent` / `Task` com os subagentes nativos em `.claude/agents/harness-*.md` (`subagent_type`: `harness-navigator`, `harness-spec-architect`, `harness-test-engineer`, `harness-rca-investigator`, `harness-coder`, `harness-idiom-reviewer`, `harness-verifier`).
     - **Gemini / Antigravity:** invoque `invoke_subagent` (ou `define_subagent` + `invoke_subagent`) com `EnableWriteTools=false` para papéis `READ_ONLY` (`NAVIGATOR`, `RCA_INVESTIGATOR`, `IDIOM_REVIEWER`, `VERIFIER`) e `EnableWriteTools=true` apenas para `SPEC_ARCHITECT`, `TEST_ENGINEER`, `CODER`.
3. **Heurística de Modelos LLM & Orçamento de Tokens:**
   - Todos os agentes e o Judge seguem estritamente a cadeia de failover **`opencode -> openrouter -> ollama`**.
   - O orçamento/compactação de tokens (`ROLE_TOKEN_BUDGETS` / `MAX_FUNC_STAGE_*`) é aplicado **exclusivamente** no fallback **`ollama`**. Nos demais modelos (OpenCode, OpenRouter, Claude, Gemini) não há limite de tokens (`Token Budget: unlimited`).
4. **Sincronização Prévia e Branch Dedicada:**
   - Antes de planejar, sincronize o Spec Hub e os spokes na `main` (`git checkout main && git pull --ff-only origin main`).
   - Toda mudança nasce em branch dedicada (`change/<CHG|BUG-ID>` ou `feat/...`) — **nunca** edite, commite ou dê push na `main` e **nunca** crie/envie tags.
5. **Estrutura Canônica do `<project>-spec-hub` (Living Capability Specs):**
   - `manifest.yaml` (repositórios, linguagens, `depends_on`, `cloud_environments`)
   - `catalog.yaml` (`capability_dag`, `repo_dag` — auto-gerado) e `Dashboard.base` (Obsidian Base — auto-gerado)
   - `products/*.md` (frontmatter YAML + `[[wikilinks]]`)
   - `capabilities/<id>/<id>.md` + `capabilities/<id>/REQ-*.md` (estado vigente: `depends_on_capabilities`, `code_owners`, `contracts`, `drift`, `capability_hotspot`)
   - `changes/active/<CHG|BUG-ID>.md` → `changes/archive/` (delta temporário consolidado no Gate 5)
   - `specs/archive/` (histórico legado congelado; migração *boy scout*)
   - **Spokes não recebem cópias Markdown editáveis:** apenas `.harness/spec-lock.json` read-only gerado no dispatch.

## 2. Fluxo Top-Down (Features — `CHG-XXX`)

1. **Descoberta (`harness-navigator`, `READ_ONLY`):** `cap_tree()` / `cap_get(id)` (`harness cap tree|show`).
2. **Proposta (`harness-spec-architect`, `WRITE_SPECS`):** `propose_change(cap_id, intent, change_type)` (`harness cap change <id> "<intent>"`) gerando `changes/active/CHG-XXX.md` com `prompts:` (ou `prompts: []` + `§3.5`).
3. **Ondas Topológicas Compostas:** DAG `(capability, repo)`, ciclos fail-fast, `release_gate: true` em fronteiras cross-repo, `WAVE_MERGED → FROZEN` em ondas intermediárias.
4. **Execução Multi-Agente Isolada (`get_role_brief`):**
   - `harness-test-engineer` (`tests/`, `@pytest.mark.spec("REQ-...")`, `Business Rule:`, prova `Red`)
   - `harness-coder` (`src/`, Language Pack dinâmico via `spec_router.py`, sensores até `Green`)
   - `harness-idiom-reviewer` (condicional, `READ_ONLY`, grupos `A`–`E`, máx. 2 voltas para `must`)
   - `harness-verifier` (`READ_ONLY`: 4 travas determinísticas + `PydanticValidatorRunner` em `opencode -> openrouter -> ollama`)
5. **Fechamento Transacional (Gate 5):** consolida delta em `capabilities/`, arquiva em `changes/archive/`, regenera `catalog.yaml` + `Dashboard.base`, promove prompts `draft → production` no Langfuse e fecha Issues.

## 3. Fluxo Bottom-Up (Bugs — `BUG-XXX`)

Siga `bug-workflow`: `harness bug logs` (WIF `< 500ms`) → `harness cap change <cap> "<sintoma>" --change-type bug` / `harness bug plan` → classificação **Tipo A** (regressão) vs **Tipo B** (lacuna, exige Gate 2) → `harness-test-engineer` (`Red` + `@spec` + `@bug`) → `harness-rca-investigator` isolado (Ishikawa + 5 Porquês + `escape_stage`) → `harness-coder` (anti-drift bloqueia promoção silenciosa Tipo A → B) → `harness-verifier` → `harness bug finish` → `harness learn synthesize`.

## 4. Governança de Prompts (Langfuse SSOT)

- Declare sempre `prompts:` no frontmatter de `CHG|BUG-XXX.md` (`prompts: []` se sem impacto LLM).
- Pull prévio em `.harness/langfuse-ssot/`, atualização de fallback local + versão `draft` durante a onda e promoção atômica para `production` no Gate 5.

## 5. Entregáveis no GitHub

- **Antes de concluir qualquer PR (antes de abrir ou fechar):** revise o diff com as skills da linguagem (`fluent-python` + `python-style`, `go-idioms`, `ts-react`, `tdd-workflow`, `cicd-strictness`, `harness-judge-verification`), `just verify` verde, `git push -u origin <branch>` e `gh pr create` com `Closes #<issue>` / `Fixes #<issue>`. Proibido criar/enviar tags (`git tag`).
- **Compatibilidade legado (`SPEC-XXX`):** `harness spec plan --spec specs/SPEC-XXX-<slug>.md`, `harness spec update` (`frozen_tasks`), descoberta `SPEC-011` (`score >= 0.8`), fan-out `H3` (`harness spec fanout`), Gates `Gate 1` a `Gate 4` (`Score >= 90`), branch `spec/SPEC-XXX-<slug>`, `docs/superpowers/specs/` → `<project>-spec-hub/specs/SPEC-XXX.md` (`SPEC-XXX-<slug>.md`), sync de `capabilities/<id>/capability.yaml` pelo **mesmo agente autor**, e frontmatter `prompts:` declarando `name`, `target_repo`, `file`, `symbol`, `description` (ou `prompts: []` + `§3.5`).
