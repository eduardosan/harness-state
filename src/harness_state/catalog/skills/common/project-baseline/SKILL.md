---
name: project-baseline
description: >
  Verifica se todo repositório proprietário de código já recebeu ao menos uma vez
  a passagem completa de modularização estrutural (`modularity_sensor` + `MODULARITY_REVIEWER`)
  e harness da linguagem (skills, sensores AST, complexidade e `spec_router`),
  registrada em `.harness/baseline.json`. Sempre não-bloqueante para hotfixes e features.
---

# Project Baseline (Modularização + Harness da Linguagem 1x por Repo)

Todo repositório proprietário de código (`python`, `go`, `typescript`) deve possuir `.harness/baseline.json` certificando que já passou ao menos uma vez por:
1. Instalação e validação do **harness da linguagem** (skills, sensores, AST, complexidade cognitiva e `spec_router`).
2. Varredura e adequação de **modularização estrutural** (`modularity_sensor` em 4 camadas + `MODULARITY_REVIEWER`, preservando fachadas/contratos).

## 1. Comandos Canônicos (Simetria CLI ↔ `harness-mcp`)

- **Diagnóstico (0 tokens):**
  ```bash
  harness baseline status --spec-hub-dir <hub_dir> --workspace-root <ws_root>
  ```
  ou tool MCP `baseline_status`.
- **Planejar `CHG-XXX` em ondas pequenas (não-bloqueante):**
  ```bash
  harness baseline plan --spec-hub-dir <hub_dir> --workspace-root <ws_root> [--batch-size 3]
  ```
  ou tool MCP `baseline_plan`.
- **Certificar ou aplicar no repositório:**
  ```bash
  harness baseline apply --path <repo_dir> [--mark-only] [--accept-residual] [--live]
  ```

## 2. Regras Operacionais

- **Não-bloqueante:** a ausência de `.harness/baseline.json` emite aviso e sugere abrir um `CHG-XXX` dedicado, **nunca** bloqueando correções urgentes ou features em paralelo.
- **Preservação Upstream:** repositórios marcados como `ownership: upstream-fork` ou com `modification_policy != standard` são ignorados (`skipped_restricted`) por padrão.
- **Sem mega-PRs:** use lotes pequenos (`batch_size=3`) em branch dedicada com `just verify` verde.
