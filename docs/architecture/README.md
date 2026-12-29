# Documentação de Arquitetura do `harness-state`

Esta pasta centraliza os documentos normativos de arquitetura e engenharia do ecossistema de desenvolvimento orientado por especificações (Spec-Driven Development — SDD v2).

> **Fronteira de higienização:** esta cópia no `harness-state` é **pública e agnóstica de servidores** (zero IPs privados, hostnames internos ou segredos). Os detalhes concretos de deploy residem no espelho do respectivo flywheel.

---

## Índice de Documentos

| Documento | Foco Arquitetural |
|---|---|
| [`federated-sdd-platform.md`](./federated-sdd-platform.md) | **Plataforma de Harness SDD Federada (v2)**: *Capability-First* (Living Capability Specs + Change Proposals + Cockpit Obsidian Git-Backed), desacoplamento `harness-state` × flywheels (`SPEC-015`/`SPEC-016` *thin callers*), **ondas topológicas compostas**, Control Plane único (**11 tools** no `harness-mcp` + `harness mcp config` + `PydanticCoderRunner.attach_mcp_server`), papéis multi-agente com `Language Packs` e **`Modularity Reviewer`** (`CHG-012`, 4 camadas, condicional e educativo, antes do `Idiom Reviewer`), bidirecionalidade `Spec ↔ Code`, Pydantic AI Judge (`PydanticValidatorRunner`) e runbook operacional. |
| [`bug-lifecycle-sdd-flow.md`](./bug-lifecycle-sdd-flow.md) | **Ciclo de Resolução de Bugs Guiado por Living Capability Specs**: Fluxo unificado Tipo A/B, logs via WIF (`< 500ms`), `RCA Investigator` com `escape_stage`, **`Modularity Reviewer`** condicional/educativo antes do `Idiom Reviewer` (`CHG-012`), ondas topológicas compostas com `record_wave_completion` (`reusable-bug-post-merge.yml` `bug_change_path`/`wave_number`), `harness-mcp` (11 tools) e melhoria contínua agnóstica via `harness learn synthesize`. |
| [`modularity-coupling-theory.md`](./modularity-coupling-theory.md) | **Teoria Formal de Modularização, Acoplamento e Coesão (`CHG-012` / `REQ-AR-05`)**: Fundamentos clássicos (Parnas, Stevens–Myers–Constantine, Ousterhout, Page-Jones), representação agnóstica via `Tree-sitter` e IR JSON `GraphExtractor` (sem LiSA), formulações matemáticas (`LCOM4`, Newman–Girvan `Q`, Bunch `MQ`, Louvain/Leiden, Martin `C_a/C_e/I/A/D`, Tarjan SCC, Complexidade Cognitiva, *Divergent Change* e *Co-Change Coupling*), função de gatilho `τ(f)` (0 tokens em `SKIP`) e 17 referências no formato IEEE. |
| [`code-evaluation-flow.md`](./code-evaluation-flow.md) | **Staged Code Evaluation & Cross-Repo Gate**: Pipeline canônico de avaliação 100% **Pydantic AI** (`PydanticValidatorRunner` / `FunctionalRuleBattery`, zero DeepEval), `Gate Rule 1` (migrações legítimas de biblioteca), `Gate Rule 2` (`+ try/except` concreto, mocks permitidos em `tests/`), `Gate Rule 3` e escape hatch HITL auditável `judge_override_reason` (`workflow_dispatch`). |

---

## Documentos Relacionados

- [Fluxo Operacional v2 (Guia Completo)](../flow.md)
- [Referência da CLI `harness`](../cli.md)
- [Diretrizes de Contribuição e Estilo](../../CONTRIBUTING.md)
