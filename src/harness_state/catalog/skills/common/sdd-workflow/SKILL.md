---
name: sdd-workflow
description: >
  Fluxo de Spec-Driven Development (SDD) Federado e as 6 atividades canônicas simétricas
  (`init`, `plan`, `resume`, `verify`, `gate`, `sync-hub`) via CLI `harness spec`.
  Use esta skill sempre que for criar, refinar ou atualizar uma especificação no Spec Hub
  ou spoke, planejar ondas topológicas ou avançar a esteira local/cloud.
---

# Spec-Driven Development (SDD) Federado (`harness spec`)

Alinhado a `docs/architecture/federated-sdd-platform.md` e `SPEC-011`:

1. **Sincronização Prévia em `main`, Branch de Planejamento e Descoberta Prévia (SPEC-011):**
   - **Antes de planejar qualquer spec**, atualize o Spec Hub e **todos os spokes listados no `manifest.yaml`** para `main` (`git checkout main && git pull --ff-only origin main`, clonando spokes ausentes) e crie uma branch de planejamento no Hub (`git checkout -b spec/SPEC-XXX-<slug>`) — nunca deixe specs untracked na `main`.
   - Antes de criar qualquer nova spec, **sempre varra `<project>-spec-hub/specs/SPEC-*.md`** avaliando título, `capability`, `bounded_context` e contratos (§3) para verificar se o tema já é governado por uma spec existente.
   - **Similaridade Alta (`score >= 0.8`):** Evolua a spec existente (`harness spec update SPEC-XXX --prompt "..."` / `harness spec refine`), congelando tarefas concluídas (`frozen_tasks`) e incrementando `spec_version` (SemVer).
   - **Similaridade Média (`0.5 <= score < 0.8`):** Confirme com o operador (HITL) entre evoluir a spec existente ou criar uma nova.
   - **Similaridade Baixa (`score < 0.5`):** Crie uma nova spec sequencial (`SPEC-YYY-<slug>.md`).
2. **SSOT da Spec Mestre no Spec Hub (`<project>-spec-hub/specs/SPEC-XXX-<slug>.md`):**
   - Toda especificação mestre transversal nasce e é aprovada em `<project>-spec-hub/specs/SPEC-XXX-<slug>.md`, seguindo `specs/SPEC-TEMPLATE.md` e correlacionando `products/*.yaml`, `capabilities/*/capability.yaml` e `manifest.yaml`.
   - Cada spoke recebe sua sub-spec cirúrgica em `<spoke>/specs/<spec_id>.md` via `harness spec fanout` (filtrando apenas as subseções H3 de Escopo e Contratos pertinentes àquele repositório).
   - Qualquer evolução local na sub-spec do spoke é reconciliada de volta no Hub via `harness spec sync-hub` sem corromper os demais spokes.
3. **Anatomia, Frontmatter e Mapeamento Obrigatório de Prompts (Langfuse SSOT):**
   - Frontmatter: `spec_id`, `title`, `product`, `capability`, `scope` (`platform` | `product-specific`), `bounded_context`, `origin_module`, `target_repositories` (`repo`, `wave: 1` para SDKs/libs e `wave: 2` para consumidores/agentes, `role`), `prompts` e `status`.
   - **Mapeamento de Prompts Sempre Presente (Langfuse):** inspecione os repositórios afetados (`prompts.py`, `instructions`, `system_prompt`) e mapeie todo prompt criado ou alterado no frontmatter `prompts:` (`name`, `target_repo`, `file`, `symbol`, `description`) e na seção `§3.5` para sincronização automática com o **Langfuse** (`download` ➔ `draft` ➔ promoção atômica `production` no `harness spec finish`). Se não houver impacto em prompts de IA/LLM, declare explicitamente `prompts: []` e justifique em `§3.5`.
   - Seções com subseções H3 por repositório em Escopo e Contratos, critérios Gherkin (`Dado / Quando / Então`) e Rollout SemVer.
4. **6 Atividades Canônicas Simétricas (CLI vs. Agente Direto / Local vs. Cloud) com Superpowers:**
   - **Simetria Estrita:** Não há diferença entre executar este fluxo pela CLI ou diretamente via agente — o agente direto **DEVE** invocar os comandos `harness spec` abaixo para toda transição de estado (descoberta `SPEC-011`, fan-out H3, Redis, Langfuse e fechamento transacional), nunca simulando esses efeitos colaterais manualmente.
   - Invoque `superpowers:using-superpowers` e `superpowers:brainstorming` antes de redigir ou refinar a spec.
   - `1. init`: `harness install --path . --with-superpowers` (Tipo 1 Skills + Tipo 2 Pipeline `justfile`/sensores).
   - `2. plan`: `harness spec plan --spec specs/SPEC-XXX-<slug>.md --specs-dir specs --manifest manifest.yaml` (descoberta prévia SPEC-011 + ondas topológicas + Redis).
   - `3. resume`: `harness spec update SPEC-XXX` / `harness spec refine SPEC-XXX` / `harness spec approve SPEC-XXX` (Gate 2 + atualização do mapa `capabilities/<id>/capability.yaml` pelo mesmo agente autor) / `harness spec run SPEC-XXX` (Wave 1 ➔ release ➔ Wave 2, TDD `Business Rule:`).
   - `4. verify`: `just verify` + PR + `harness update SPEC-XXX <task> READY --pr <N>`.
   - `5. gate`: Cross-Repo Harness Gate (contratos + LLM-as-a-Judge **Score >= 90/100**; isenção para diffs puramente `.md`) + **Gate 3** (Code Review).
   - `6. sync-hub`: `harness spec sync-hub` + `harness spec finish SPEC-XXX` (Gate 5: promoção atômica de prompts no Langfuse para `production` e atualização de `runtime_contracts`/`implemented_specs`).
5. **Entregáveis Obrigatórios no GitHub (Branches, PRs e Issues):**
   - **No Spec Hub:** enviar em branch `spec/SPEC-XXX-<slug>` (`git push -u origin spec/SPEC-XXX-<slug>` + `gh pr create`) a spec mestre (`specs/SPEC-XXX-<slug>.md` com `prompts:` + `§3.5`) e os arquivos atualizados no Gate 2 (`capabilities/<id>/capability.yaml`, `products/<id>.yaml`).
   - **Nos Spokes:** enviar em branch dedicada (`git push -u origin feat/spec-xxx-<slug>` + `gh pr create` com **`Closes #<issue>`**) código, testes TDD (`Business Rule:`), fallback local de prompts (`prompts.py`) e sub-spec atualizada após `just verify` 100% verde.
   - **Skills de Harness da Linguagem Antes de Abrir ou Fechar o PR:** Em qualquer ciclo de desenvolvimento (spec, bugfix ou manutenção), revise obrigatoriamente o diff com as skills de harness da linguagem do repositório (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react` para TypeScript/React; além de `tdd-workflow`, `cicd-strictness` e `harness-judge-verification`) antes de abrir ou fechar o PR.
   - **Proibido:** commitar/fazer push direto na `main` ou criar/enviar tags (`git tag`, `git push --tags`).
