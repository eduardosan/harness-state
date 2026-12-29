# Arquitetura e Especificação: Plataforma de Harness SDD Federada & `harness-state`

> **Documento Oficial da Estratégia-Alvo de Arquitetura e Governança do Ecossistema.**  
> Formaliza o modelo de **Spec-Driven Development (SDD) Federado e Capability-First**, com **regras e motor desacoplados no `harness-state`**, **deploy e execução operacional nos flywheels**, **SSOT versionado no GitHub com cockpit visual no Obsidian (Git-Backed Vault)**, **orquestração multi-agente simétrica (CLI ↔ MCP)**, **garantia funcional bidirecional (`Spec ↔ Code`)** e **melhoria contínua orientada por bugs e telemetria**, aplicando os princípios de *Humans on the Loop* e *Cybernetic Regulation*.  
> **Documentos complementares:** `./bug-lifecycle-sdd-flow.md` (ciclo de bugs) e `./modularity-coupling-theory.md` (teoria IEEE de acoplamento/modularidade — `CHG-012`).

---

## 1. Visão Geral e Princípios Fundamentais

A plataforma resolve o desenvolvimento distribuído entre múltiplos repositórios e agentes de IA por meio de **7 princípios inegociáveis**:

1. **Separação Canônica entre Intenção e Implementação:** Nenhuma alteração de código nasce diretamente em `src/`. O ponto de partida para features e bugs é sempre um **Change Proposal** ancorado em uma **Living Capability Spec** versionada.
2. **Desacoplamento Estrito entre Regras (`harness-state`) e Deploy (Flywheel):**
   - O **`harness-state`** (pacote Python AGPL-3.0, sanitizado e agnóstico de infraestrutura) detém **100% das regras**: schemas, máquina de estados, papéis multi-agente, `Language Packs`, sensores determinísticos de AST/traceability/drift, motor de aprendizado (`learner.py`) e o Control Plane (`harness-mcp` + CLI `harness`). Pode ser instalado em **múltiplos flywheels** sem duplicar lógica.
   - O **flywheel de deploy** detém **100% dos elementos operacionais**: workflows CI/CD, `Cloud Runner`, locks de concorrência (`flock`), autenticação WIF/Vendor Wheels, segredos/endpoints (Redis, Elasticsearch, Langfuse, LLM), allowlists e provimento de infraestrutura.
3. **Capability-First com SSOT Único no GitHub e Cockpit no Obsidian (Git-Backed Vault):**
   - O `<project>-spec-hub` separa **Estado Vigente** (`capabilities/<id>/<id>.md` + `REQ-*.md`) de **Deltas Temporários** (`changes/active/<CHG|BUG-ID>.md` → `changes/archive/` após merge).
   - O repositório no GitHub é o **único local editável de especificações** (garantindo PR Gates, webhooks, runner headless e lock criptográfico por commit SHA). O clone local desse mesmo repositório é aberto como um **Vault dedicado do Obsidian** (sincronizado exclusivamente via Git) para navegação visual, Properties e Obsidian Bases.
   - Repositórios spokes **não recebem cópias Markdown editáveis**: recebem apenas um lockfile read-only gerado (`.harness/spec-lock.json`).
4. **Control Plane Único (`harness-mcp` + CLI) e Papéis Multi-Agente Enxutos:**
   - Para eliminar *instruction dilution* e assimetria entre CLI e interface conversacional, a plataforma separa regras em 3 camadas: **Invariantes Determinísticos** (0 tokens até falhar), **Orquestração de Estado** (fora do LLM) e **Role Briefs enxutos** (≤ 1.0k–3.5k tokens por papel).
   - O chat/IDE (via `harness-mcp`) e a CLI/CI/bots (via binário `harness`) consomem exatamente o mesmo motor Python no `harness-state`.
5. **Defesa em 4 Camadas para Modularidade e em 3 Camadas para Estilo (`Language Packs`):**
   - Cada linguagem (`python`, `go`, `typescript`) é empacotada no `harness-state` com resumo enxuto (`core_rules`), roteador estático (`spec_router.py`), sensores determinísticos (AST/linter/tipos/complexidade), sensor agnóstico de modularidade e acoplamento (`modularity_sensor.py` via `Tree-sitter` + grafos + Git, 0-JVM / sem LiSA) e dois revisores condicionais `read-only`: **`Modularity Reviewer`** (educativo, macro-estrutura — executa **antes** para economizar tokens) e **`Idiom Reviewer`** (micro-idioma).
6. **Garantia Funcional Determinística e Bidirecionalidade (`Spec ↔ Code`):**
   - Quatro travas determinísticas antecedem qualquer julgamento probabilístico: *Traceability Gate* (`@pytest.mark.spec("REQ-...")`), *Contract-to-AST Gate*, *Fail-First Proof* (`Red → Green`) e *AST Drift Sensor* (`CONTRACT_DRIFT` / `UNOWNED_CODE`). O LLM-as-a-Judge (**Pydantic AI** — `PydanticValidatorRunner` / `AgentRole.VERIFIER`, zero DeepEval) avalia a bateria negativa `FunctionalRuleBattery` sem truncar specs inteiras.
7. **Estado Centralizado, Telemetria, Melhoria Contínua e Ambientes Herméticos:**
   - **State Tracker:** barramento Redis central (`<REDIS_HOST>:6379`), acessado localmente via túnel SSH seguro ou diretamente pela rede privada no `Cloud Runner`.
   - **Telemetria Analítica & Aprendizado Contínuo:** backend Elasticsearch (`<ES_INTERNAL_URL>` interno / `<ES_EXTERNAL_URL>` externo) no índice `harness-sensor-telemetry`, agregando violações de sensores **e** falhas/RCAs de bugs (`escape_stage`) para retroalimentar sensores, `Language Packs` e evals via PRs auditáveis.
   - **Prompt Governance:** Langfuse como SSOT de prompts de domínio da aplicação (ciclo `draft → production`).
   - **Ambientes Herméticos:** Dagger + `Dockerfile` customizado do próprio repositório alvo.

---

## 2. Topologia de Repositórios e Fronteira de Responsabilidades

