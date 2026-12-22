---
name: hub-orchestration
description: >
  MANDATÓRIO em qualquer fluxo de spec, `spec-run`, planejamento ou atualização guiada por spec
  (no Spec Hub, spokes, Antigravity, Claude Code ou Slack Bot). Garante descoberta prévia SPEC-011
  para evitar duplicação de specs, sincronia de capacidades DDD (products/, capabilities/, specs/),
  governança de prompts (Langfuse SSOT) e simetria estrita com a CLI `harness`.
---

# Orquestração no Spec Hub (`harness` CLI + Superpowers)

Esta skill orienta qualquer agente (inclusive o **Slack Bot**) operando no **Spec Hub** (`<project>-spec-hub`) — a Fonte Única da Verdade (SSOT) do ecossistema federado.

## 1. Disciplina Base do Hub (Superpowers + Sync + DDD)

1. **Sempre com Superpowers e Simetria CLI:**
   - Invoque `using-superpowers` no início de toda sessão.
   - **Simetria Estrita CLI vs. Agente Direto:** Qualquer agente operando diretamente no Hub (incluindo Antigravity e Slack Bot) **DEVE** invocar a CLI `harness` (`harness spec` / `harness bug`) para todas as transições de estado e efeitos colaterais determinísticos (descoberta `SPEC-011`, fan-out H3, Redis, WIF logs, Langfuse e fechamento transacional), garantindo comportamento idêntico ao da CLI.
   - **Features/Specs (Top-Down):** `brainstorming` ➔ `writing-plans` ➔ `federated-sdd` ➔ `sdd-workflow`.
   - **Bugs/Anomalias (Bottom-Up):** `systematic-debugging` ➔ `test-driven-development` ➔ `bug-workflow`.
   - **Antes de concluir qualquer etapa:** `verification-before-completion`.
2. **Sincronização Prévia em `main` e Branch de Planejamento:**
   - **Antes de iniciar o planejamento** de qualquer nova spec ou bug, garanta que o Spec Hub **e todos os repositórios/pacotes listados no `manifest.yaml`** estejam clonados, na branch `main` e atualizados via `git checkout main && git pull --ff-only origin main`.
   - **Branch de Planejamento Obrigatória no Hub:** Jamais deixe uma spec nova ou editada untracked/suja na `main` do Spec Hub — crie/use imediatamente uma branch dedicada (`git checkout -b spec/SPEC-XXX-<slug>`) a partir da `main` atualizada.
3. **Hierarquia DDD em 4 Camadas do Hub:**
   - `products/<product-id>.yaml` (Core Domains de Clientes)
   - `capabilities/<capability-id>/capability.yaml` (`scope`, `supported_products`, `ubiquitous_language`, `context_map`, `runtime_contracts`, `implemented_specs`)
   - `specs/SPEC-XXX-<slug>.md` (Spec Mestre — SSOT)
   - `<spoke>/specs/<spec_id>.md` (Sub-spec cirúrgica gerada por `harness spec fanout` com filtragem H3)
   - Leia sempre `AGENTS.md`, `manifest.yaml`, `specs/SPEC-TEMPLATE.md`, `specs/prompts/rca_guidelines.md` e `specs/SPEC-*.md` antes de decidir IDs ou arquitetura.

## 2. Fluxo de Spec e Prompts via CLI (`harness spec` — Top-Down + SPEC-011)

1. **Descoberta Prévia Obrigatória Antes de Criar Nova Spec (SPEC-011):**
   - **Nunca crie uma nova `SPEC-XXX.md` sem antes inspecionar todas as specs existentes em `specs/SPEC-*.md`** (título, `capability`, `bounded_context`, contratos §3 e corpo semântico).
   - **Regra de Decisão (`SpecDiscoveryEngine`):**
     - **Similaridade Alta (`score >= 0.8`):** Evoluir a spec existente (`harness spec update <SPEC-ID> --prompt "<ajustes>"` ou `harness spec refine <SPEC-ID>`) — proibido fragmentar criando spec duplicada.
     - **Similaridade Média (`0.5 <= score < 0.8`):** Consultar explicitamente o operador (HITL): `[1] Evoluir SPEC-XXX existente` ou `[2] Criar nova spec independente`.
     - **Similaridade Baixa (`score < 0.5`):** Criar nova spec sequencial (`SPEC-YYY-<slug>.md`) a partir de `specs/SPEC-TEMPLATE.md`.
