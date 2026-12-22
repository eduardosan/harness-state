# Documentação de Arquitetura do `harness-state`

Esta pasta centraliza os documentos normativos de arquitetura e engenharia do ecossistema de desenvolvimento orientado por especificações (Spec-Driven Development — SDD).

---

## Índice de Documentos

| Documento | Foco Arquitetural |
|---|---|
| [`federated-sdd-platform.md`](./federated-sdd-platform.md) | **Plataforma de Harness SDD Federada**: Estratégia-alvo *Capability-First* (Living Capability Specs + Change Proposals + Cockpit Obsidian Git-Backed), desacoplamento `harness-state` × flywheels, **ondas topológicas compostas (`Capabilities × Repositórios`)**, Control Plane único (`harness-mcp` + CLI), papéis multi-agente com `Language Packs`, bidirecionalidade `Spec ↔ Code` e loop de melhoria contínua. |
| [`bug-lifecycle-sdd-flow.md`](./bug-lifecycle-sdd-flow.md) | **Ciclo de Resolução de Bugs Guiado por Living Capability Specs**: Fluxo unificado Tipo A/B, logs via WIF (`< 500ms`), `RCA Investigator` com `escape_stage`, ondas topológicas compostas (cross-repo e cross-capability) e melhoria contínua orientada por bugs (`harness_state.learner`). |
| [`code-evaluation-flow.md`](./code-evaluation-flow.md) | **Staged Code Evaluation & Cross-Repo Gate**: Pipeline canônico de avaliação de código, desacoplamento em sensores AST determinísticos e avaliação funcional por LLM-as-a-Judge (`judge.py`). |

---

## Documentos Relacionados

- [Referência da CLI `harness`](../cli.md)
- [Fluxo de State Tracking](../flow.md)
- [Diretrizes de Contribuição e Estilo](../../CONTRIBUTING.md)