```text
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ 1. eduardosan/harness-state (Regras & Motor Desacoplado — AGPL-3.0, sanitizado)      │
│    • Schemas de Living Capability Specs, Change Proposals e Bugs Unificados          │
│    • Control Plane único: `harness-mcp` Server + CLI pública `harness`               │
│    • 7+1 papéis multi-agente (`runtimes/roles.py`) + runtime `pydantic-ai`           │
│    • Language Packs (`catalog/languages/{python,go,typescript}` + `spec_router.py`)  │
│    • Sensores (`PYF*`, `@spec`, `AST↔contracts`, drift, `modularity_sensor`) + `learner.py` │
└──────────────────────────┬─────────────────────────────────┬─────────────────────────┘
                           │ instalado via uv/pip por 1..N flywheels
                           ▼                                 ▼
┌──────────────────────────────────────────┐   ┌───────────────────────────────────────┐
│ 2. Flywheel de Deploy (Instância A)      │   │ Outros Flywheels (Instâncias B..N)    │
│    • Workflows CI/CD & allowlists        │   │ • Mesmas regras do `harness-state`    │
│    • Cloud Runner + lock de concorrência │   │ • Runners, WIF e segredos próprios    │
│    • WIF + Vendor Wheels + segredos      │   └───────────────────────────────────────┘
│    • Endpoints Redis / ES / Langfuse/LLM │
│    • Infraestrutura como código (IaC)    │
└───────────────────┬──────────────────────┴───────────────────┐
                    │ executa `harness change/bug/learn --ci`  │ dispara / consolida
                    ▼                                          ▼
┌──────────────────────────────────────────┐   ┌───────────────────────────────────────┐
│ 4. Repositórios Spokes (Serviços/SDKs)   │   │ 3. <project>-spec-hub (SSOT + Vault)  │
│    • `.harness/spec-lock.json` (read-only│◄──┤    • GitHub = SSOT & PR Gates         │
│      gerado com SHA do spec-hub)         │   │    • Obsidian = Cockpit Git-Backed    │
│    • `justfile` + `Dockerfile`           │   │    • `capabilities/<id>/<id>.md`      │
│    • Código `src/` + Testes `@spec`      │   │    • `capabilities/<id>/REQ-*.md`     │
│    • `AGENTS.md` / `CLAUDE.md` (~25 lin.)│   │    • `changes/active|archive/*.md`    │
└──────────────────────────────────────────┘   │    • `catalog.yaml` + `Dashboard.base`│
                                               │    • `products/*.md` + `manifest.yaml`│
                                               └───────────────────────────────────────┘
```

### 2.1. Matriz Normativa de Responsabilidades

| Componente / Repositório | Papel | O que DETÉM (SSOT) | O que NÃO faz |
|---|---|---|---|
| **`eduardosan/harness-state`** | Motor de regras desacoplado e instalável em múltiplos flywheels | Schemas SDD/BDD, máquina de estados, Control Plane (`harness-mcp` + CLI `harness`), definições dos papéis multi-agente (`7+1`, incluindo `Modularity Reviewer`), `Language Packs` (`fluent-python`, `python-style`, `SPEC-PY-01..13`, `spec_router.py`, seção `modularity:`, sensores AST/complexidade e `modularity_sensor.py` via `Tree-sitter` sem LiSA), Traceability Gate, `AST ↔ contracts`, `drift_sensor.py`, motor unificado de bugs, motor de síntese de aprendizado (`learner.py`), gerador de `catalog.yaml` e `Dashboard.base`. | Não contém IPs privados, hostnames reais, workflows de runner específico, segredos nem allowlists de organização. |
| **Flywheel de Deploy (`agentic-flywheel` ou equivalente)** | Camada de deploy, infra e execução operacional | Workflows CI/CD (`spec-dispatch.yml`, `agentic-harness.yml`, `cross-repo-gate.yml`, `capabilities-sync.yml`, `flywheel-learner.yml`), `Cloud Runner`, lock de concorrência (`flock`), WIF + Vendor Wheels, segredos/endpoints (Redis, ES, Langfuse, LLM), allowlists e workflows reutilizáveis. | Não duplica lógica de regras, schemas, sensores nem prompts base dos papéis — instala e consome `harness-state` pinado. |
| **`<project>-spec-hub`** | SSOT de especificações e cockpit humano | `manifest.yaml` (grafo topológico, linguagens e `cloud_environments`), `products/*.md`, `capabilities/<id>/<id>.md` + `REQ-*.md`, `changes/active/*.md`, `changes/archive/`, `specs/archive/` (histórico legado), `catalog.yaml` e `Dashboard.base` (auto-gerados). | Não hospeda código de produção nem regras globais de linguagem; nunca usa Obsidian Sync/iCloud sobre `.git/`. |
| **Repositórios Spokes** | Código-fonte e validação local | Código em `src/`, testes em `tests/` marcados com `@pytest.mark.spec("REQ-...")` (e `@pytest.mark.bug`), `.harness/spec-lock.json` (read-only), `justfile`, `Dockerfile` e `AGENTS.md`/`CLAUDE.md` enxuto (~25 linhas). | Não mantêm cópias Markdown editáveis de specs nem lógica de reconciliação H2/H3. |
| **Bots Conversacionais** | Interface conversacional externa | Threads conversacionais; fronteira via invocação do binário `harness`. | Não implementam regras SDD próprias. |
| **Repositório de IaC** | Infraestrutura como código | Provisionamento de runners, rede privada e serviços internos. | Não contém regras de engenharia ou specs de produto. |

### 2.2. Governança do Ecossistema Desacoplado

- Cada ecossistema possui seu próprio `<project>-spec-hub` federado, mantendo o `harness-state` desacoplado e sanitizado para publicação aberta (AGPL-3.0).
- Allowlists de despacho de eventos e credenciais de GitHub App ficam exclusivamente no repositório do flywheel de deploy.
- Detalhes reais de servidores, IPs, hostnames e playbooks de deploy residem apenas no repositório privado/operacional do flywheel e em arquivos gitignored (`local.mk`).

---

## 3. Subsistemas da Plataforma

### 3.1. Hierarquia DDD, Living Capability Specs e Cockpit Obsidian (Git-Backed Vault)

A arquitetura substitui specs cronológicas (`SPEC-001..014`) como fonte de verdade atual por duas camadas claras:
- **Estado Vigente (`capabilities/<id>/`):** descreve exatamente **o que o sistema faz hoje**.
- **Delta Temporário (`changes/active/<CHG|BUG-ID>.md`):** descreve **o que está sendo alterado agora**; após aprovação e merge, é consolidado dentro da capability e movido para `changes/archive/`.

#### Estrutura Canônica do `<project>-spec-hub`

```text
<project>-spec-hub/
├── .gitignore                        # Ignora .obsidian/workspace*.json e caches de UI
├── manifest.yaml                     # Repositórios, linguagens, depends_on, cloud_environments
├── Dashboard.base                    # Obsidian Base (auto-gerado): status, cobertura, drift, hotspots
├── catalog.yaml                      # Índice compacto (auto-gerado para Navigator/CLI)
├── products/
│   └── harness.md                    # Frontmatter (product_id, repos, capabilities) + [[links]]
├── capabilities/
│   ├── spec-lifecycle/
│   │   ├── spec-lifecycle.md         # Estado vigente DDD, code_owners, contracts
│   │   ├── REQ-LC-01.md              # 1 arquivo por REQ (frontmatter + Gherkin executável)
│   │   └── REQ-LC-02.md
│   ├── capability-registry/
│   ├── agent-runtime/
│   ├── quality-gates/
│   ├── bug-lifecycle/
│   └── conversational-interface/
├── changes/
│   ├── active/
│   │   ├── CHG-015.md                # Delta estruturado de feature (ADD/MODIFY/DEPRECATE_REQ)
│   │   └── BUG-108.md                # Delta estruturado de bug (Tipo A ou Tipo B + escape_stage)
│   └── archive/                      # Histórico consolidado após merge (alimenta melhoria contínua)
└── specs/
    └── archive/                      # Specs legadas SPEC-002..014 (congeladas, migração boy scout)
```

#### Formato `.md` com YAML Frontmatter (Máquina + Obsidian)

Todo arquivo estruturado usa Markdown com YAML frontmatter:
- **Para máquinas (`harness-state`, MCP e CI):** leitura 100% determinística via `yaml.safe_load` — zero regex frágil sobre prosa.
- **Para humanos (Obsidian):** cada produto, capability, requisito e change vira um nó clicável no **Graph View** via `[[wikilinks]]`, editável via **Properties** e consultável em tabelas vivas via **Obsidian Bases** (`Dashboard.base`).

**Exemplo canônico — `capabilities/spec-lifecycle/spec-lifecycle.md`:**

```markdown
---
capability_id: spec-lifecycle
product: harness
status: active
version: "1.2.0"
drift: false
capability_hotspot: false
depends_on_capabilities:
  - "[[capability-registry]]"
code_owners:
  - repo: eduardosan/harness-state
    path: src/harness_state/spec/discovery.py
    symbols:
      - SpecDiscoveryEngine
      - extract_keywords
contracts:
  - symbol: "harness-state:src/harness_state/spec/discovery.py::SpecDiscoveryEngine.discover_related_specs"
    signature: "(query_title_or_prompt: str, target_capability: str | None = None, threshold: float = 0.6) -> list[SpecMatch]"
requirements:
  - "[[REQ-LC-01]]"
  - "[[REQ-LC-02]]"
---

# Spec Lifecycle

Bounded context responsável pela descoberta prévia, evolução e consolidação de especificações.
```

**Exemplo canônico — `capabilities/spec-lifecycle/REQ-LC-01.md`:**

```markdown
---
req_id: REQ-LC-01
capability: spec-lifecycle
status: verified
contracts:
  - "harness-state:src/harness_state/spec/discovery.py::SpecDiscoveryEngine.discover_related_specs"
test_refs:
  - "harness-state:tests/unit/test_spec_discovery.py::test_discover_related_specs_high_similarity"
last_change: CHG-015
---

# REQ-LC-01: Descoberta prévia de capacidades e requisitos antes de criar novo delta

## Cenários Executáveis (Gherkin)
- **Cenário: Alta similaridade redireciona para evolução**
  - **Dado** um requisito vigente cobrindo descoberta semântica de specs
  - **Quando** o usuário solicita uma alteração no mesmo domínio
  - **Então** o `Navigator` deve sugerir evoluir o `REQ-LC-01` em vez de criar um requisito duplicado.
```

#### Cockpit Obsidian sobre GitHub (Regras Operacionais)

O `<project>-spec-hub` **permanece no GitHub** como SSOT imutável (preservando Actions, PR Gates, acesso headless do `Cloud Runner`, bots e lock por commit SHA). O clone local é aberto como um **Vault dedicado do Obsidian**:
1. **Sync exclusivamente via Git:** **nunca** misturar `.git/` com Obsidian Sync, iCloud Drive ou Google Drive (risco de corrupção de `.git/index`). Use o plugin *Obsidian Git* ou CLI/MCP.
2. **Vault dedicado por `<project>-spec-hub`:** notas pessoais, reuniões e ideias cruas ficam no vault pessoal e só são promovidas a `changes/active/CHG-XXX.md` quando maduras.
3. **`.gitignore` padrão:** ignorar `.obsidian/workspace.json`, `.obsidian/workspace-mobile.json` e caches voláteis; versionar `Dashboard.base`, templates e `.obsidian` compartilhável.
4. **Sem race condition humano × agente:** a branch `main` é somente-leitura para navegação; qualquer edição humana ou de agente ocorre em branch `change/<CHG|BUG-ID>`.

#### Fim da Cópia Markdown Editável nos Spokes (`.harness/spec-lock.json`)

Os spokes deixam de receber cópias `<spoke>/specs/SPEC-XXX.md` reconciliadas por regex H2/H3. No dispatch/planejamento, o harness grava apenas um lockfile **read-only** gerado em `<spoke>/.harness/spec-lock.json`:
- Campos: `spec_hub_repo`, `spec_hub_sha` (commit SHA imutável), `change_id`, `wave`, `capability`, `depends_on_waves`, `req_ids`, `contracts` esperados, `required_releases` (ex.: `{"package": "harness-state", "min_version": ">=0.9.0"}`), `upstream_contracts_sha` e `sha256` do snapshot.
- Se durante a implementação no spoke surgir necessidade de alterar um contrato ou requisito, o agente **não edita o lockfile**: ele invoca `propose_spec_amendment(change_id, req_id, patch)` via `harness-mcp` (ou `harness sync code-to-spec`), atualizando diretamente a branch `change/<ID>` no `spec-hub` (com aprovação humana para mudanças de contrato público).

---

### 3.2. Ondas Topológicas Compostas (DAG de Capabilities × DAG de Repositórios)

Quando uma alteração envolve **bibliotecas compartilhadas** ou **dependências entre capabilities**, o harness calcula a ordem de execução via um **DAG composto** sobre nós `(capability, repo)`, combinando:
- **`capability_dag` (domínio):** derivado de `depends_on_capabilities` no frontmatter de cada `capabilities/<id>/<id>.md` e materializado no `catalog.yaml` (e no **Graph View** do Obsidian).
- **`repo_dag` (pacotes/runtime):** derivado de `depends_on` em `manifest.yaml`.

#### Os 3 Cenários de Ordenação Topológica

| Cenário | Exemplo | Origem da Borda | `release_gate` |
|---|---|---|---|
| **1. 1 Capability, N Repositórios** | Lib/SDK → App consumidora na mesma capability | `manifest.yaml::depends_on` (`repo_A → repo_B`) | **`true`** (exige merge + tag/release SemVer + `uv lock --upgrade-package` antes da Onda 2) |
| **2. 2+ Capabilities no MESMO Repositório** | `capability-registry` → `quality-gates` em `harness-state` | `depends_on_capabilities` (`cap_A → cap_B`) | **`false`** (mesmo repo — basta Onda 1 passar nos testes/AST antes da Onda 2 iniciar) |
| **3. 2+ Capabilities em Repositórios DIFERENTES** | `capability-registry` (`harness-state`) → `quality-gates` (`flywheel`) | DAG composto `(cap_A, repo_A) → (cap_B, repo_B)` | **`true`** nas fronteiras entre repositórios; `false` intra-repo |

```mermaid
flowchart LR
    subgraph W1["Onda 1 — Upstream"]
        N1["(capability-registry,\nharness-state)\nREQ-CAP-01"]
    end

    subgraph RG["Barreira Causal de Release"]
        G["release_gate: true\nMerge + Tag SemVer\n+ uv lock --upgrade-package"]
    end

    subgraph W2A["Onda 2A — Intra-Repo"]
        N2["(quality-gates,\nharness-state)\nrelease_gate: false"]
    end

    subgraph W2B["Onda 2B — Cross-Repo"]
        N3["(quality-gates,\nflywheel)\nrequired_release: >=0.9.0"]
    end

    subgraph G5["Gate 5 — Consolidação Atômica"]
        C["Consolida TODAS as affected_capabilities,\narquiva CHG-015.md, rebuild catalog.yaml/Dashboard.base"]
    end

    N1 -->|"WAVE_MERGED / FROZEN"| N2
    N1 -->|"WAVE_MERGED / FROZEN"| G --> N3
    N2 --> C
    N3 --> C
```

#### Change Proposal Coordenador Multi-Capability / Multi-Repo

Uma mudança transversal gera **um único `Change Proposal` coordenador** (`changes/active/<CHG|BUG-ID>.md`), evitando fragmentação e perda de causalidade:

```yaml
change_id: CHG-015
change_type: feature
primary_capability: capability-registry
affected_capabilities:
  - capability: "[[capability-registry]]"
    role: upstream-contract
    requirements: ["[[REQ-CAP-01]]"]
  - capability: "[[quality-gates]]"
    role: downstream-consumer
    requirements: ["[[REQ-QG-02]]"]
execution_waves:
  - wave: 1
    capability: capability-registry
    repo: repo-sdk
    requirements: [REQ-CAP-01]
    depends_on: []
    release_gate: false
    required_release: null
    status: PENDING
  - wave: 2
    capability: quality-gates
    repo: repo-sdk
    requirements: [REQ-QG-02]
    depends_on: [1]
    release_gate: false
    required_release: null
    status: BLOCKED
  - wave: 3
    capability: quality-gates
    repo: app-crm
    requirements: [REQ-QG-02]
    depends_on: [1, 2]
    release_gate: true
    required_release: "repo-sdk>=0.9.0"
    status: BLOCKED
```

#### Invariantes Operacionais (`calculate_composite_waves`)

1. **Detecção de Ciclos (Fail-Fast no Gate 0 / Gate 2):** ciclos em `capability_dag`, `repo_dag` ou no DAG composto bloqueiam o planejamento imediatamente até serem quebrados (ex.: extração de contrato/interface compartilhada).
2. **Barreira Causal de Release (`is_dependency_release_satisfied`):** quando `release_gate: true`, a onda downstream só é desbloqueada após o merge da onda upstream, publicação da tag/pacote SemVer satisfazendo `required_release` e sincronização do lockfile (`uv lock --upgrade-package`).
3. **Congelamento Intermediário (`WAVE_MERGED` → `FROZEN`):** ao concluir e mergear uma onda intermediária, o estado transiciona para `WAVE_MERGED` / `FROZEN` — **nunca** fecha o Change Proposal, **nunca** arquiva `changes/active/<ID>.md` e **nunca** fecha a Issue originária. Se uma onda downstream falhar (Gate 4), as ondas anteriores já entregues permanecem `FROZEN`.
4. **Consolidação Atômica Global (Gate 5):** somente quando todas as ondas concluem, o harness consolida **todas** as capabilities listadas em `affected_capabilities`, arquiva o Change Proposal, regenera `catalog.yaml` e `Dashboard.base`, promove prompts e encerra todas as Issues.

---

### 3.3. Arquitetura Multi-Agente, Control Plane (`harness-mcp` + CLI) e Language Packs

#### A Regra das 3 Camadas (Zero *Instruction Dilution*)

| Camada | Conteúdo | Custo no prompt inicial |
|---|---|---|
| **1. Invariantes Determinísticos (Hard Gates)** | PEP 8, `isort`, `PYF000`–`PYF007` (sem funções aninhadas, sem herança de built-ins, `NotImplemented` em operadores, sem default mutável, sem `try` aninhado ou em import, sem `_` fora de classe), `complexipy <= 15`, `pyright --strict`, `@pytest.mark.spec("REQ-...")`, bloqueio de push em `main` e de tags. | **0 tokens no prompt inicial.** Aplicados por hooks / `verify_code()`, devolvendo apenas erros curtos e prescritivos quando violados. |
| **2. Orquestração de Estado (Control Plane)** | Descoberta de capability, validação de gates (`Gate 0..5`), geração de lockfiles, ondas topológicas, consolidação de deltas, promoção de prompts e rebuild do catálogo. | **0 tokens de memorização.** Controlados por código Python no `harness-state`. |
| **3. Role Brief Cognitivo** | Apenas o objetivo do papel ativo, permissões de escrita e artefatos mínimos da tarefa atual. | **1.0k a 3.5k tokens por papel.** |

#### Topologia Simétrica: Chat/IDE (`harness-mcp`) ↔ CLI/CI (`harness`)

```mermaid
flowchart TB
    subgraph Surfaces["Superfícies Simétricas (Mesmo Motor)"]
        IDE["Chat / IDE (Antigravity, Claude Code, Gemini)"]
        CLI["CLI / CI / Bots (harness change / bug / cap / learn)"]
    end

    subgraph Core["harness-state (Regras e Control Plane Desacoplado)"]
        MCP["harness-mcp Server (11 tools)\n(cap_tree, cap_get, propose_change, get_role_brief,\nget_language_rules, verify_code, check_drift,\npropose_spec_amendment, advance_gate,\nrun_sensors, validate_diff)"]
        SM["Máquina de Estados & Gates\n(Living Capabilities + Change Proposals)"]
        LP["Language Packs\n(core_rules, spec_router, SPEC-PY-*, sensores AST)"]
        LRN["learner.py\n(harness learn synthesize)"]
    end

    subgraph Agents["Pipeline Multi-Agente (Papéis Estreitos)"]
        A1["1. Navigator\n(read-only)"]
        A2["2. Spec Architect\n(changes/)"]
        A3["3. Test Engineer\n(tests/)"]
        A4["4. Coder\n(src/)"]
        A4B["5. Modularity Reviewer\n(condicional, educativo, read-only)"]
        A5["6. Idiom Reviewer\n(condicional, read-only)"]
        A6["7. Functional & Drift Verifier\n(read-only)"]
    end

    subgraph Deploy["Flywheel de Deploy (Infraestrutura e CI/CD)"]
        RUN["Cloud Runner / GH Actions\n(flock, WIF, Vendor Wheels, Redis, ES, Langfuse)"]
    end

    subgraph SSOT["<project>-spec-hub (GitHub + Obsidian Vault)"]
        CAP["capabilities/<id>/\n(<id>.md + REQ-*.md)"]
        CHG["changes/active|archive/<CHG|BUG>.md"]
        CAT["catalog.yaml + Dashboard.base\n(auto-gerados)"]
    end

    IDE --> MCP
    CLI --> SM
    RUN --> CLI
    MCP <--> SM
    SM --> LP
    SM --> A1 --> A2 --> A3 --> A4 --> A4B --> A5 --> A6
    A4B -.->|"findings 'must' + coaching (max 1 volta)"| A4
    A5 -.->|"findings 'must' (max 2 voltas)"| A4
    A6 -.->|"escape_stage + eventos"| LRN
    LRN -.->|"PRs auditáveis HITL"| LP
    SM <--> CAP
    SM <--> CHG
    CAP --> CAT
```

- **No Chat/IDE:** O `AGENTS.md` / `CLAUDE.md` de cada repositório tem **~25 linhas**, declarando apenas o uso obrigatório do `harness-mcp` (provisionado por `harness mcp config --format opencode|mcp-json`, protegido em `.git/info/exclude`) e delegação por subagentes isolados com `get_role_brief(role, change_path)`.
- **Na CLI / CI / Runner:** O orquestrador chama as **mesmas funções Python** do `harness-state`. No `reusable-agentic-harness.yml`, o runner faz checkout read-only do `spec_hub_repo`, gera configuração efêmera via `harness mcp config` e executa a cadeia de fallback **`opencode (MCP) → pydantic-coder (in-process com PydanticCoderRunner.attach_mcp_server) → aider`**.

#### Os 7 Papéis Especializados

| Papel | Permissão de Escrita | Insumos no Contexto | Orçamento |
|---|---|---|---|
| **1. Navigator** | `read-only` | `catalog.yaml` (resumo) + pedido do usuário ou log curado | ~1.0k tokens |
| **2. Spec Architect** | Apenas `spec-hub/changes/` | Capability alvo + `REQ-*.md` afetados + schema frontmatter/Gherkin (sem regras Python/Git) | ~1.5k tokens |
| **3. Test Engineer** | Apenas `tests/` | Delta aprovado (`REQ-ID` + cenários) + `@pytest.mark.spec` + `Business Rule:` | ~1.2k tokens |
| **4. Coder** | Apenas `src/` | Testes `Red` + contratos da Spec + Language Pack (`core_rules` + prevenção modular Camada 4 + 1–2 specs roteadas por `spec_router.py`) + feedback curto de sensores | ~2.0–3.5k tokens |
| **5. Modularity Reviewer** *(condicional, educativo — `CHG-012`)* | `read-only` | Apenas `ModularitySensorReport` (Camadas 2+3: `LCOM4`, Leiden `ΔQ`, `C_a/C_e/I`, Tarjan SCC, `CC_file`, *Divergent Change* e vetos `anti_split_pair`) + assinaturas/docstrings dos clusters + `LanguagePack.modularity` | ~2.0k tokens (0 se `SKIP`) |
| **6. Idiom Reviewer** *(condicional)* | `read-only` | Apenas `git diff` + specs profundas dos grupos `A`–`E` ativados pelo `spec_router.py` (executa **após** `Modularity Reviewer`) | ~2.0–4.0k tokens |
| **7. Functional & Drift Verifier** | `read-only` | Saída determinística (`pytest`, AST vs. contratos, traceability) + 1 `REQ-ID` por vez no LLM Judge | ~1.5k tokens |

*(No fluxo de bugs, o papel adicional `RCA Investigator` concentra exclusivamente `rca_guidelines.md` e classifica `escape_stage` — detalhado em `./bug-lifecycle-sdd-flow.md` §4.)*

#### Modularidade em 4 Camadas (`CHG-012`) & Defesa em 3 Camadas para Estilo (`Language Packs`)

Os packs residem em `harness_state/catalog/languages/<lang>/` (`python`, `go`, `typescript`), expondo contrato único (`core_rules`, `router`, `deep_specs/`, `sensors`, `modularity`). A fundamentação matemática completa (com 17 referências IEEE) está documentada em [`./modularity-coupling-theory.md`](./modularity-coupling-theory.md).

**Ordem de menor consumo de tokens:** o `Modularity Reviewer` roda **após** os sensores determinísticos + `pytest Green` e **antes** do `Idiom Reviewer`, evitando revisar imports, `__all__`, tipagem e docstrings de arquivos monolíticos que ainda serão divididos. Quando o sensor retorna `τ(f) = SKIP`, o custo é **0 tokens**. Frameworks baseados em JVM/interpretação abstrata (ex.: LiSA) foram **excluídos** do *inner loop* (peso JVM + ausência de frontend oficial para TypeScript); a Camada 2 usa `GraphExtractor` (`Protocol`) + IR JSON `SymbolDependencyGraph` com `TreeSitterGraphExtractor` (0-JVM) como padrão.

```mermaid
flowchart LR
    CP["Control Plane (harness-state)\nInspeciona contratos e arquivos alvo\ncom spec_router.py + prevenção modular"]
    CP -->|"core_rules (~1.5k tokens)\n+ 1-2 SPEC-PY + prevenção C4"| CODER["Coder Agent\n(Edita apenas src/)"]
    CODER --> SENS["Sensores Determinísticos + pytest Green\nruff, isort, pyright strict,\nast_sensor (PYF000-007), complexipy <= 15"]
    SENS -->|"Erro curto (0 tokens de LLM)"| CODER
    SENS -->|"100% Verde"| MODGATE{"modularity_sensor.py\n(Tree-sitter + Git, 0 tokens)\nτ(f) = SKIP | REVIEW"}
    MODGATE -->|"REVIEW"| MODREV["Modularity Reviewer (Read-Only)\nParnas + Ousterhout + Connascence\n+ coaching behavioral_guidance"]
    MODREV -->|"must + split_plan (max 1 volta)\npreservando fachada de contratos"| CODER
    MODGATE -->|"SKIP"| ROUTE{"spec_router.py\nno git diff"}
    MODREV -->|"keep / sem must"| ROUTE
    ROUTE -->|"Sem sinais idiomáticos"| VER["Functional & Drift Verifier"]
    ROUTE -->|"Ativou grupos A..E"| REV["Idiom Reviewer\n(Read-Only: diff + SPEC-PY ativadas)"]
    REV -->|"Findings 'must' (max 2 voltas)"| CODER
    REV -->|"Aprovado"| VER
```

1. **Camada 1 — Prevenção Leve no `Coder` (Just-in-Time):** carrega sempre `fluent-python/SKILL.md` (55 linhas) + `python-style/SKILL.md` (21 linhas) + regras curtas de fronteira modular (`LanguagePack.modularity.prevention_rule_path`) e injeta dinamicamente apenas as `SPEC-PY-*` pertinentes.
2. **Camada 2 — Sensores Determinísticos (Zero LLM):** `ruff`, `isort`, `pyright --strict`, `ast_sensor.py` (`PYF000`–`PYF007`), `complexipy <= 15`, docstrings Google Style e **`modularity_sensor.py`** (`TreeSitterGraphExtractor` + Git: `LCOM4`, Leiden `ΔQ`, `C_a/C_e/I`, Tarjan SCC, *Divergent Change* e *Co-Change Coupling*) rodam via `verify_code()` / `run_sensors()` no inner loop.
3. **Camada 3 — Revisores Condicionais (`read-only`):**
   - **`Modularity Reviewer` (macro-estrutura, educativo):** acionado somente se `τ(f) = REVIEW`. Aplica os filtros de Parnas, Ousterhout e Connascence, respeita vetos `anti_split_pair` do Git e devolve `ModularityReviewVerdict` com `why_split`, `why_keep_together`, `split_plan` (exigindo re-export em fachada se mover contrato público) e **`behavioral_guidance`** (`do`, `dont`, `rationale`). Máx. 1 volta com o `Coder` seguida de revalidação determinística/`Green`.
   - **`Idiom Reviewer` (micro-idioma):** acionado somente após a modularização quando `spec_router.py` detecta sinais dos grupos `A`–`E` nas linhas adicionadas do `git diff`. Retorna JSON estruturado (`file`, `line`, `rule_id`, `severity: must | nit`, `idiomatic_fix`); apenas itens `must` retornam ao `Coder` (máx. 2 iterações).

#### Contrato do Control Plane (`harness-mcp` — 11 Tools ↔ CLI)

Configuração canônica de cliente gerada via `harness mcp config --format opencode|mcp-json` (adicionada de forma idempotente em `.git/info/exclude` salvo `--no-git-exclude`).

| Tool MCP (`harness-mcp`) | Comando CLI Equivalente | Papel / Efeito |
|---|---|---|
| `cap_tree()` | `harness cap tree` | Lista árvore de capabilities, dependências e DAGs do `spec-hub`. |
| `cap_get(capability_id)` | `harness cap show <id>` | Retorna detalhes, contratos, `code_owners` e `REQ-ID`s de uma capability. |
| `propose_change(capability_id, intent, change_type?)` | `harness cap change <id> "<intent>"` | Descobre requisitos relacionados e cria Change Proposal em `changes/active/`. |
| `get_role_brief(role, change_path, target_files?, diff?, language?)` | *(interno ao runner CLI)* | Gera brief isolado e enxuto para um papel multi-agente. |
| `get_language_rules(language?, diff?)` | *(interno / debug)* | Retorna regras `core_rules` e deep specs roteadas do Language Pack. |
| `verify_code(repo_dir, req_ids?)` | `harness cap check-traceability` / `verify-contracts` | Executa Traceability Gate e Contract-to-AST Gate no repositório. |
| `check_drift(repo_dir, change_path?)` | `harness cap check-drift` | Executa AST Drift Sensor (`CONTRACT_DRIFT` e `UNOWNED_CODE`). |
| `propose_spec_amendment(capability_id, summary, req_ids?)` | `harness cap change <id> "<summary>"` | Propõe emenda governada de spec via Change Proposal. |
| `advance_gate(change_path, wave_number)` | `record_wave_completion()` | Registra conclusão de onda (`WAVE_MERGED` → `FROZEN`) e consolida na final. |
| `run_sensors(repo_dir, files?)` | `harness verify` | Executa sensores determinísticos AST e CI/CD com feedback estruturado. |
| `validate_diff(repo_dir, req_ids?, diff?)` | `harness judge` | Avalia diff contra requisitos via `PydanticValidatorRunner` (`AgentRole.VERIFIER`). |
| *(executado por cron/CLI)* | `harness learn synthesize --days 7` | Agrega telemetria de sensores + `escape_stage` de bugs e gera propostas de prevenção. |

---

### 3.4. Garantia Funcional Bidirecional (`Spec ↔ Code`) e Cross-Repo Gate

| Direção | Trava Determinística | Comportamento |
|---|---|---|
| **Spec → Code** | **1. Traceability Gate** | Todo `REQ-ID` ativo/modificado no delta **exige** ≥ 1 teste executável marcado com `@pytest.mark.spec("REQ-...")` (coletado via `pytest --collect-only`). Sem teste verde = PR bloqueado. |
| **Spec → Code** | **2. Contract-to-AST Gate** | Compara estruturalmente a **AST real** dos módulos em `code_owners` (classes, métodos, parâmetros, tipos e schemas Pydantic/OpenAPI) contra `contracts` da capability. |
| **Spec → Code** | **3. Fail-First Proof** | Para novos requisitos e correções de bug, o orquestrador comprova que o teste `@pytest.mark.spec("REQ-...")` **falha antes** da mudança em `src/` (`Red`) e **passa depois** (`Green`). |
| **Code → Spec** | **4. AST Drift Sensor** | No pre-commit/CI do spoke: (a) assinatura/contrato público alterado sem `Change Proposal` → `CONTRACT_DRIFT` (oferece `harness sync code-to-spec`); (b) novo símbolo público sem capability dona → `UNOWNED_CODE`; (c) refatoração interna com contratos intactos e testes `@spec` verdes → **passa livre**. |

**LLM-as-a-Judge (Pydantic AI — `PydanticValidatorRunner`) Pós-Sensores:**
- Só executa **depois** que as 4 travas determinísticas passam 100%.
- Utiliza **`PydanticValidatorRunner`** (`AgentRole.VERIFIER`, `pydantic-ai-slim[openai]` com `PromptedOutput` e `FunctionalRuleBattery`: 3 `PydanticRuleMetric` de diretriz única negativa com maioria de 3 votos; tier primário `LLM_JUDGE_MODEL` e fallback `LLM_JUDGE_FALLBACK_MODEL` configurados no flywheel). Zero dependência de DeepEval.
- **Override HITL auditável em release:** `reusable-release.yml` e `reusable-flywheel-release.yml` expõem `judge_override_reason` exclusivamente via `workflow_dispatch` (ignorado em pushes automáticos) para contornar falsos positivos comprovados com trilha de auditoria completa.
- **Bugs unificados:** todo bug entra como `changes/active/BUG-XXX.md` ancorado em `capability` + `REQ-ID` (**Tipo A** adiciona cenário de regressão; **Tipo B** altera/adiciona `REQ-ID` com Gate 2 Humano). Detalhes normativos em `./bug-lifecycle-sdd-flow.md`.

---

### 3.5. State Tracker (Redis), Telemetria (Elasticsearch) e Prompt Governance (Langfuse)

#### Esquema no Barramento Redis (`<REDIS_HOST>:6379`) e Túnel SSH

```text
change:<change_id>
  -> {
       "change_id": "CHG-015",
       "change_type": "feature",
       "spec_hub_sha": "<commit-sha>",
       "product": ["harness"],
       "primary_capability": "capability-registry",
       "affected_capabilities": ["capability-registry", "quality-gates"],
       "waves": {
         "wave-1": { "wave": 1, "capability": "capability-registry", "repo": "repo-sdk", "branch": "change/chg-015-w1-repo-sdk", "depends_on": [], "release_gate": false, "required_release": null, "status": "FROZEN" },
         "wave-2": { "wave": 2, "capability": "quality-gates", "repo": "app-crm", "branch": "change/chg-015-w2-app-crm", "depends_on": [1], "release_gate": true, "required_release": "repo-sdk>=0.9.0", "status": "IN_PROGRESS" }
       }
     }
```

- **Acesso remoto seguro (Local-First):** túnel SSH configurável pelo `SSHTunnelManager` em `local.mk` / `config.yaml`:
  ```bash
  ssh -p <SSH_PORT> -N -L 6379:<REDIS_HOST>:6379 <USER>@<SSH_BASTION_HOST>
  ```
- O `Cloud Runner` acessa `<REDIS_HOST>:6379` diretamente pela rede privada.

#### Telemetria Analítica no Elasticsearch (`harness-sensor-telemetry`)

- **Interno (`Cloud Runner`):** `<ES_INTERNAL_URL>`.
- **Externo (Local / Spoke CI):** `<ES_EXTERNAL_URL>` com Bearer Token `ES_TOKEN`.
- **Eventos indexados:** violações de sensores (`PYF*`, `complexipy`, `CONTRACT_DRIFT`, `UNOWNED_CODE`, `modularity_sensor`, findings `must` do `Modularity Reviewer` e `Idiom Reviewer`), vereditos do Judge por `REQ-ID` e eventos estruturados de bugs/RCAs (`escape_stage`, `ishikawa_axis`, `capability`, `root_cause_category`) — alimentando o motor de melhoria contínua (§5).

#### Governança de Prompts (Langfuse SSOT)

1. **Escopo:** obrigatório quando o Change Proposal declara `prompts:` (prompts de domínio da aplicação).
2. **Pull Obrigatório do SSOT (1º Passo):** sempre que for identificada uma mudança de prompt, o **primeiro passo obrigatório** antes de qualquer edição é baixar a última versão do Langfuse (fonte da verdade), gravando o snapshot de referência em `.harness/langfuse-ssot/`.
3. **Fase de Onda (`draft`):** durante a execução da onda, o agente edita a partir da versão baixada do Langfuse, atualiza o fallback local e salva a nova versão como `draft` no Langfuse, preservando `production` intacta.
4. **Fechamento Transacional (`production`):** após 100% no Gate e confirmação do operador, a promoção é **atômica** (primeira falha aborta o fechamento antes de mergear PRs ou encerrar Issues). Se o Langfuse não estiver configurado, o fechamento não bloqueia e lista os prompts pendentes de promoção manual.

---

## 4. Ciclo de Vida Simétrico, Gates Humanos e Fluxos Operacionais

### 4.1. As 6 Atividades Canônicas Simétricas

| # | Atividade | O Que Faz | Chat/IDE (`harness-mcp`) & CLI Local | Cloud CI/CD (`Cloud Runner`) |
|---|---|---|---|---|
| **1** | **`init`** | Detecta linguagens, instala hooks/`justfile`/`.harness/` e `AGENTS.md` enxuto (~25 linhas). | `harness init` + servidor `harness-mcp` ativo. | `harness init --ci` após clonar spoke. |
| **2** | **`propose / plan`** | `Navigator` localiza `capability` + `REQ-ID`; `Spec Architect` gera `changes/active/<CHG\|BUG>.md`; calcula ondas (`manifest.yaml`); grava `.harness/spec-lock.json` e estado no Redis. | `propose_change` / `harness cap change` (PR no hub + issues *sem* `agent-run`). | PR/merge em `changes/active/` dispara `spec-dispatch.yml` (issues *com* `agent-run` na Onda 1). |
| **3** | **`implement`** | Executa `Test Engineer` (`Red`) → `Coder` (`Language Pack` dinâmico até `Green`) por ondas topológicas. | Subagentes isolados com `get_role_brief` ou `harness change run <id>`. | `agentic-harness.yml` sob lock de concorrência (`pydantic-coder` ou headless). |
| **4** | **`verify`** | Executa sensores determinísticos (`ruff`, `isort`, `pyright`, `ast_sensor`, `complexipy`, `modularity_sensor`, `pytest`, Traceability), `Modularity Reviewer` condicional/educativo (`CHG-012`) e `Idiom Reviewer` condicional (`A`–`E`). | `verify_code` / `harness change verify <id>` + abre PR no spoke. | Mesmo `just verify` + `Modularity Reviewer` + `Idiom Reviewer`; abre PR e marca `READY` no Redis. |
| **5** | **`gate`** | Executa as 4 travas (`Traceability`, `AST ↔ contracts`, `Fail-First`, `Drift`), Judge por `REQ-ID` e promoção Langfuse (`production`). | Confirmação `[y/N]` no terminal (retém estado `AWAITING_CLOSE` se recusado). | `cross-repo-gate.yml` no `Cloud Runner`. |
| **6** | **`consolidate`** | Aplica delta de `changes/active/` em `capabilities/`, arquiva em `changes/archive/`, regenera `catalog.yaml` e `Dashboard.base`, emite telemetria (`escape_stage` em bugs) e fecha Issues. | Automático ao confirmar Gate 5. | Automático após merge transacional no Gate 5. |

---

### 4.2. Os 5 Gates Humanos e Matriz de Simetria Canônica

```mermaid
flowchart TD
    subgraph GATES["Gates Humanos Obrigatórios (Simétricos)"]
        G1["Gate 1: Criação de Novo Repositório"]
        G2["Gate 2: Aprovação do Change Proposal (PR no spec-hub)"]
        G3["Gate 3: Revisão e Merge do PR em cada Spoke"]
        G4["Gate 4: Retomada Humana após Falha de Sensor"]
        G5["Gate 5: Fechamento Transacional + Langfuse + Consolidação"]
    end

    subgraph LOCAL["Fluxo Local / Chat (MCP + CLI)"]
        L1["propose_change / harness cap change"] --> L2{"Novo repo?"}
        L2 -- Sim --> G1
        G1 --> L3["gh repo create + clone + init"]
        L2 -- Não --> G2
        L3 --> G2
        G2 --> L4["Test Engineer -> Coder -> Modularity Reviewer -> Idiom Reviewer"]
        L4 -- OK --> G3
        L4 -- Falha --> G4
        G4 --> L4
        G3 --> G5
    end

    subgraph CLOUD["Fluxo Cloud (Cloud Runner)"]
        C1["PR em changes/active/ no spec-hub"] --> C2{"Novo repo?"}
        C2 -- Sim --> G1
        G1 --> G2
        C2 -- Não --> G2
        G2 -->|"Merge na main"| C3["spec-dispatch.yml (Onda 1 + spec-lock.json)"]
        C3 --> C4["agentic-harness.yml (Cloud Runner)"]
        C4 -- OK --> G3
        C4 -- Falha --> G4
        G4 --> C4
        G3 -->|"cross-repo-gate.yml"| G5
    end
```

| Dimensão | Local-First / Chat (`harness-mcp` + CLI) | Cloud (Flywheel + `Cloud Runner`) |
|---|---|---|
| **Gate 1 (Novo Repo)** | Prompt `[y/N]` antes de `gh repo create`. | GitHub Environment Approval / Code Owner no hub. |
| **Gate 2 (Change/Spec)** | Aprovação do `changes/active/<ID>.md` (`harness change approve` ou PR). | Code Review e Merge do PR em `changes/active/` na `main` do hub. |
| **Gate 3 (Código)** | PR aberto no spoke; revisão e merge humano (proibido push na `main`). | PR aberto no spoke; revisão e merge humano (proibido push na `main`). |
| **Gate 4 (Falha)** | Pausa na onda; retomada via `harness change continue <id>`. | Sub-issue marcada `agent-error`; retry cirúrgico da tarefa. |
| **Gate 5 (Fechamento)** | Confirmação explícita `[y/N]`; consolida capability, arquiva delta, promove Langfuse, emite telemetria, fecha Issues. | `cross-repo-gate.yml` executa o mesmo fechamento transacional. |
| **Estado e Lock** | Barramento Redis via túnel SSH seguro. | Mesmo barramento Redis via rede interna. |

---

### 4.3. Fluxo Local-First / Interativo e Configuração Local

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Dev (Obsidian / Chat IDE)
    participant Hub as <project>-spec-hub (GitHub + Vault)
    participant MCP as harness-state (MCP / CLI)
    participant Redis as Redis (<REDIS_HOST>:6379 via SSH)
    participant Spoke1 as Spoke Onda 1 (SDK)
    participant Spoke2 as Spoke Onda 2 (App)
    participant Langfuse as Langfuse SSOT

    Dev->>Hub: Navega capabilities via Obsidian (`Dashboard.base`)
    Dev->>MCP: `propose_change(cap_id, intent)` em branch `change/CHG-015`
    MCP->>Hub: Cria `changes/active/CHG-015.md` + abre PR (Gate 2)
    Dev->>Hub: Aprova/mergeia Gate 2
    MCP->>Redis: Registra grafo de ondas (Onda 1 -> Onda 2)
    MCP->>Spoke1: Grava `.harness/spec-lock.json` (read-only, SHA do hub)
    MCP->>Spoke2: Grava `.harness/spec-lock.json` (read-only, SHA do hub)

    Note over MCP,Spoke1: Onda 1 (Subagentes isolados)
    MCP->>Spoke1: Test Engineer (Red) -> Coder (Language Pack) -> Modularity Reviewer (cond.) -> Idiom Reviewer (cond.)
    opt Necessidade de ajuste de contrato
        MCP->>Hub: `propose_spec_amendment` na branch do hub (nunca edita lockfile)
    end
    MCP->>Spoke1: `verify_code` + `check_drift` -> abre PR
    MCP->>Redis: Marca Onda 1 como READY (+ release quando aplicável)

    Note over MCP,Spoke2: Onda 2 (após release da Onda 1)
    MCP->>Spoke2: Atualiza dependência (`uv lock --upgrade-package`), executa papéis + PR
    MCP->>Redis: Marca Onda 2 como READY

    Note over MCP,Hub: Gate 5 — Fechamento Transacional
    MCP->>MCP: 4 Travas Determinísticas + Judge por REQ-ID
    MCP->>Dev: Solicita confirmação explícita `[y/N]`
    Dev-->>MCP: Confirma fechamento
    MCP->>Langfuse: Promove prompts `draft -> production` (atômico)
    MCP->>Hub: Consolida delta em `capabilities/`, arquiva `CHG-015.md`, rebuild `catalog.yaml` & `Dashboard.base`
    MCP->>Redis: Marca `CHG-015` como MERGED
```

#### Configuração Local (`~/.config/harness/config.yaml` e `<modulo>/.harness/config.yaml`)

Precedência: `--config` ➔ `$HARNESS_CONFIG_FILE` ➔ `<modulo>/.harness/config.yaml` ➔ `~/.config/harness/config.yaml`. Segredos e endpoints reais ficam exclusivamente em arquivos locais não versionados (`~/.harness-secrets.env`, `local.mk`).

```yaml
version: "2.0"

secrets:
  env_file: "~/.harness-secrets.env"

ssh_tunnel:
  enabled: true
  auto_open_on_run: true
  host: "<SSH_BASTION_HOST>"
  user: "<USER>"
  port: 22
  local_bind_host: "127.0.0.1"
  local_bind_port: 6379
  remote_target_host: "<REDIS_HOST>"
  remote_target_port: 6379
  connect_timeout_seconds: 5

redis:
  internal_host: "<REDIS_HOST>"
  internal_port: 6379
  external_host: "127.0.0.1"
  external_port: 6379
  db: 0

elasticsearch:
  internal_url: "<ES_INTERNAL_URL>"
  external_url: "<ES_EXTERNAL_URL>"
  index: "harness-sensor-telemetry"

llm:
  internal_base_url: "<LLM_INTERNAL_URL>"
  external_base_url: "<LLM_EXTERNAL_URL>"
  default_model: "<PRIMARY_MODEL>"
  judge_fallback_model: "<FALLBACK_MODEL>"
  judge_model: "<JUDGE_MODEL>"

spec_hub:
  default_repo: "<org>/<project>-spec-hub"
  local_relative_path: "../<project>-spec-hub"
```

**Operação Híbrida Multi-Ambiente:** graças ao estado no Redis (`<REDIS_HOST>:6379`), é possível iniciar a Onda 1 no desktop, retomar a Onda 2 no notebook via `harness change continue CHG-015`, ou delegar a execução remota adicionando a label `agent-run` na issue da Onda 2.

---

### 4.4. Fluxo Cloud / Remoto Desatendido (`Cloud Runner`)

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Dev / Arquiteto
    participant Hub as <project>-spec-hub
    participant Redis as Redis (<REDIS_HOST>:6379)
    participant Spoke1 as Spoke Onda 1
    participant Spoke2 as Spoke Onda 2
    participant Runner as Cloud Runner (Flywheel)
    participant Langfuse as Langfuse SSOT

    Dev->>Hub: Abre PR em `changes/active/CHG-015.md` e mergeia (Gate 2)
    Hub->>Runner: `spec-dispatch.yml` resolve ondas e gera `.harness/spec-lock.json`
    Hub->>Redis: Registra grafo (Onda 1: PENDING, Onda 2: BLOCKED)
    Hub->>Spoke1: Abre Issue Onda 1 COM label `agent-run`
    Hub->>Spoke2: Abre Issue Onda 2 SEM label `agent-run`

    Spoke1->>Spoke1: `.github/workflows/agent.yml` (WIF + vendor-wheels)
    Spoke1->>Runner: `repository_dispatch` -> `agentic-harness.yml`
    Runner->>Runner: Lock de concorrência, injeta `UV_FIND_LINKS`, `harness init --ci`
    Runner->>Runner: `harness change run CHG-015 --ci` (7 papéis; fallback configurado)
    Runner->>Spoke1: Sensores + Drift + Modularity Reviewer + Idiom Reviewer OK -> abre PR
    Runner->>Redis: Atualiza Onda 1 -> READY (release desbloqueia Onda 2)

    Redis->>Spoke2: Adiciona `agent-run` na Issue Onda 2
    Spoke2->>Runner: Dispatch com vendor-wheels atualizados
    Runner->>Spoke2: Executa papéis + verify -> abre PR da Onda 2
    Runner->>Redis: Atualiza Onda 2 -> READY

    Redis->>Runner: Dispara `cross-repo-gate.yml`
    Runner->>Runner: 4 Travas Determinísticas + Judge por REQ-ID
    Runner->>Langfuse: Promove prompts `draft -> production` (atômico)
    Runner->>Spoke1: Merge PR + fecha Issue
    Runner->>Spoke2: Merge PR + fecha Issue
    Runner->>Hub: Consolida delta em `capabilities/`, arquiva `CHG-015.md`, rebuild `catalog.yaml` & `Dashboard.base`
```

#### Workflows Reutilizáveis no `harness-state` & Thin Callers Multi-Flywheel (`SPEC-015` / `SPEC-016`)

Os flywheels e Spec Hubs **não copiam nem mantêm lógica de workflow**: consomem *thin callers* gerados pelo catálogo canônico via `harness flywheel update . --harness-ref main --no-sync` e `harness hub update . --harness-ref main --no-superpowers`.

| Workflow Reutilizável (`harness-state`) | Responsabilidade de Execução |
|---|---|
| **`reusable-spec-dispatch.yml`** | Dispara em PRs/merges de `changes/active/**` e `capabilities/**` (com `harness_state_ref`); instala `harness-state` direto via `uv run --no-project --with` (sem clonar flywheel), gera `.harness/spec-lock.json` nos spokes e cria issues de onda. |
| **`reusable-agentic-harness.yml`** | Faz checkout read-only do `spec_hub_repo`, provisiona `harness mcp config --format opencode` efêmero, executa fallback **`opencode (MCP) → pydantic-coder (attach_mcp_server) → aider`** sob lock de concorrência e aplica **`LOCKED_REQ_ARGS`** (`check-traceability`, `verify-contracts`, `check-drift`). |
| **`reusable-cross-repo-gate.yml`** | Faz checkout do `spec-hub`, executa primeiro as travas determinísticas (`check-traceability`, `verify-contracts`, `check-drift`) e, somente após 100% verde, roda o Judge **Pydantic AI** (`PydanticValidatorRunner`). |
| **`reusable-bug-post-merge.yml`** | Suporta os inputs opcionais `bug_change_path` e `wave_number`; quando informados, faz checkout do `spec-hub` e chama `record_wave_completion()` para avançar o estado da onda do `BUG-XXX`. |
| **`reusable-flywheel-learner.yml`** | Executa **`harness learn synthesize --days <N>`** (100% agnóstico de `flywheel.learner`) sobre o `spec-hub` e abre PRs auditáveis HITL no repositório alvo. |
| **`reusable-release.yml` / `reusable-flywheel-release.yml`** | Gate síncrono pré-corte com `PydanticValidatorRunner` e *escape hatch* HITL auditável `judge_override_reason` exclusivo via `workflow_dispatch`. |

---

### 4.5. Como Executar o Novo Fluxo (Runbook Operacional)

Consulte o guia detalhado em [`../flow.md`](../flow.md) e a referência de flags em [`../cli.md`](../cli.md). Resumo executável:

1. **Setup local (Vault Obsidian + MCP):**
   ```bash
   harness mcp config --format opencode --target-dir . --spec-hub-dir ../<project>-spec-hub
   harness mcp list-tools --spec-hub-dir ../<project>-spec-hub
   ```
2. **Feature (`CHG-XXX`) em Ondas Topológicas:**
   ```bash
   harness cap tree --spec-hub-dir ../<project>-spec-hub
   harness cap change <capability-id> "<intenção>" --change-type feature --spec-hub-dir ../<project>-spec-hub
   # após implementar testes @pytest.mark.spec e src/:
   harness cap check-traceability --req REQ-XX-01 --repo-dir .
   harness cap verify-contracts --repo-dir . --spec-hub-dir ../<project>-spec-hub
   harness cap check-drift --repo-dir . --spec-hub-dir ../<project>-spec-hub --change ../<project>-spec-hub/changes/active/CHG-XXX.md
   harness cap build-catalog --spec-hub-dir ../<project>-spec-hub --with-dashboard
   ```
3. **Bug Unificado (`BUG-XXX`):**
   ```bash
   harness cap change <capability-id> "<sintoma>" --change-type bug --spec-hub-dir ../<project>-spec-hub
   harness bug logs --container <app> --severity ERROR --since 1h
   harness bug run <issue-id>
   harness bug finish <issue-id> --pr <num>
   harness learn synthesize --days 7 --spec-hub-dir ../<project>-spec-hub
   ```
4. **Propagação Multi-Flywheel / Multi-Hub (`SPEC-015` / `SPEC-016`):**
   ```bash
   harness flywheel update . --harness-ref main --no-sync
   harness hub update . --harness-ref main --no-superpowers
   ```
5. **Override HITL Auditável do Judge em Release:**
   Dispare `release.yml` via `workflow_dispatch` informando `judge_override_reason` (ignorado em pushes automáticos).

---

## 5. Melhoria Contínua Orientada por Bugs e Telemetria (Agentic Flywheel Loop)

Todo defeito identificado e toda violação recorrente de sensor alimentam um **ciclo fechado de prevenção estrutural** (*Cybernetic Regulation*). As regras de síntese residem em **`harness-state/src/harness_state/learner.py`** (`harness learn synthesize`), enquanto o agendamento, acesso ao Elasticsearch e abertura de PRs pertencem ao **`flywheel-learner.yml`** no flywheel de deploy.

```mermaid
flowchart LR
    BUG["Bug Resolvido\n(changes/archive/BUG-XXX.md)"] --> ESC["Cadência 1: RCA + harness bug finish\n(escape_stage, ishikawa_axis,\nroot_cause_category, proposed_prevention)"]
    SENS["Execuções de Sensores\n(PYF*, complexipy, CONTRACT_DRIFT,\nModularity/Idiom Reviewer)"] --> ES["Backend de Telemetria\n(Elasticsearch: harness-sensor-telemetry)"]
    ESC --> ES
    ES --> LRN["Cadência 2: harness_state.learner\n(harness learn synthesize --days 7)\nPrioridades 1 -> 4"]
    LRN --> WF["flywheel-learner.yml (Cloud Runner)\nExecução Agendada (HITL)"]
    WF --> PR1["PR -> harness-state\n(Sensores AST / Language Packs / Evals)"]
    WF --> PR2["PR -> <project>-spec-hub\n(capability_hotspot / invariantes)"]
    WF --> PR3["PR -> Flywheel de Deploy\n(Infra / Runner / CI em infra_env_gap)"]
    PR1 -.->|"Menos bugs e regressões"| BUG
    PR2 -.->|"Capabilities blindadas"| BUG
    PR3 -.->|"Ambiente estável"| BUG
```

### 5.1. Classificação Obrigatória de Escape (`escape_stage`)

Ao concluir a RCA de qualquer bug, o `RCA Investigator` classifica **onde a barreira de prevenção falhou**:

| `escape_stage` | Significado | Ação de Prevenção Gerada |
|---|---|---|
| `spec_gap` | Ambiguidade ou omissão na Living Capability Spec | Corrigido no **Tipo B** + novo cenário em `REQ-*.md`. |
| `test_gap` | Faltou teste de contrato ou caso de borda | Cenário de regressão + `@pytest.mark.spec` / `@pytest.mark.bug`. |
| `sensor_gap` | Anti-padrão detectável estaticamente passou sem alerta | Candidato a nova regra determinística em `ast_sensor.py` / `drift_sensor.py` / linter. |
| `language_pack_gap` | Erro idiomático recorrente de linguagem ou framework | Candidato a novo par *Anti-padrão → Forma idiomática* em `SPEC-PY-*` + sinal em `spec_router.py`. |
| `role_prompt_gap` | Desvio de comportamento de um papel multi-agente | Candidato a ajuste cirúrgico em `runtimes/roles.py` (sem ultrapassar teto de tokens). |
| `infra_env_gap` | Falha de ambiente, runner, dependência ou CI | Candidato a ajuste de deploy/IaC no flywheel (nunca mascarado em `src/`). |

### 5.2. As Duas Cadências e a Hierarquia de Prevenção (Sem *Prompt Bloat*)

- **Cadência 1 — Imediata no `harness bug finish`:** grava `escape_stage`, `ishikawa_axis`, `root_cause_category` e `proposed_prevention` em `changes/archive/BUG-XXX.md` e emite o evento estruturado para o índice `harness-sensor-telemetry`.
- **Cadência 2 — Síntese Periódica (`harness learn synthesize` + `flywheel-learner.yml`):** cruza violações de sensores com reincidência de `escape_stage` e propõe correções respeitando rigorosamente a **Hierarquia de Prevenção** (sempre o mecanismo mais determinístico primeiro):
  1. **Prioridade 1 — Novo Sensor Determinístico** (`ast_sensor.py` / `drift_sensor.py` / linter): **0 tokens** extras no prompt; bloqueia reincidência em AST/CI.
  2. **Prioridade 2 — Evolução de `Language Pack`** (`deep_specs/` + `spec_router.py`): adiciona exemplo *Anti-padrão → Forma idiomática* carregado só sob demanda (nunca incha `AGENTS.md`).
  3. **Prioridade 3 — `capability_hotspot` & Evals:** sinaliza capabilities com bugs recorrentes no `Dashboard.base` e adiciona casos de regressão em `tests/evals/`.
  4. **Prioridade 4 — Ajuste Cirúrgico de *Role Brief*** (`runtimes/roles.py`): último recurso, preservando orçamento de tokens (≤ 1.5k–3.5k) e removendo diretrizes obsoletas.
- **Governança HITL:** o `flywheel-learner.yml` **sempre abre Pull Requests auditáveis** (nunca mergeia regras automaticamente).

---

## 6. Ambientes Herméticos (Dagger) e Dependências Privadas Cross-Repo (WIF + Vendor Artifacts)

### 6.1. Dockerfile Customizado por Projeto (Dagger)

A extração de AST, validação de tipos e execução de testes utilizam a imagem Docker do próprio repositório alvo, isolando o host:

```python
"""Pipeline Dagger executando no ambiente hermético do módulo alvo."""
import dagger


async def run_project_discovery(repo_path: str) -> tuple[str, str]:
    """Constrói o container do projeto a partir de seu Dockerfile e extrai AST e type check.

    Args:
        repo_path: Caminho local para a raiz do repositório do módulo.

    Returns:
        Tupla contendo a saída da AST (tree-sitter) e o resultado do type check.
    """
    async with dagger.Connection() as client:
        context = client.host().directory(repo_path)
        project_container = context.docker_build()
        analysis_container = (
            project_container
            .with_directory("/workspace", context)
            .with_workdir("/workspace")
        )
        ast_output = await analysis_container.with_exec(["tree-sitter", "dump"]).stdout()
        type_check = await analysis_container.with_exec(["just", "check"]).stdout()
        return ast_output, type_check
```

### 6.2. Resolução de Dependências Privadas (WIF + Vendor Artifacts Pattern)

Quando um spoke despacha execução para o `Cloud Runner`, o runner não armazena chaves permanentes de registro privado. O próprio spoke empacota suas dependências privadas antes do dispatch:

1. **Autenticação exclusiva via WIF:** `google-github-actions/auth@v2` usando `vars.GCP_WIF_PROVIDER` e `vars.GCP_WIF_SA_EMAIL` (`id-token: write`). Proibido uso de chaves JSON estáticas.
2. **Descoberta dinâmica no `uv.lock`:** identifica todos os pacotes cuja origem não seja o PyPI público (`https://pypi.org/simple`), sem listas hardcoded.
3. **Upload do artefato `vendor-wheels`:** executa `uv pip download <pacotes_nao_pypi> --dest .vendor_wheels/ --no-deps` com `retention-days: 1` e envia `origin_run_id` no dispatch.
4. **Injeção no runner (`UV_FIND_LINKS`):** o flywheel baixa via `gh run download` e exporta `export UV_FIND_LINKS="$PWD/.vendor_wheels"`, garantindo execução hermética de `just verify`.

---

## 7. Roadmap de Implementação (4 Fases) e Estratégia de Migração

**Migração das specs legadas (regra *boy scout*):** não realizar reescrita "big bang". Mover `SPEC-002..014` para `specs/archive/` congeladas como histórico; sempre que uma área for alterada (feature ou bug), extrair e consolidar a respectiva capability no novo formato.

| Fase | Repositórios & Entregas Concretas | Critério Objetivo de Aceitação |
|---|---|---|
| **Fase 1 — Fundação de Capacidades & Vault Obsidian** | • **`harness-state`**: corrigir `audit_capability` (chaves reais do `context_map`) e `update_spec_status` (`spec_id` vs. `id`) em `capabilities.py`; suportar schema `.md` com frontmatter + `depends_on_capabilities` + `code_owners` + `contracts`; implementar gerador de `catalog.yaml` (com `capability_dag` e `repo_dag`) e `Dashboard.base` + `harness cap tree\|show`.<br>• **`<project>-spec-hub`**: quebrar capability monolítica em capabilities coesas (`spec-lifecycle`, `capability-registry`, `agent-runtime`, `quality-gates`, `bug-lifecycle`, `conversational-interface`), configurar `.gitignore` do `.obsidian/` e `Dashboard.base`. | Navegação 100% por capabilities reais na CLI e no Obsidian (Graph View + Bases); `contracts` extraídos 100% da AST real; `capability_dag` acíclico validado. |
| **Fase 2 — Bidirecionalidade `Spec ↔ Code` & Ondas Compostas** | • **`harness-state`**: adicionar marker `@pytest.mark.spec("REQ-...")` e Traceability Gate; substituir `contracts.py` por comparador `AST real ↔ contracts`; criar `sensors/drift_sensor.py` (`CONTRACT_DRIFT`, `UNOWNED_CODE`); implementar `calculate_composite_waves` (DAG composto, detecção de ciclos, `release_gate`, `WAVE_MERGED`/`FROZEN`), consolidador global atômico `changes/active/ → capabilities/ + changes/archive/` e gerador de `.harness/spec-lock.json`.<br>• **Flywheel de Deploy**: adaptar `spec-dispatch.yml`, `cross-repo-gate.yml` e `capabilities-sync.yml` para lockfiles, ondas compostas e gates determinísticos. | Alterar contrato público sem Change Proposal quebra o CI (`CONTRACT_DRIFT`); alterar `REQ-ID` sem teste `@pytest.mark.spec` quebra o CI; ciclos no DAG bloqueiam planejamento; ondas intermediárias preservam `WAVE_MERGED`/`FROZEN` sem consolidação prematura. |
| **Fase 3 — Control Plane MCP, Multi-Agente & Language Packs** | • **`harness-state`**: empacotar `catalog/languages/python/` (`fluent-python`, `python-style`, `SPEC-PY-01..13`, `spec_router.py`, sensores AST); criar `runtimes/roles.py` (6 papéis + briefs enxutos); implementar execução real em `runtimes/pydantic_coder.py`; criar `mcp_server.py` (`harness mcp serve`); enxugar `AGENTS.md`/`CLAUDE.md` para ~25 linhas.<br>• **Flywheel de Deploy**: atualizar `agentic-harness.yml` para `harness change run --ci`. | Agente no Chat/IDE (MCP) e runner na CLI/CI obedecem aos mesmos gates com <= 3.5k tokens por papel; `Idiom Reviewer` dispara somente quando `spec_router.py` detecta sinais `A`–`E`. |
| **Fase 4 — Fluxo de Bug Unificado & Melhoria Contínua** | • **`harness-state`**: unificar `BugPlan` com `ChangeProposal` em `bug.py`; resolver `capability` + `REQ-ID` via `code_owners`; implementar ramificação Tipo A vs. Tipo B, papel `RCA Investigator` com `escape_stage`, consolidação em `harness bug finish` e motor `learner.py` (`harness learn synthesize`).<br>• **Flywheel / Bots**: adaptar triggers de issues/threads para `changes/active/BUG-XXX.md` e atualizar `flywheel-learner.yml` para consumir `harness learn synthesize` abrindo PRs auditáveis. | Nenhum bug é fechado sem cenário (Tipo A) ou requisito (Tipo B) consolidado na capability + `escape_stage` telemetrado; síntese periódica abre PRs pela Hierarquia de Prevenção (Prioridades 1–4). |