2. **Concepção, Evolução Contínua (Living Specs) e Refinamento Semântico:**
   - Estruture toda Spec Mestre em `specs/SPEC-XXX-<slug>.md` obedecendo `specs/SPEC-TEMPLATE.md`:
     - Frontmatter obrigatório: `spec_id`, `title`, `product`, `capability`, `scope` (`platform` | `product-specific`), `bounded_context`, `origin_module`, `target_repositories` (`repo`, `wave: 1|2`, `role`), `prompts` (quando envolver IA/LLM) e `status`.
     - Estruture `## 2. Escopo e Repositórios Afetados` e `## 3. Contratos de Interface` com **subseções H3 por repositório** para permitir o fan-out cirúrgico e o sync-back sem corromper outros spokes.
     - Inclua `§3.1` (Viabilidade Técnica / Spike Wave 0 quando experimental), `§3.5` (Governança de Prompts), `## 4. Critérios de Aceitação (Gherkin)` (`Dado / Quando / Então`) e `## 5. Plano de Rollout e Compatibilidade SemVer`.
   - Ao evoluir ou refinar uma spec existente, **reescreva e consolide** as seções afetadas diretamente no Markdown (nunca apenas anexe notas brutas no rodapé), preservando tarefas concluídas como **congeladas (`frozen_tasks`)** e atualizando `spec_version` em SemVer (`PATCH` texto, `MINOR` novas tarefas/ondas, `MAJOR` quebra de contrato com migração).
3. **Os 4 Gates Humanos Obrigatórios + Gate 5 e Sync de Capacidades (SPEC-011):**
   - **Gate 1:** Criação de novo repositório (`[y/N]` ou Environment Approval).
   - **Gate 2:** Aprovação da Spec (`harness spec approve` ou PR Merge no Hub). **Obrigatório no Gate 2 (SPEC-011):** o **mesmo agente autor** da spec deve avaliar e atualizar `capabilities/<capability_id>/capability.yaml` (linguagem ubíqua, `context_map`, contratos e `specs: APPROVED`) e `products/<product_id>.yaml` quando aplicável.
   - **Gate 3:** Code Review e Merge do PR em cada spoke (Cross-Repo Gate **Score >= 90/100**, proibido merge direto na `main`).
   - **Gate 4:** Retomada humana quando sensores (`just verify`) quebrarem.
   - **Gate 5:** Fechamento transacional (`harness spec finish`) com promoção atômica de prompts para `production` no Langfuse e sincronização de `runtime_contracts`/`implemented_specs`.
4. **Execução pela CLI (`6 Atividades Canônicas: init ➔ plan ➔ resume ➔ verify ➔ gate ➔ sync-hub`):**
   ```bash
   harness install --path <hub_ou_spoke> --with-superpowers
   harness spec plan --spec specs/SPEC-XXX-<slug>.md --specs-dir specs --manifest manifest.yaml
   harness spec update SPEC-XXX --prompt "<evolução>" --specs-dir specs
   harness spec refine SPEC-XXX --prompt "<ajustes>" --manifest manifest.yaml --ci
   harness spec approve SPEC-XXX --specs-dir specs
   harness spec run SPEC-XXX --agent pydantic-coder
   harness spec sync-hub
   harness spec finish SPEC-XXX
   harness map-all --spec-hub-dir .
   harness audit --spec-hub-dir . --mask-sensitive-data
   ```

## 3. Fluxo de Bug via CLI (`harness bug` — Bottom-Up)

1. **Bug Intake & Triagem Cross-Repo (`bug-workflow` + `systematic-debugging`):**
   - Bug gera **Issue (SSOT)** — **não** cria nova spec antes da RCA.
   - Consulte logs diretamente via WIF (`roles/logging.viewer`, `< 500ms`) em loop iterativo (`harness bug logs --since/--start/--end/--filter`) e selecione apenas a evidência curada (`--cloud-log`).
   - Se o spoke for incerto, abra Issue de Triagem no Hub (`bug:triage-needed`) e resolva via `capabilities/` + `manifest.yaml`.
   - Após RCA (Ishikawa + 5 Porquês), classifique a reconciliação com specs: **Cenário A** (alterar spec + Gate 2), **Cenário B** (nova spec + Gate 2) ou **Cenário C** (spec vigente preservada).
2. **Execução pela CLI:**
   ```bash
   harness bug logs --container <c> --since 2h --severity ERROR --out /tmp/curated_log.json
   harness bug plan --prompt "<sintomas>" --cloud-log /tmp/curated_log.json [--prompts <nome>]
   harness bug ready <ISSUE-ID>
   harness bug verify-repro tests/unit/test_<bug>.py
   harness bug run <ISSUE-ID> --agent pydantic-coder
   harness bug rca <ISSUE-ID>
   harness bug finish <ISSUE-ID>
   ```

