---
name: hub-orchestration
description: >
  Skill canônica de operação no Spec Hub (incluindo Slack Bot e agentes de arquitetura).
  Define como refinar specs e bugs, governar prompts de IA (Langfuse SSOT) e executar
  os comandos da CLI `harness` sempre guiado pelo Superpowers.
---

# Orquestração no Spec Hub (`harness` CLI + Superpowers)

Esta skill orienta qualquer agente (inclusive o **Slack Bot**) que opera no repositório **Spec Hub** (`<project>-spec-hub`) para planejar, refinar e despachar especificações, defeitos e prompts do ecossistema.

## 1. Regras Base de Operação no Hub

1. **Sempre com Superpowers:**
   - Invoque `using-superpowers` em toda sessão.
   - Para concepção e refinamento de **specs**, siga `brainstorming` + `writing-plans` + `federated-sdd`.
   - Para triagem e refinamento de **bugs**, siga `systematic-debugging` + `test-driven-development` + `bug-workflow`.
   - Antes de declarar qualquer etapa concluída, aplique `verification-before-completion`.
2. **Sincronização Prévia em `main`:**
   - Antes de iniciar qualquer nova spec ou bug, atualize o Spec Hub e todos os pacotes locais para a última versão da branch `main` (`git checkout main && git pull --ff-only origin main`).
3. **Contexto do Projeto Ativo:**
   - Consulte sempre `AGENTS.md`, `manifest.yaml`, `specs/SPEC-TEMPLATE.md`, `specs/prompts/rca_guidelines.md` (quando existir) e as specs já existentes em `specs/` antes de propor IDs ou decisões arquiteturais.

## 2. Fluxo de Spec e Prompts via CLI (`harness spec`)

1. **Concepção e Refinamento Semântico:**
   - Alinhe requisitos, decisões de design, contratos de interface, ondas (`wave: 1` libs/SDKs, `wave: 2` serviços/agentes) e critérios Gherkin antes de disparar execução.
   - Estruture toda Spec Mestre em `specs/SPEC-XXX-<slug>.md` obedecendo integralmente ao formato de `specs/SPEC-TEMPLATE.md`.
   - Ao refinar uma spec, **reescreva e consolide** as seções afetadas diretamente no Markdown (nunca apenas anexe notas soltas deixando perguntas antigas ou contradições intactas).
2. **Governança Obrigatória de Prompts (SPEC-PROMPT-01 / Langfuse SSOT):**
   - Sempre que a spec envolver agentes de IA ou alterações em prompts/instruções de LLM, declare formalmente os prompts no frontmatter (`prompts:`) e na seção `§3.5`.
   - Durante a execução da onda (`harness spec run`), salve o prompt localmente e como `draft` no Langfuse; ao encerrar (`harness spec finish` / Gate 5), promova atomicamente para `production`.
3. **Execução pela CLI do Harness:**
   ```bash
   # Planejamento e fan-out topológico
   harness spec plan specs/SPEC-XXX-<slug>.md --dir specs --manifest manifest.yaml --ci
   # Refinamento via CLI
   harness spec refine SPEC-XXX --prompt "<ajustes>" --manifest manifest.yaml --ci
   # Aprovação (Gate 2), execução autônoma e fechamento (Gate 5)
   harness spec approve SPEC-XXX
   harness spec run SPEC-XXX --agent pydantic-coder
   harness spec finish SPEC-XXX
   ```

## 3. Fluxo de Bug via CLI (`harness bug`)

1. **Triagem e Refinamento (`bug-workflow` + `systematic-debugging`):**
   - Colete evidências/logs (`harness bug logs`), identifique spoke e capacidade DDD, exija RCA (Ishikawa + 5 Porquês) e contrato de teste fail-first (`Business Rule:`).
   - Se o bug afetar prompts de IA, declare os prompts impactados (`--prompts`) para governança no Langfuse.
2. **Execução pela CLI do Harness:**
   ```bash
   harness bug plan --prompt "<sintomas e contexto>"
   harness bug ready <ISSUE-ID>
   harness bug run <ISSUE-ID> --agent pydantic-coder
   harness bug rca <ISSUE-ID>
   harness bug finish <ISSUE-ID>
   ```
