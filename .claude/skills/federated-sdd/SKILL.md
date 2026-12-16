---
name: federated-sdd
description: >
  Orquestra o ciclo de vida de desenvolvimento federado guiado por especificações (Spec-Driven Development)
  integrado nativamente às metodologias do Superpowers (brainstorming, writing-plans, TDD, systematic-debugging).
  Use esta skill sempre que for conceber uma nova funcionalidade transversal, refinar requisitos com o usuário,
  executar o fan-out topológico ou sincronizar specs entre repositórios.
---

# Federated Spec-Driven Development (SDD) com Superpowers

Esta skill estabelece a ponte operacional e metodológica entre o **Superpowers** e a **Plataforma Federada SDD** (`harness-state` + `agentic-flywheel`), conforme `docs/architecture/federated-sdd-platform.md` e `docs/architecture/bug-lifecycle-sdd-flow.md`.

## 1. Princípios Inegociáveis

1. **Superpowers Obrigatório:** Toda interação de planejamento, refinamento de spec/bug ou implementação inicia consultando `using-superpowers`.
2. **Intenção Antes de Implementação:** Jamais altere código-fonte sem uma especificação formal aprovada (Gate 2) ou plano de bug aprovado (Gate 0 + `bug:ready`).
3. **Spec Mestre no Spec-Hub (SSOT):** A especificação mestre transversal SEMPRE nasce e é mantida em `<project>-spec-hub/specs/SPEC-XXX.md`, ancorada na hierarquia DDD (`products/*.yaml` ➔ `capabilities/*/capability.yaml` ➔ `manifest.yaml`).
4. **Sub-specs Cirúrgicas nos Spokes:** Cada repositório spoke recebe exclusivamente a sua fatia de escopo, contratos H3 e critérios Gherkin em `<spoke>/specs/<spec_id>.md` via fan-out granular (`parent_spec`, `task_id`, `wave`).
5. **Sincronização Reversa (Sync-Back):** Refinamentos ou alterações de regras realizados na sub-spec local do spoke devem ser reconciliados de volta na spec mestre do hub (`harness spec sync-hub`) sem sobrescrever outros repositórios.
6. **Mapeamento Obrigatório de Prompts na Spec (Langfuse SSOT — SPEC-PROMPT-01):** Toda spec deve auditar os repositórios impactados e mapear no frontmatter `prompts:` (`name`, `target_repo`, `file`, `symbol`, `description`) e na seção `§3.5` todos os prompts de agentes/LLMs criados ou alterados (ou declarar explicitamente `prompts: []` com justificativa em `§3.5` quando não houver impacto LLM), garantindo o ciclo completo no **Langfuse** (download prévio ➔ `draft` + fallback local durante a onda ➔ promoção atômica para `production` em `harness spec finish` / `harness bug finish`).
7. **Simetria Estrita (CLI vs. Agente Direto / Local vs. Cloud) e 4 Gates Humanos:** Não há diferença entre executar o fluxo pela CLI (`harness spec` / `harness bug`) ou diretamente por um agente — o agente direto DEVE invocar a CLI `harness` para todas as transições de estado (Redis, fan-out H3, labels/marcadores de Issue, Langfuse e telemetria) e respeitar os mesmos gates: Gate 1 (novo repo), Gate 2 (aprovação de spec), Gate 3 (review/merge de PR após Cross-Repo Gate **Score >= 90/100**), Gate 4 (retomada humana em quebra de `just verify`), além de Gate 0 (BugPlan) e Gate 5 (fechamento transacional).
8. **Sensores Determinísticos:** Nenhuma branch é considerada pronta sem aprovação total no `just verify`.

## 2. Mapeamento do Fluxo Superpowers ➔ Federated SDD

