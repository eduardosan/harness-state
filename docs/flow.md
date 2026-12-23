# Fluxo Operacional v2 (Capability-First SDD + `harness-mcp` + Ondas Topológicas)

Este documento descreve o fluxo de trabalho completo do `harness-state` de forma
**anônima e agnóstica de servidores**: nenhuma infraestrutura específica é
assumida além de um barramento compatível com Redis (opcionalmente via túnel SSH),
um endpoint LLM compatível com OpenAI e (quando aplicável) um backend de
telemetria Elasticsearch, todos configuráveis por variáveis de ambiente.

---

## 1. Visão Geral da Arquitetura v2 (`CHG-001` + `CHG-002` + `CHG-003`)

```mermaid
flowchart TB
    subgraph Cockpit["Cockpit Humano & SSOT"]
        OBS["Obsidian Vault\n(clone Git de <project>-spec-hub)"]
        HUB["<project>-spec-hub (GitHub)\ncapabilities/ + changes/active|archive/\ncatalog.yaml + Dashboard.base"]
    end

    subgraph Surfaces["Superfícies Simétricas"]
        IDE["IDE / Chat\n(harness mcp config -> stdio)"]
        CI["CI / Flywheel\n(thin callers SPEC-015/016)"]
    end

    subgraph Core["harness-state (Motor Único)"]
        MCP["harness-mcp (11 tools)\n+ CLI harness"]
        AG["Papéis Multi-Agente\nopencode -> pydantic-coder (in-process) -> aider"]
        SENS["Sensores Determinísticos\nAST, ruff, isort, pyright, @spec, drift"]
        JUDGE["PydanticValidatorRunner\n(AgentRole.VERIFIER — Pydantic AI)"]
        LRN["harness learn synthesize\n(Prioridades 1 -> 4)"]
    end

    BUS[("State Bus (Redis)")]

    OBS <-->|"Git Sync"| HUB
    IDE --> MCP
    CI --> MCP
    HUB -->|"spec-dispatch.yml\n(.harness/spec-lock.json)"| CI
    MCP <--> BUS
    MCP --> AG --> SENS --> JUDGE
    JUDGE -.->|"Gate 5: consolidação"| HUB
    SENS -.->|"eventos + escape_stage"| LRN
    LRN -.->|"PRs HITL"| Core
```

---

## 2. Os 4 Fluxos Operacionais Passo a Passo

### Fluxo 1 — Nova Capacidade / Feature (`CHG-XXX`) em Ondas Topológicas
1. **Descoberta (Obsidian ou CLI/MCP):** consulte `Dashboard.base` no Obsidian ou rode `harness cap tree` / `harness cap show <id>`.
2. **Proposta (`changes/active/CHG-XXX.md`):** crie o delta com `harness cap change <id> "<intenção>" --change-type feature` (ou tool MCP `propose_change`), declarando `affected_capabilities` e `execution_waves`.
3. **Gate 2 (PR no Spec Hub):** revise e mergeie o PR do `CHG-XXX.md`. O workflow `spec-dispatch.yml` resolve o DAG composto (`Capabilities × Repositórios`), grava `.harness/spec-lock.json` read-only nos spokes e abre as issues da Onda 1.
4. **Execução Wave a Wave (Local ou CI):**
   - **Local / IDE:** gere `opencode.json` ou `.mcp.json` via `harness mcp config --format opencode|mcp-json` (protegido automaticamente em `.git/info/exclude`). Os agentes usam as **11 tools** do `harness-mcp` (`get_role_brief`, `get_language_rules`, `run_sensors`, `verify_code`, `check_drift`, `validate_diff`, etc.).
   - **CI (`reusable-agentic-harness.yml`):** faz checkout read-only do `spec_hub_repo`, provisiona `harness mcp config` efêmero e executa fallback **`opencode (MCP) → pydantic-coder (attach_mcp_server in-process) → aider`**.
5. **Quality Gates Determinísticos (`LOCKED_REQ_ARGS`):** bloqueiam PR se falhar qualquer trava:
   - `harness cap check-traceability --req ...` (`@pytest.mark.spec`)
   - `harness cap verify-contracts` (`AST ↔ contracts`)
   - `harness cap check-drift` (`CONTRACT_DRIFT` / `UNOWNED_CODE`)
   - `just verify` + sensores AST/complexidade/tipos
6. **Gate 5 (Consolidação):** somente após a última onda ser mesclada (`WAVE_MERGED` → `FROZEN` nas ondas intermediárias), o `advance_gate` aplica o delta em `capabilities/`, move `CHG-XXX.md` para `changes/archive/` e regenera `catalog.yaml` + `Dashboard.base` (`harness cap build-catalog --with-dashboard`).