## 4. Mapeamento Obrigatório de Prompts na Spec e Sincronização com Langfuse (SSOT — SPEC-PROMPT-01)

- **Auditoria Prévia Obrigatória em Toda Spec:** Antes de concluir o planejamento de qualquer spec, **sempre inspecione os repositórios afetados** (`prompts.py`, `instructions`, `system_prompt`, `agent.py`) e mapeie explicitamente **todos** os prompts criados, alterados ou consumidos para garantir sincronização automática com o **Langfuse**:
  1. **Frontmatter YAML (`prompts:`):** declare cada prompt com todos os campos do contrato:
     ```yaml
     prompts:
       - name: <module-name>/<prompt_name>
         target_repo: <org>/<repo>
         file: <caminho/para/prompts.py>
         symbol: <CONSTANTE_DO_PROMPT>
         description: "<papel e objetivo do prompt>"
     ```
  2. **Seção `§3.5. Governança de Prompts (SPEC-PROMPT-01)`:** documente nome no Langfuse, repositório-alvo, arquivo local/símbolo de fallback, papel e idioma (instruções LLM estritamente em inglês).
  3. **Declaração Explícita Quando Não Houver Prompts:** se a spec não criar nem alterar nenhum prompt de LLM/agente, declare explicitamente `prompts: []` no frontmatter e registre em `§3.5` *"Nenhum prompt de LLM criado ou alterado nesta spec"* — **nunca omita** a verificação por esquecimento.
- **Ciclo Transacional no Langfuse:**
  - **Download prévio:** Baixar a versão vigente do Langfuse no início de `harness spec run` / `harness bug run`.
  - **Rascunho (`draft`):** Salvar novas versões como `draft` no Langfuse e sincronizar o arquivo local de fallback (`prompts.py`) durante a onda.
  - **Promoção Atômica (`production`):** Promover todos os prompts vinculados atomicamente para `production` somente no fechamento transacional (`harness spec finish` / `harness bug finish`) após Cross-Repo Gate aprovado (**Score >= 90/100**).

## 5. Entregáveis Obrigatórios no GitHub (Hub, Spokes, Issues e PRs)

Tudo o que precisa ser enviado ao GitHub deve obedecer estritamente às regras de proteção de branch e rastreabilidade:

1. **No Spec Hub (Planejamento & Gate 2):**
   - Crie branch dedicada a partir de `main` atualizada (`git checkout -b spec/SPEC-XXX-<slug>`) — **nunca** commite ou deixe arquivos untracked na `main`.
   - Versione e envie: `specs/SPEC-XXX-<slug>.md` (com `prompts:` + `§3.5`), `capabilities/<capability-id>/capability.yaml` e `products/<product-id>.yaml` (atualizados no Gate 2 pelo mesmo agente autor).
   - Envie e abra PR no Hub:
     ```bash
     git push -u origin spec/SPEC-XXX-<slug>
     gh pr create --title "docs(spec): SPEC-XXX <resumo>" --body "<resumo estruturado>"
     ```
2. **Nos Spokes (Ondas de Implementação & Bugs):**
   - Branch dedicada a partir de `main` (`feat/spec-xxx-<slug>` ou `agent/bug-issue-{N}-{slug}`), nunca direto na `main`.
   - Envie: código + testes TDD (`tests/unit/` com `Business Rule:`), fallback local de prompts (`prompts.py`), sub-spec atualizada (`specs/SPEC-XXX.md`) quando refinada e `just verify` 100% verde.
   - **Skills de Harness da Linguagem Obrigatórias Antes de Abrir ou Fechar o PR:** Em **qualquer ciclo de desenvolvimento** (spec, bugfix, refatoração ou manutenção), antes de abrir ou fechar o PR, execute obrigatoriamente a revisão segundo as skills de harness da linguagem do repositório (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react` para TypeScript/React; além de `tdd-workflow`, `cicd-strictness` e `harness-judge-verification`) e valide `just verify`.
   - Envie a branch (`git push -u origin <branch>`) e abra o PR via `gh pr create` incluindo obrigatoriamente **`Closes #<issue>`** (ou **`Fixes #<issue>`** + `Ref: SPEC-XXX` em bugs).
3. **Issues e Proteções Absolutas:**
   - Specs: o fan-out cria/vincula Issues por onda/spoke (`parent_spec`, `task_id`, `wave`). Bugs: a Issue é o SSOT (`bug:planned` ➔ `bug:ready` ➔ `bug:reproduced` ➔ comentário de RCA + log curado `--cloud-log`).
   - **Proibido ao agente:** push/commit/merge direto na `main` e criação/envio de tags (`git tag`, `git push --tags`) — tags de release são exclusivas do operador humano ou esteiras autorizadas.