### A. Fase de Concepção, Sync em `main`, Branch de Planejamento, Descoberta Prévia (SPEC-011) e Refinamento (`superpowers:brainstorming`)
- **Sincronização Prévia e Branch Obrigatória:** Antes de iniciar qualquer planejamento, atualize o Spec Hub e todos os spokes do `manifest.yaml` para `main` (`git checkout main && git pull --ff-only origin main`, clonando repositórios ausentes) e crie uma branch dedicada no Hub (`git checkout -b spec/SPEC-XXX-<slug>`) para não deixar specs untracked na `main`.
- Quando o usuário expressar uma nova necessidade ("Quero criar X", "Precisamos integrar Y"):
  - **Descoberta Prévia Obrigatória (SPEC-011):** ANTES de criar qualquer nova spec, varra `<project>-spec-hub/specs/SPEC-*.md` comparando domínio, `capability`, `bounded_context` e contratos (§3) para verificar se o tema já existe:
    - **Similaridade Alta (`score >= 0.8`):** Evolua a spec existente (`harness spec update SPEC-XXX --prompt "<ajustes>"` / `harness spec refine SPEC-XXX`), congelando tarefas concluídas (`frozen_tasks`) e incrementando `spec_version` (SemVer).
    - **Similaridade Média (`0.5 <= score < 0.8`):** Consulte o operador (HITL) entre evoluir a spec existente ou criar uma nova independente.
    - **Similaridade Baixa (`score < 0.5`):** Prossiga com a criação de uma nova spec sequencial (`SPEC-YYY-<slug>.md`).
  - Invoque a metodologia de `brainstorming` para fazer perguntas socráticas e delimitar a intenção.
  - Ao convergir o design, **estruture o resultado diretamente como uma Spec Mestre** em `<project>-spec-hub/specs/SPEC-XXX.md`.
  - Garanta os metadados no frontmatter: `spec_id`, `product`, `capability`, `scope`, `bounded_context`, `origin_module`, `target_repositories` (com ordenação de ondas `wave: 1` para SDKs/libs e `wave: 2` para agentes/consumidores) e `prompts:` (sempre mapeando `name`, `target_repo`, `file`, `symbol`, `description` + `§3.5` para sync no Langfuse, ou `prompts: []` quando não houver impacto em prompts LLM).
  - Organize `## 2. Escopo` e `## 3. Contratos` com **subseções H3 por repositório** para o fan-out cirúrgico.
  - Para evoluir ou refinar uma spec existente preservando tarefas concluídas (`frozen_tasks`), reescreva as seções diretamente ou execute `harness spec update SPEC-XXX --prompt "<ajustes>"` / `harness spec refine SPEC-XXX --prompt "<ajustes>"`.
  - Obtenha a aprovação formal do usuário (**Gate 2**) antes de planejar a execução. No Gate 2 (`harness spec approve`), **o mesmo agente autor** deve sincronizar `capabilities/<capability_id>/capability.yaml` e `products/<product_id>.yaml` (SPEC-011).
  - **Override de caminho (SSOT):** onde `brainstorming` indicaria gravar o
    design doc em `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md`, grave
    a spec no SSOT federado: `<project>-spec-hub/specs/SPEC-XXX.md` (mestre) ou
    `<spoke>/specs/<spec_id>.md` (fan-out), com o frontmatter do
    `specs/SPEC-TEMPLATE.md`. Numere sequencialmente no formato
    `SPEC-XXX-<slug>.md` (zero-padded, tomando o próximo número disponível) e
    mantenha o `spec_id` do frontmatter igual ao identificador `SPEC-XXX`.

### B. Fase de Planejamento e Decomposição (`superpowers:writing-plans`)
- Em vez de gerar listas de tarefas informais soltas, execute o planejador topológico do flywheel:
  ```bash
  harness spec plan --spec specs/SPEC-XXX-<slug>.md --specs-dir specs --manifest manifest.yaml
  ```
- O comando executa o **fan-out cirúrgico** (`harness spec fanout`), que distribui as sub-specs isoladas para a pasta `specs/` de cada spoke afetado no workspace.
- Registra as tarefas, ondas (`wave: 1` antes de `wave: 2`) e dependências causais no State Tracker Redis.