### Fluxo 2 — Correção de Bug Unificado (`BUG-XXX` Tipo A / Tipo B)
1. **Triagem e Proposta:** crie `changes/active/BUG-XXX.md` via `harness cap change <id> "<sintoma>" --change-type bug` (ou `harness bug plan`). **Tipo A** adiciona cenário de regressão; **Tipo B** altera/adiciona `REQ-ID` (exige Gate 2).
2. **TDD Fail-First & RCA:** `Test Engineer` comprova `Red` (`@pytest.mark.spec` + `@pytest.mark.bug`), `RCA Investigator` classifica `escape_stage`, e `Coder` corrige até `Green` sem drift silencioso.
3. **Pós-Merge Multi-Onda:** o `reusable-bug-post-merge.yml` aceita os inputs opcionais `bug_change_path` e `wave_number` e invoca `record_wave_completion()` para avançar o estado da onda no Spec Hub (`WAVE_MERGED` → `FROZEN` ou consolidação final).
4. **Aprendizado Contínuo:** o `reusable-flywheel-learner.yml` executa **`harness learn synthesize --days 7`** (sem dependência de `flywheel.learner`) e abre PRs HITL seguindo a Hierarquia de Prevenção (`1=sensor` → `2=language_pack` → `3=hotspot/eval` → `4=role_brief`).

### Fluxo 3 — Propagação Multi-Flywheel e Multi-Hub (`SPEC-015` / `SPEC-016`)
Alterações nos workflows reutilizáveis do `harness-state` são propagadas por CLI, nunca por cópia manual:
```bash
# Atualiza thin callers em um Flywheel Execution Engine:
harness flywheel update . --harness-ref main --no-sync

# Atualiza thin callers e sensores em um Spec Hub federado:
harness hub update . --harness-ref main --no-superpowers
```

### Fluxo 4 — Release, Pydantic AI Judge e Override HITL
1. Os workflows de release executam a bateria negativa `FunctionalRuleBattery` via **`PydanticValidatorRunner`** (`AgentRole.VERIFIER`, `pydantic-ai-slim[openai]` — zero DeepEval).
   - `Gate Rule 1` protege integridade de testes/gates e permite migrações equivalentes de biblioteca sem especulação.
   - `Gate Rule 2` exige bloco `try/except` concreto em linhas `+` executáveis do diff e permite mocks de testes unitários (`patch`, `patch.object`, `MagicMock`).
   - `Gate Rule 3` garante preservação de contratos públicos.
2. Em falso positivo comprovado, o operador dispara `release.yml` via **`workflow_dispatch`** com `judge_override_reason` preenchido (ignorado em pushes automáticos e auditado nos logs da release).

---

## 3. Camada de State Tracking (Redis)

Todos os executores (local ou CI) compartilham o mesmo barramento compatível com Redis:

| Variável | Função | Padrão |
|---|---|---|
| `HARNESS_REDIS_HOST` | Host do barramento | `127.0.0.1` |
| `HARNESS_REDIS_PORT` | Porta | `6379` |
| `HARNESS_REDIS_DB` | Índice de banco | `0` |
| `HARNESS_REDIS_PASSWORD` | Autenticação (opcional) | — |

Comandos diretos de inspeção e transição de estado:
```bash
harness plan --spec specs/SPEC-XXX.md
harness status SPEC-XXX
harness update SPEC-XXX task-1 IN_PROGRESS --worker local-agent --pr 42
harness resume SPEC-XXX
```

Estados de subtarefas: `PENDING → IN_PROGRESS → READY → APPROVED/FAILED` (sendo `APPROVED` e `FAILED` terminais). Em ondas topológicas compostas, ondas intermediárias concluídas permanecem `WAVE_MERGED → FROZEN` até a consolidação atômica na última onda.

Se o barramento estiver em rede privada, qualquer túnel SSH padrão atende (`ssh -N -L 6379:<REDIS_HOST>:6379 <USER>@<BASTION>`).

---

## 4. Documentos Relacionados

- [Referência da CLI `harness`](./cli.md)
- [Índice de Arquitetura](./architecture/README.md)
- [Plataforma de Harness SDD Federada](./architecture/federated-sdd-platform.md)
- [Ciclo de Resolução de Bugs](./architecture/bug-lifecycle-sdd-flow.md)
- [Avaliação de Código & Pydantic AI Judge](./architecture/code-evaluation-flow.md)
