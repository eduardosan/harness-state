---
name: sdd-workflow
description: >
  Fluxo de Spec-Driven Development (SDD) Federado e Orquestrador Semi-Automatizado (`harness spec`).
  Use esta skill sempre que for criar, refinar ou atualizar uma especificação na pasta `specs/`
  do Spec Hub ou do spoke, planejar ondas de execução ou avançar a esteira local/remota.
---

# Spec-Driven Development (SDD) Federado (`harness spec`)

1. **SSOT da Spec Mestre no Spec Hub (`<project>-spec-hub/specs/SPEC-XXX-<slug>.md`):**
   - Toda especificação mestre transversal nasce e é mantida em `<project>-spec-hub/specs/SPEC-XXX-<slug>.md`, seguindo `specs/SPEC-TEMPLATE.md`.
   - Cada repositório spoke recebe exclusivamente sua sub-spec cirúrgica em `<spoke>/specs/<spec_id>.md` gerada via `harness spec fanout`.
   - Ajustes locais na sub-spec do spoke devem ser reconciliados de volta ao Spec Hub via `harness spec sync-hub`.
2. **Frontmatter Obrigatório da Spec:**
   - Declare sempre `spec_id`, `title`, `product`, `capability`, `scope` (`platform` ou `product-specific`), `origin_module`, `target_repositories` (com `wave: 1` para SDKs/libs e `wave: 2` para aplicações/agentes) e, quando houver agentes/LLMs, `prompts:` + seção `§3.5` (Langfuse SSOT).
3. **Execução Sempre com Superpowers + CLI `harness`:**
   - Invoque `superpowers:using-superpowers` e `superpowers:brainstorming` antes de escrever ou refinar a spec.
   - Utilize o motor da CLI em vez de passos manuais soltos:
     - `harness init --with-superpowers`: Instala/atualiza skills do Hub/linguagem, Superpowers e pipeline (`justfile` + `.harness/sensors/`).
     - `harness spec plan specs/SPEC-XXX-<slug>.md`: Planeja ondas, gera fan-out e registra no State Tracker.
     - `harness spec refine SPEC-XXX --prompt "<ajustes>"`: Refina a especificação preservando tarefas concluídas.
     - `harness spec approve SPEC-XXX` e `harness spec run SPEC-XXX`: Aprova Gate 2 e executa ondas com TDD e `just verify`.
     - `harness spec finish SPEC-XXX`: Encerra Gate 5 e promove prompts para `production` no Langfuse SSOT.