### C. Fase de Execução e TDD (`superpowers:test-driven-development`)
- Entre no repositório da onda desbloqueada ativa (`wave: 1` primeiro; `wave: 2` só após release da `wave: 1`).
- Crie a branch de trabalho a partir da sub-spec (`git checkout -b feat/spec-xxx-...`).
- Se precisar ajustar ou detalhar um contrato durante o desenvolvimento:
  ```bash
  harness spec sync-hub --repo-spec specs/SPEC-XXX.md
  ```
- Aplique TDD estrito sob as regras corporativas:
  - Escreva o teste primeiro em `tests/unit/`.
  - Documente o teste com o prefixo `Business Rule: <Regra de Negócio>`.
  - Implemente o código mínimo sem funções aninhadas, sem `try...except` aninhados e seguindo PEP 8 / `isort`.

### D. Fase de Diagnóstico, Bugs e Verificação (`superpowers:systematic-debugging` + `bug-workflow`)
- Para defeitos e regressões (fluxo Bottom-Up: Issue como SSOT, triagem cross-repo, logs WIF `roles/logging.viewer`, `bug:ready`, RCA Ishikawa + 5 Porquês e reconciliação Cenários A/B/C), siga integralmente a skill `bug-workflow` (`harness bug logs/plan/ready/verify-repro/run/rca/finish`).
- Valide o pacote com a esteira canônica de sensores determinísticos:
  ```bash
  just verify
  ```
- Se qualquer sensor falhar (`ruff`, `pyright`, `import-linter`, `pytest`), utilize o feedback prescritivo de `.harness/sensors/format_feedback.sh` para investigar a causa raiz sistematicamente antes de tentar correções pontuais.

### E. Fase de Entrega, Gate Transacional e Sync-Hub (`superpowers:requesting-code-review`)
- **No Spec Hub (Planejamento & Gate 2):** versione `specs/SPEC-XXX-<slug>.md` (com `prompts:` e `§3.5`), `capabilities/<capability_id>/capability.yaml` e `products/<product_id>.yaml` na branch dedicada `spec/SPEC-XXX-<slug>`, faça `git push -u origin spec/SPEC-XXX-<slug>` e abra PR via `gh pr create`.
- **Skills de Harness da Linguagem (Qualquer Ciclo de Desenvolvimento):** Antes de abrir ou fechar qualquer PR (seja de spec, bugfix ou refatoração), execute obrigatoriamente as skills de harness da linguagem do repositório (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react` para TypeScript/React; além de `tdd-workflow`, `cicd-strictness` e `harness-judge-verification`) e garanta `just verify` 100% verde.
- **Nos Spokes (Implementação):** com o `just verify` 100% verde, envie a branch (incluindo código, testes TDD, fallback local de prompts `prompts.py` e sub-spec se atualizada) e abra o Pull Request (é OBRIGATÓRIO incluir `Closes #<issue>` no corpo do PR para encerramento automático da issue no merge):
  ```bash
  git push -u origin feat/spec-xxx-...
  gh pr create --title "feat(<escopo>): implementar SPEC-XXX" --body "... Closes #<issue>"
  ```
- **Proteções Git/GitHub:** nunca commitar, fazer merge ou push direto na `main` e **nunca** criar ou enviar tags (`git tag`, `git push --tags`).
- Notifique o State Tracker:
  ```bash
  harness update SPEC-XXX task-1 READY --pr <URL_DO_PR>
  ```
- O fechamento e merge transacional ocorrem após aprovação (**Score >= 90/100**) no **Cross-Repo Harness Gate** (`flywheel gate` / `harness gate`) e `harness spec finish SPEC-XXX` (promovendo prompts no Langfuse e sincronizando `runtime_contracts`/`implemented_specs` no Hub).
