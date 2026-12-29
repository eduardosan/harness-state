# Arquitetura e Especificação: Ciclo de Resolução de Bugs Guiado por Living Capability Specs

> **Documento Oficial da Estratégia-Alvo de Engenharia de Defeitos (SDD).**  
> Formaliza o ciclo unificado de triagem, reprodução Fail-First (TDD `Red`), análise de causa raiz (RCA), correção multi-agente, reconciliação com as **Living Capability Specs** e **melhoria contínua orientada por bugs**, operando de forma simétrica via CLI, `harness-mcp` (Chat/IDE) e runners remotos.  
> **Documentos complementares:** [`./federated-sdd-platform.md`](./federated-sdd-platform.md) (plataforma e deploy) e [`./modularity-coupling-theory.md`](./modularity-coupling-theory.md) (teoria IEEE de acoplamento/modularidade — `CHG-012`).

---

## 1. Visão Geral, Fronteira de Desacoplamento e Princípios Operacionais

No ecossistema SDD Federado e **Capability-First**, features e bugs convergem para o **mesmo modelo de mudança** (`Change Proposal` sobre Living Capability Specs), diferenciando-se apenas pela entrada (relato de sintoma e logs) e realimentando o sistema no fechamento:

```text
┌────────────────────────────────────────────────────────────────────────────────────────┐
│         CONVERGÊNCIA DE FLUXOS & MELHORIA CONTÍNUA (LIVING CAPABILITY SPECS)           │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Fluxo de Feature (Top-Down):                                                           │
│   Intenção -> Navigator -> Spec Architect -> changes/active/CHG-XXX.md                 │
│   -> Gate 2 -> .harness/spec-lock.json -> Test Engineer (Red) -> Coder (Green)         │
│   -> Modularity Reviewer (condicional, educativo) -> Idiom Reviewer (condicional)      │
│   -> Verifier -> Consolidação na Capability                                            │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Fluxo de Bug (Bottom-Up Unificado + Aprendizado Contínuo):                             │
│   Relato + Log Curado (WIF < 500ms) -> Navigator / Triage (code_owners -> REQ-ID)      │
│   -> changes/active/BUG-XXX.md [Tipo A: Regressão | Tipo B: Lacuna/Gate 2]             │
│   -> Test Engineer (Red + @spec + @bug) -> RCA Investigator (Ishikawa + 5 Whys         │
│      + escape_stage) -> Coder (Green + Language Pack) -> AST Drift Sensor              │
│   -> Modularity Reviewer (condicional) -> Idiom Reviewer (condicional) -> Verifier     │
│   -> harness bug finish -> Consolidação na Capability + Telemetria                     │
│   -> harness learn synthesize (PRs HITL)                                               │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 1.1. Fronteira de Desacoplamento (`harness-state` vs. Flywheels de Deploy)

O **`harness-state`** é o pacote Python desacoplado e instalável em múltiplos flywheels. Todas as regras ficam nele; cada flywheel provê apenas os elementos de deploy:

| Camada | Pertence ao `harness-state` (Regras & Motor) | Pertence ao Flywheel (Deploy & Infra) |
|---|---|---|
| **Modelo de Bug e Spec** | `ChangeProposal` unificado, classificação Tipo A / Tipo B, resolução `code_owners`, schema `BUG-XXX.md`, bloqueio anti-drift e consolidação na capability. | Disparo de workflows CI/CD, automação de PRs e sincronização do `<project>-spec-hub`. |
| **Multi-Agente e Regras** | Papéis enxutos (`Navigator / Triage`, `Spec Architect`, `Test Engineer`, `RCA Investigator`, `Coder`, `Modularity Reviewer`, `Idiom Reviewer`, `Verifier`), `Language Packs` (`fluent-python`, `python-style`, `SPEC-PY-*`, `spec_router.py`, seção `modularity:`), `modularity_sensor.py` (`Tree-sitter`, sem LiSA) e `rca_guidelines.md`. | Seleção de provedor/modelo LLM, endpoints, chaves, locks de concorrência e execução em `Cloud Runner`. |
| **Garantia Funcional e Drift** | Traceability (`@pytest.mark.spec`, `@pytest.mark.bug`), comparador `AST ↔ contracts`, `drift_sensor.py` (`CONTRACT_DRIFT`, `UNOWNED_CODE`) e `Fail-First Proof`. | Execução dos gates no CI e publicação de vereditos/comentários nos Pull Requests. |
| **Melhoria Contínua** | Taxonomia `escape_stage`, motor `learner.py` (`harness learn synthesize`), Hierarquia de Prevenção (Prioridades 1–4). | Workflow agendado `flywheel-learner.yml`, leitura do Elasticsearch e abertura de PRs auditáveis (GitHub App). |
| **Integrações Externas** | Protocolos abstratos (`StateStoreProtocol`, provider de logs, telemetria, prompts). | Endpoints concretos de Redis (`<REDIS_HOST>`), Elasticsearch (`<ES_INTERNAL_URL>` / `<ES_EXTERNAL_URL>`), Langfuse e WIF (`roles/logging.viewer`). |
| **Superfícies de Interação** | Control Plane único: `harness-mcp` (`harness mcp serve`) e CLI pública (`harness bug`, `harness change`, `harness cap`, `harness learn`). | Bots conversacionais e orquestração remota que consomem o binário/pacote `harness-state`. |

### 1.2. Princípios Inegociáveis do Ciclo de Bug

1. **Especificação Prévia via Prompt (Bug Intake):** nenhum bug vira Issue crua ou vaga; o intake elicita sintomas, comportamento observado vs. esperado, passos determinísticos, `capability` / `REQ-ID` afetados e especificação do teste TDD.
2. **Leitura Direta de Logs via WIF (`< 500ms`) com Menor Privilégio:** o servidor de planejamento (`Cloud Runner` ou estação local) autentica via Workload Identity Federation (`roles/logging.viewer`) e consulta diretamente a API de Cloud Logging sem acionar builds pesados.
3. **Loop Iterativo e Curadoria Estrita de Evidência:** o operador/agente varia janelas (`--since`, `--start`, `--end`) e filtros até isolar a anomalia; **apenas o trecho cirúrgico selecionado** é gravado no `BUG-XXX.md` / corpo da Issue.
4. **Configuração Declarativa no `spec-hub`:** Project ID, cluster, namespace, WIF e filtros vivem exclusivamente em `manifest.yaml` (`cloud_environments`) — zero hardcoding no `harness-state`.
5. **Ancoragem Obrigatória em Living Capability Spec (SSOT):** o campo `linked_spec` opcional é substituído por ancoragem obrigatória em `capability` + `affected_requirements` (`REQ-ID`), resolvidos deterministicamente via `code_owners`.
6. **Classificação Formal Tipo A vs. Tipo B:** todo bug declara explicitamente se o código violou a spec vigente (**Tipo A**) ou se a spec estava omissa/ambígua (**Tipo B**, exige Gate 2 Humano).
7. **Regra Anti-Drift durante o Fix:** se um bug Tipo A exigir alteração de assinatura/contrato público detectada pelo `drift_sensor.py`, o Control Plane **bloqueia o avanço** e exige promoção explícita para Tipo B com aprovação humana no Gate 2.
8. **Reprodução Obrigatória (Fail-First Proof):** é inegociável gerar e comprovar um teste automatizado `Red` marcado com `@pytest.mark.spec("REQ-...")`, `@pytest.mark.bug("ISSUE-...")` e docstring `Business Rule:` antes de editar `src/`.
9. **RCA Mandatória em Papel Isolado (Sem Mascaramento):** apenas o papel `RCA Investigator` carrega `rca_guidelines.md` (triagem de esporadicidade, Ishikawa nos 6 eixos, 5 Porquês e classificação `escape_stage`). É terminantemente proibido usar `except: pass`, `try...except` aninhados, `|| true` ou mocks evasivos.
10. **Fechamento Transacional e Aprendizado Contínuo:** a Issue só é encerrada após validação das 4 travas determinísticas, aprovação no Verifier, consolidação do cenário/delta na Living Capability Spec, arquivamento do `BUG-XXX.md`, emissão de `escape_stage` + prevenção para telemetria e promoção atômica de prompts (quando aplicável).

---

## 2. Mapeamento com a Arquitetura Central (`federated-sdd-platform.md`)

| Pilar da Plataforma | Subsistema Envolvido | Papel no Ciclo de Bugfix |
|---|---|---|
| **Capability-First & SSOT** | `<project>-spec-hub` (GitHub + Obsidian Vault) | Bugs nascem como `changes/active/BUG-XXX.md` e consolidam cenários/requisitos em `capabilities/<id>/REQ-*.md`. |
| **Desacoplamento Regras × Deploy** | `harness-state` vs. Flywheel | Regras, papéis, Language Packs, sensores e `learner.py` vivem no `harness-state`; runners, WIF, cron e CI vivem no flywheel. |
| **Control Plane Único** | `harness-mcp` + CLI `harness` | Mesmas validações e transições de gate no Chat/IDE, CLI local e `Cloud Runner`. |
| **Language Packs (4/3 Camadas)** | `catalog/languages/<lang>/` + `modularity_sensor.py` + `spec_router.py` | `Coder` carrega `core_rules` + prevenção modular + specs roteadas; sensores AST/modularidade bloqueiam erros mecânicos; `Modularity Reviewer` (educativo) roda antes do `Idiom Reviewer` (ambos condicionais). |
| **4 Travas de Bidirecionalidade** | Traceability, `AST ↔ contracts`, Fail-First, `drift_sensor.py` | Impedem correções sem teste vinculado, testes falsos (`False Green`) e drift silencioso Tipo A → B. |
| **State Tracker Central** | Barramento Redis (`<REDIS_HOST>:6379`) | Rastreia ondas topológicas, `bug:<id>` / `change:<id>`, `UPSTREAM_MERGED` e travas de concorrência. |
| **Gates Humanos** | Gate 0 (Intake), Gate 2 (Tipo B), Gate 3 (PR), Gate 5 (Fechamento) | Mantém supervisão humana obrigatória em mudanças de spec, merge em `main` e regras aprendidas. |
| **Melhoria Contínua & Prompts** | Elasticsearch (`harness-sensor-telemetry`) + `learner.py` + Langfuse SSOT | Telemetria de `escape_stage`/RCA retroalimenta sensores, Language Packs e evals; promoção atômica `draft → production`. |

---

## 3. Fluxo Canônico Unificado do Ciclo de Bugfix (Tipo A vs. Tipo B)

```mermaid
flowchart TD
    IN["Relato de Bug + Loop de Logs WIF (< 500ms)"] --> NAV["1. Navigator / Triage Agent\n(stack/log -> arquivo -> code_owners -> Capability + REQ-ID)"]
    NAV --> CLS{"2. Confronto com a\nLiving Capability Spec"}

    CLS -->|"Tipo A: Violacao de Spec\n(Spec correta, codigo divergiu)"| TA["Spec Architect: BUG-XXX.md\ndelta: ADD_REGRESSION_SCENARIO\n(dispensa Gate 2 de contrato)"]
    CLS -->|"Tipo B: Lacuna / Ambiguidade\n(Spec omissa ou contrato incompleto)"| TB["Spec Architect: BUG-XXX.md\ndelta: MODIFY_REQ / ADD_REQ\n(EXIGE Gate 2 Humano)"]

    TB --> G2["Gate 2: Aprovacao Humana da Spec"]
    G2 --> TDD["3. Test Engineer (tests/)\nGera teste Fail-First com\n@pytest.mark.spec('REQ-...') + @pytest.mark.bug('ISSUE-...')"]
    TA --> TDD

    TDD --> RED{"Orquestrador comprova Red?"}
    RED -- "Nao (False Green / Erro sintaxe)" --> STOP["Abortar / Corrigir especificacao do teste"]
    RED -- "Sim (Red comprovado)" --> RCA["4. RCA Investigator (read-only)\nIshikawa (6 eixos) + 5 Whys\n+ escape_stage (sem mascaramento)"]

    RCA --> CODER["5. Coder (src/)\nTeste Red + RCA + Language Pack\n(core_rules + SPEC-PY roteadas)"]
    CODER --> DRIFT{"AST Drift Sensor:\nAlterou contrato publico?"}
    DRIFT -- "Sim em Bug Tipo A" --> PROM["BLOQUEAR: exigir promocao\npara Tipo B + Gate 2 Humano"]
    PROM --> TB
    DRIFT -- "Nao (ou Tipo B aprovado)" --> SENS["Sensores Deterministicos\nruff, isort, pyright, ast_sensor, complexipy"]
    SENS -- "Falha" --> CODER
    SENS -- "Verde" --> MOD_GATE{"modularity_sensor\n(Tree-sitter + Git, 0 tok)"}
    MOD_GATE -- "REVIEW" --> MOD["6. Modularity Reviewer (read-only)\ncoaching + split_plan (max 1 volta)"]
    MOD -- "must" --> CODER
    MOD_GATE -- "SKIP" --> ROUTE{"spec_router.py no diff"}
    MOD -- "keep / sem must" --> ROUTE
    ROUTE -- "Grupos A..E ativados" --> IDIOM["7. Idiom Reviewer (read-only)\nfindings 'must' (max 2 voltas)"]
    IDIOM -- "must" --> CODER
    ROUTE -- "Sem sinais" --> VER["8. Functional & Drift Verifier\nTraceability + AST vs Spec + Judge no REQ-ID"]
    IDIOM -- "Aprovado" --> VER
    VER -- "Aprovado" --> G3["Gate 3: Review e Merge do PR"]
    G3 --> FIN["9. harness bug finish (Gate 5)\nConsolida cenario/REQ na Capability,\narquiva BUG-XXX.md, fecha Issue"]
    FIN --> LRN["10. Loop de Melhoria Continua\n(escape_stage -> Telemetria -> harness learn synthesize\n-> PRs em Sensores / Language Packs / Evals)"]
```

---

## 4. Orquestração Multi-Agente e Control Plane Simétrico (CLI ↔ `harness-mcp`)

Cada papel carrega **exclusivamente** o contexto necessário para sua responsabilidade, eliminando *instruction dilution* e garantindo que regras críticas (como RCA e Python Fluente) sejam respeitadas de ponta a ponta:

| Papel | Permissão | Contexto Carregado | Saída Obrigatória |
|---|---|---|---|
| **1. `Navigator / Triage Agent`** | `read-only` | `catalog.yaml` + relato + log curado + `code_owners` + `manifest.yaml` | `capability_id`, `REQ-ID`s impactados, onda topológica e sugestão `Tipo A` vs. `Tipo B`. |
| **2. `Spec Architect`** | Escrita em `spec-hub/changes/` | Capability alvo + `REQ-*.md` afetados + schema `BUG-XXX.md` (sem regras Python/Git) | `changes/active/BUG-XXX.md` válido e pronto para Gate 0 / Gate 2. |
| **3. `Test Engineer`** | Escrita apenas em `tests/` | Bloco BDD/TDD de `BUG-XXX.md` + contratos + `@pytest.mark.spec` / `@pytest.mark.bug` | Teste hermético com docstring `Business Rule:` pronto para prova `Red` imparcial. |
| **4. `RCA Investigator`** | `read-only` | Teste `Red` + log curado + código afetado + **`rca_guidelines.md`** *(único papel que carrega RCA)* | Relatório estruturado: esporadicidade, Ishikawa (6 eixos), 5 Porquês, **`escape_stage`**, `ishikawa_axis`, `root_cause_category` e `proposed_prevention`. Proibido mascarar erros. |
| **5. `Coder`** | Escrita apenas em `src/` | Teste `Red` + relatório RCA + contratos + `core_rules` (`fluent-python/SKILL.md` + `python-style/SKILL.md`) + `SPEC-PY-*` roteadas por `spec_router.py` | Patch mínimo até `Green` com sensores determinísticos 100% verdes (`ruff`, `isort`, `pyright`, `ast_sensor`, `complexipy`). |
| **6. `Modularity Reviewer`** *(condicional, educativo — `CHG-012`)* | `read-only` | `ModularitySensorReport` (Camadas 2+3: `LCOM4`, Leiden `ΔQ`, `C_a/C_e/I`, Tarjan SCC, *Divergent Change*, `anti_split_pair`) + assinaturas dos clusters + `LanguagePack.modularity` | `ModularityReviewVerdict` (`keep \| split \| extract_boundary`, `why_split`, `why_keep_together`, `split_plan` preservando contratos e `behavioral_guidance` educativo). Máx. 1 volta com o `Coder` (executa **antes** do `Idiom Reviewer`; 0 tokens se `SKIP`). |
| **7. `Idiom Reviewer`** *(condicional)* | `read-only` | Apenas `git diff` + `SPEC-PY-*` dos grupos `A`–`E` ativados pelo `spec_router.py` | JSON estruturado (`file`, `line`, `rule_id`, `severity: must \| nit`, `idiomatic_fix`). Máx. 2 voltas com o `Coder`. |
| **8. `Functional & Drift Verifier`** | `read-only` | Relatórios determinísticos (Traceability + `AST ↔ Spec` + `pytest`) + `REQ-ID` afetado | Veredito focado via **`PydanticValidatorRunner`** (`AgentRole.VERIFIER`, Pydantic AI — zero DeepEval) e `run_sensors` / `validate_diff`. |

**Paridade CLI ↔ Interface Conversacional (`harness-mcp` — 11 Tools):**

Configuração local via `harness mcp config --format opencode|mcp-json` (protegida automaticamente em `.git/info/exclude`).

| Tool MCP (`harness-mcp`) | Comando CLI Equivalente | Ação |
|---|---|---|
| `cap_tree()` | `harness cap tree` | Lista árvore de capabilities, dependências e DAGs do `spec-hub`. |
| `cap_get(capability_id)` | `harness cap show <id>` | Resolve `capability`, `code_owners`, contratos e `REQ-ID`s. |
| `propose_change(capability_id, intent, change_type?)` | `harness cap change <id> "<intent>" --change-type bug` | Cria `changes/active/BUG-XXX.md` em branch dedicada e espelha na Issue. |
| `get_role_brief(role, change_path, ...)` | *(interno ao runner CLI)* | Retorna o prompt enxuto do papel ativo (`RCA Investigator` isolado). |
| `get_language_rules(language?, diff?)` | *(interno / debug)* | Retorna `core_rules` e `deep_specs` roteadas pelo `spec_router`. |
| `verify_code(repo_dir, req_ids?)` | `harness cap check-traceability` / `verify-contracts` | Roda Traceability Gate e Contract-to-AST Gate. |
| `check_drift(repo_dir, change_path?)` | `harness cap check-drift` | Detecta `CONTRACT_DRIFT` e bloqueia promoção silenciosa Tipo A → B. |
| `propose_spec_amendment(capability_id, summary, req_ids?)` | `harness cap change` | Propõe emenda governada de spec (promoção Tipo B). |
| `advance_gate(change_path, wave_number)` | `record_wave_completion()` | Registra `WAVE_MERGED` → `FROZEN` na onda intermediária e consolida na última onda. |
| `run_sensors(repo_dir, files?)` | `harness verify` | Executa sensores determinísticos AST e CI/CD com feedback estruturado. |
| `validate_diff(repo_dir, req_ids?, diff?)` | `harness judge` | Avalia diff contra requisitos via `PydanticValidatorRunner` (`AgentRole.VERIFIER`). |
| *(executado por cron/CLI)* | `harness learn synthesize --days 7` | Agrega bugs arquivados + sensores e gera propostas pela Hierarquia de Prevenção. |

---

## 5. Bug Intake, Logs via WIF, Schema `BUG-XXX.md` e Máquina de Estados

### 5.1. Loop Iterativo de Consulta Direta de Logs via WIF

Na fase de planejamento (`Bug Intake`), o operador ou agente consulta os logs em tempo real (`< 500ms`) usando token OIDC efêmero restrito a `roles/logging.viewer`:

```bash
# Investigação preliminar nas últimas 2 horas
harness bug logs --container app-crm --since 2h --severity ERROR

# Refinamento cirúrgico de intervalo específico (start/end)
harness bug logs --container app-crm --start "2026-10-24T08:10:00Z" --end "2026-10-24T08:25:00Z"

# Investigação transversal por trace_id
harness bug logs --filter "jsonPayload.trace_id=4bf92f3577b34da6a3ce929d0e0e4736"
```

Somente o trecho conclusivo selecionado (`--cloud-log`) entra em `changes/active/BUG-XXX.md` e no corpo da Issue. Consultas exploratórias intermediárias são descartadas.

### 5.2. Schema Canônico de `changes/active/BUG-XXX.md`

O arquivo unifica **YAML frontmatter estruturado** (parseado deterministicamente pelo `harness-state` e exibido como *Properties* no Obsidian) com Markdown navegável por `[[wikilinks]]`. O conteúdo sanitizado é espelhado na Issue GitHub associada:

```markdown
---
change_id: BUG-105
change_type: bug
bug_classification: type_a_violation   # type_a_violation | type_b_spec_gap
issue_ref: "app-crm#105"
origin_spoke: app-crm
primary_capability: scheduling
affected_capabilities:
  - capability: "[[scheduling]]"
    role: upstream-contract
    requirements: ["[[REQ-SCHED-03]]"]
execution_waves:
  - wave: 1
    capability: scheduling
    repo: app-crm
    depends_on: []
    release_gate: false
    required_release: null
    status: PLANNED
status: PLANNED                        # PLANNED | TRIAGE | READY_FOR_REPRO | REPRODUCING | REPRODUCED | REPRO_FAILED | PENDING_GATE2 | FIXING | WAVE_MERGED | FROZEN | RESOLVED | ARCHIVED
prompts: []
escape_stage: test_gap                 # spec_gap | test_gap | sensor_gap | language_pack_gap | role_prompt_gap | infra_env_gap
ishikawa_axis: "Método"                # Método | Máquina/Ambiente | Mão de Obra/Agente | Material/Dependências | Medição/Testes | Meio Ambiente
root_cause_category: "null_reference"
proposed_prevention: "Adicionar teste de borda para referência nula em webhook e avaliar regra AST de checagem defensiva."
delta:
  operation: ADD_REGRESSION_SCENARIO   # ADD_REGRESSION_SCENARIO | MODIFY_REQ | ADD_REQ
  target_req: REQ-SCHED-03
  contract_changes: []
test_refs:
  - "app-crm:tests/unit/test_issue_105_calendar_cancellation_sync.py::test_cancellation_webhook_updates_crm_status_to_cancelled"
---

# BUG-105: Cancelamento no Calendar não propaga status CANCELLED para o CRM

## 1. Sintoma Observado vs. Esperado
- **Observado:** Ao receber `event_deleted`, o agendamento permanece `CONFIRMED`.
- **Esperado:** O agendamento deve transitar para `CANCELLED` e liberar o horário (conforme [[REQ-SCHED-03]]).

## 2. Evidência Curada (Logs)
> Apenas o trecho selecionado via `harness bug logs` (sem ruído exploratório).

```json
{
  "timestamp": "2026-10-24T08:22:14Z",
  "resource": {
    "type": "k8s_container",
    "labels": {
      "cluster_name": "prod-cluster",
      "namespace_name": "prod",
      "container_name": "app-crm"
    }
  },
  "severity": "ERROR",
  "jsonPayload": {
    "event": "booking_cancellation_failed",
    "booking_id": "b_99482",
    "exception": "NoMethodError: undefined method 'cancel!' for nil:NilClass",
    "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"
  }
}
```

## 3. Cenário de Regressão (Gherkin / TDD Fail-First)
- **Cenário: Cancelamento via webhook quando booking existe com referência nula**
  - **Dado** um agendamento `CONFIRMED` vinculado ao evento `evt_123`
  - **Quando** o webhook `event_deleted` é processado
  - **Então** o status no CRM deve transitar para `CANCELLED` sem lançar exceção não tratada.

- **Marcadores obrigatórios no teste:** `@pytest.mark.spec("REQ-SCHED-03")` e `@pytest.mark.bug("ISSUE-105")`
- **Docstring obrigatória:** `"""Business Rule: ..."""`

## 4. Análise de Causa Raiz (RCA)
- **Esporadicidade:** Estrutural / Repetível
- **Ishikawa (6 eixos):** Método | Máquina/Ambiente | Mão de Obra/Agente | Material/Dependências | Medição/Testes | Meio Ambiente
- **5 Porquês:**
  1. ...
  2. ...
  3. ...
  4. ...
  5. Causa raiz estrutural: ...

## 5. Ação de Melhoria Contínua (Prevenção Estrutural)
- **`escape_stage`:** `test_gap`
- **Barreira recomendada:** Adicionar cenário de borda no `REQ-SCHED-03` e monitorar recorrência via `harness learn synthesize`.
- **Destino esperado:** `harness-state` (sensor/Language Pack/eval), `<project>-spec-hub` (hotspot/invariante) ou flywheel (infra).
```

### 5.3. Máquina de Estados da Issue e Gatilho Canônico de Disparo

| Estado | Label GitHub | Significado e Próxima Ação |
|---|---|---|
| `PLANNED` | `bug:planned` | `BUG-XXX.md` e Issue criados após Intake; aguardando gatilho de disparo. |
| `TRIAGE` | `bug:triage-needed` | Issue de triagem aberta no `<project>-spec-hub` (spoke de origem incerto). |
| `READY_FOR_REPRO` | `bug:ready` | **Gatilho canônico:** dispara geração do teste pelo `Test Engineer` e execução `Red`. |
| `REPRODUCING` | `bug:reproducing` | Teste gerado e sendo executado pelo pipeline hermético. |
| `REPRODUCED` | `bug:reproduced` | Falha `Red` comprovada por violação de negócio; avança para `RCA Investigator`. |
| `REPRO_FAILED` | `bug:repro-failed` | `False Green` ou erro de sintaxe no teste; pipeline pausa para correção. |
| `PENDING_GATE2` | `bug:spec-approval-needed` | Bug **Tipo B** (ou Tipo A promovido por alteração de contrato); aguarda Gate 2 Humano. |
| `FIXING` | `bug:fixing` | `Coder` implementando patch mínimo até `Green` + sensores + `Modularity Reviewer` (condicional, educativo) + `Idiom Reviewer` (condicional). |
| `RESOLVED` | `bug:resolved` | PR aberto e aprovado no Verifier (`Traceability` + `AST ↔ Spec` + Judge por `REQ-ID`). |
| `ARCHIVED` / `CLOSED` | *(Fechada)* | PR mergeado, delta consolidado na Living Capability Spec, `BUG-XXX.md` arquivado, telemetria de aprendizado emitida e Issue encerrada. |

---

## 6. Triagem Cross-Repo e Ondas Topológicas Multi-Repositório

### 6.1. Protocolo de Incerteza do Repositório de Origem

Quando o defeito é relatado como sintoma de jornada transversal e o spoke responsável não é conhecido:
1. **Issue Âncora no `<project>-spec-hub`:** aberta com `bug:triage-needed`.
2. **Configuração Declarativa:** o harness lê `cloud_environments` em `manifest.yaml`.
3. **Investigação via WIF + `code_owners`:** consulta direta de logs (`< 500ms`) cruzada com `code_owners` das capabilities em `capabilities/`.
4. **Roteamento:**
   - **Causa isolada em um spoke:** transfere a Issue (`gh issue transfer`) com o log curado e `REQ-ID` identificado, aplicando `bug:ready`.
   - **Quebra de contrato transversal:** mantém o `BUG-XXX.md` mestre no hub e dispara fan-out multi-onda nos spokes afetados (`.harness/spec-lock.json` read-only por spoke).

### 6.2. Ondas Topológicas Compostas (Multi-Repositório e Multi-Capability)

Bugs também obedecem ao **DAG composto `(capability, repo)`** calculado por `calculate_composite_waves()` (combinando `manifest.yaml::depends_on` e `depends_on_capabilities` das Living Capability Specs):

1. **Cenário 1 — 1 Capability, N Repositórios (lib upstream + consumidor):** borda vinda de `manifest.yaml`; **`release_gate: true`** obrigatório (exige merge + tag SemVer + `uv lock --upgrade-package` antes da Onda 2).
2. **Cenário 2 — 2+ Capabilities dependentes no MESMO Repositório:** borda vinda de `depends_on_capabilities`; **`release_gate: false`** (basta a Onda 1 passar nos testes/AST antes da Onda 2 iniciar, sem tag intermediária).
3. **Cenário 3 — 2+ Capabilities dependentes em Repositórios DIFERENTES:** combina as duas ordenações no DAG composto, aplicando `release_gate: true` apenas nas fronteiras entre repositórios.

```mermaid
flowchart TD
    A["Issue no Consumidor (Wave 2)\nex: app-crm#55"] --> B["Navigator / Triage\n(code_owners + logs WIF)"]
    B --> C{"calculate_composite_waves()\n(manifest.yaml + depends_on_capabilities)"}

    C -- "Ciclo detectado" --> CYC["FAIL-FAST (Gate 0 / Gate 2)\nBloquear ate quebrar ciclo"]
    C -- "Spoke e Cap unicos" --> D["Branch agent/bug-issue-55-slug\nFix -> PR -> Merge -> harness bug finish"]
    C -- "Multi-Onda (Cap/Repo)" --> E["DAG Composto\nWave 1: (cap_upstream, repo-sdk)\nWave 2: (cap_downstream, app-crm)"]

    subgraph Wave1["Onda 1: Upstream (Lib / Cap Base)"]
        E --> F["harness bug run (Wave 1)\nBranch: agent/bug-issue-55-w1-sdk"]
        F --> G["PR -> Merge"]
        G --> H["release_gate: true (se cross-repo)\nTag SemVer & Publicacao"]
        G --> HF["harness bug finish (onda intermediaria)\nGrava WAVE_MERGED -> FROZEN;\nNAO fecha Issue nem arquiva BUG-XXX.md"]
    end

    subgraph Wave2["Onda 2: Downstream (Consumidor / Cap Dependente)"]
        H --> J["Gate de Release Satisfeito"]
        HF --> J
        J --> K["sync_consumer_dependency\nuv lock --upgrade-package & uv sync"]
        K --> L["harness bug run (Wave 2)\nBranch: agent/bug-issue-55-w2-app"]
        L --> M["PR com Fixes #55 -> Merge"]
        M --> O["harness bug finish (ultima onda)\nConsolida TODAS as affected_capabilities,\narquiva BUG, emite escape_stage, fecha Issue #55"]
    end
```

**Regras mandatórias de ondas compostas:**
1. **Detecção de ciclos (Fail-Fast):** ciclos em `capability_dag`, `repo_dag` ou no DAG composto bloqueiam o planejamento antes de criar branches ou PRs.
2. **Grafo somente-leitura:** dependências de pacote derivadas de `manifest.yaml` e dependências de domínio derivadas de `depends_on_capabilities` no `catalog.yaml`.
3. **Nomenclatura canônica de branch:** `agent/bug-issue-{N}-w{W}-{slug}`.
4. **Congelamento intermediário (`WAVE_MERGED` → `FROZEN`):** merges intermediários preservam a onda entregue como `FROZEN` (se a Onda 2 falhar no Gate 4, a Onda 1 não é reexecutada) e **não** fecham a Issue originária nem arquivam `BUG-XXX.md`.
5. **Consolidação atômica e promoção de prompts:** ocorrem apenas no fechamento da última onda, atualizando todas as `affected_capabilities` de uma só vez.

---

## 7. Playbooks Operacionais e Fechamento Transacional

### 7.1. Fluxo Local-First (CLI) e Interativo (Chat/IDE via `harness-mcp`)

```bash
# 1. Investigação e curadoria de logs (WIF < 500ms)
harness bug logs --container app-crm --severity ERROR --since 1h --out /tmp/curated_log.json

# 2. Bug Intake (gera changes/active/BUG-XXX.md ancorado em capability + REQ-ID)
harness bug plan "erro ao cancelar agendamento no CRM" --cloud-log /tmp/curated_log.json

# 3. Execução multi-agente (Test Engineer Red -> RCA -> Coder Green -> Modularity Reviewer -> Idiom Reviewer -> Verifier)
harness bug run 105

# 4. Push e abertura de Pull Request (proibido commit direto na main)
git push -u origin agent/bug-issue-105-fix
gh pr create --title "fix(crm): propagar cancelamento (fixes #105)" --body "Ref: BUG-105 / REQ-SCHED-03"

# 5. Fechamento transacional (consolida capability + emite escape_stage)
harness bug finish 105 --pr 42
```

No **Chat/IDE**, o coordenador executa exatamente a mesma sequência via `harness-mcp` (`cap_get` → `propose_change(change_type="bug")` → subagentes com `get_role_brief` → `verify_code` → `check_drift` → `advance_gate`).

### 7.2. Fluxo Cloud (Runner Remoto & CI/CD)

1. Issue marcada com `bug:ready` (ou merge de `changes/active/BUG-XXX.md` em bugs Tipo B).
2. `Cloud Runner` autentica via WIF (`roles/logging.viewer`) quando necessário e adquire lock de concorrência.
3. `reusable-agentic-harness.yml` provisiona `harness mcp config --format opencode` efêmero sobre checkout read-only do `spec_hub_repo` e conduz a cadeia `opencode (MCP) → pydantic-coder (attach_mcp_server) → aider` cobrindo todos os papéis (`Test Engineer` → `RCA Investigator` → `Coder` → `AST Drift Sensor` → `Modularity Reviewer` condicional/educativo → `Idiom Reviewer` condicional → `PydanticValidatorRunner`).
4. Abre PR e aguarda Gate 3 humano; após merge, `reusable-bug-post-merge.yml` recebe os inputs opcionais `bug_change_path` e `wave_number` e executa `record_wave_completion()` (mesma lógica do `advance_gate`) no checkout do `spec-hub`, preservando `WAVE_MERGED → FROZEN` em ondas intermediárias e consolidando apenas na última onda.

### 7.3. Sequência Atômica de Fechamento (`BUG → Living Capability Spec → Telemetria`)

1. **Validação pré-fechamento:** teste `@pytest.mark.spec` + `@pytest.mark.bug` está `Green`, `drift_sensor.py` sem `CONTRACT_DRIFT` nem `UNOWNED_CODE`, e Verifier aprovou o `REQ-ID`.
2. **Consolidação atômica nas Living Capability Specs** *(somente na última onda; ondas intermediárias gravam `WAVE_MERGED` → `FROZEN`)*:
   - **Tipo A:** anexa o cenário de regressão e o `test_ref` em cada `REQ-*.md` de `affected_capabilities`.
   - **Tipo B:** aplica o delta aprovado (`MODIFY_REQ` / `ADD_REQ` e eventuais `contracts`) em todas as capabilities listadas em `affected_capabilities`.
3. **Arquivamento:** move `changes/active/BUG-XXX.md` para `changes/archive/BUG-XXX.md` (`status: ARCHIVED`) preservando `escape_stage`, `ishikawa_axis`, `root_cause_category` e `proposed_prevention`.
4. **Rebuild determinístico:** regenera `catalog.yaml` e `Dashboard.base` (visão tabular para o Obsidian).
5. **Promoção atômica de prompts:** se `prompts` não estiver vazio, promove todas as versões `draft` para `production` antes de encerrar a Issue.
6. **Telemetria de aprendizado e encerramento:** emite evento estruturado (`stage: CLOSED`, `capability`, `escape_stage`, `ishikawa_axis`, `root_cause_category`, `proposed_prevention`) para o backend analítico (`<ES_INTERNAL_URL>` / `<ES_EXTERNAL_URL>`) e fecha a Issue originária (respeitando proteção multi-onda).

---

## 8. Melhoria Contínua Através dos Bugs Identificados (Flywheel Learning Loop)

Cada bug corrigido não resolve apenas um incidente isolado: ele **ensina o sistema a impedir toda uma classe de bugs semelhantes**, sem inflar os prompts dos agentes.

```mermaid
flowchart LR
    BUG["Bug Arquivado\n(changes/archive/BUG-XXX.md)"] --> ESC["Cadência 1: harness bug finish\n(escape_stage + ishikawa_axis +\nroot_cause_category + proposed_prevention)"]
    SENS["Violações de Sensores\n(PYF*, complexipy, CONTRACT_DRIFT,\nModularity/Idiom Reviewer)"] --> ES["Backend de Telemetria\n(harness-sensor-telemetry)"]
    ESC --> ES
    ES --> LRN["Cadência 2: harness_state.learner\n(harness learn synthesize --days 7)\nPrioridades 1 -> 4"]
    LRN --> WF["Workflow Agendado no Flywheel\n(flywheel-learner.yml — HITL)"]
    WF --> PR1["PR -> harness-state\n(Sensores AST / Language Packs / Evals)"]
    WF --> PR2["PR -> <project>-spec-hub\n(capability_hotspot / invariantes)"]
    WF --> PR3["PR -> Flywheel de Deploy\n(Infra / Runner / CI em infra_env_gap)"]
    PR1 -.->|"Menos bugs recorrentes"| BUG
    PR2 -.->|"Capabilities blindadas"| BUG
    PR3 -.->|"Ambiente estável"| BUG
```

### 8.1. Taxonomia Obrigatória `escape_stage`

| `escape_stage` | Barreira que Falhou | Evolução Estrutural Alvo |
|---|---|---|
| `spec_gap` | Living Capability Spec omissa ou ambígua | Refinamento de `REQ-*.md` (Tipo B) + novo cenário Gherkin. |
| `test_gap` | Cobertura ausente de borda ou contrato | Teste de regressão `@pytest.mark.spec` + `@pytest.mark.bug`. |
| `sensor_gap` | Anti-padrão detectável estaticamente não foi pego | Nova regra determinística em `ast_sensor.py` / `drift_sensor.py` / linter. |
| `language_pack_gap` | Erro idiomático recorrente de linguagem/framework | Novo par *Anti-padrão → Forma idiomática* em `SPEC-PY-*` + sinal em `spec_router.py`. |
| `role_prompt_gap` | Desvio de comportamento de um papel multi-agente | Ajuste cirúrgico em `runtimes/roles.py` (sem ultrapassar teto de tokens). |
| `infra_env_gap` | Falha de ambiente, runner, dependência ou CI | Ajuste de deploy/IaC no flywheel (nunca mascarado em `src/`). |

### 8.2. As Duas Cadências e a Hierarquia de Prevenção

- **Cadência 1 — Imediata no fechamento de cada bug (`harness bug finish`):** registra `escape_stage`, `ishikawa_axis`, `root_cause_category` e `proposed_prevention` em `changes/archive/BUG-XXX.md` e envia ao backend de telemetria.
- **Cadência 2 — Síntese periódica (`harness learn synthesize --days 7`):** o motor `harness_state.learner` agrega dois sinais combinados — **violações recorrentes de sensores** + **padrões recorrentes de RCAs/bugs** — e gera propostas de evolução seguindo estritamente a **Hierarquia de Prevenção** (*Cybernetic Regulation*):
  1. **Prioridade 1 — Novo Sensor Determinístico** (`ast_sensor.py` / `drift_sensor.py` / linter): **0 tokens** extras no prompt; bloqueio automático em AST/CI.
  2. **Prioridade 2 — Evolução de `Language Pack`** (`deep_specs/` + `spec_router.py`): conhecimento injetado apenas sob demanda, mantendo `AGENTS.md` enxuto.
  3. **Prioridade 3 — Sinalização de `capability_hotspot` & Evals:** marca capabilities com reincidência no `Dashboard.base` e adiciona casos em `tests/evals/`.
  4. **Prioridade 4 — Ajuste Cirúrgico de *Role Brief*** (`runtimes/roles.py`): último recurso, respeitando orçamento de tokens (≤ 1.5k–3.5k) e podando instruções obsoletas.
- **Fronteira Regras × Deploy e HITL:** o `harness-state` contém toda a lógica de agregação e síntese (`learner.py`); o flywheel de deploy apenas propaga o *thin caller* do `reusable-flywheel-learner.yml` (que invoca diretamente **`harness learn synthesize`** sobre o `spec-hub`, 100% agnóstico de `flywheel.learner`) e **sempre abre Pull Requests auditáveis** (nunca mergeia regras automaticamente).

---

## 9. Plano de Implementação Técnica no `harness-state`

| Módulo em `src/harness_state/` | Entregável | Critério de Verificação (Testes em `tests/`) |
|---|---|---|
| `models.py` | `CapabilityNode` (`depends_on_capabilities`), `RequirementSpec`, `AffectedCapability`, `ExecutionWave`, `ChangeProposal`, `BugClassification` (`type_a_violation` \| `type_b_spec_gap`), `EscapeStage`, `DriftReport`, `TraceabilityReport`. | Validação Pydantic estrita, retrocompatibilidade com `SpecRun` e serialização JSON. |
| `capabilities.py` | Corrigir `audit_capability` (chaves reais de `context_map`) e `update_spec_status` (`spec_id` vs. `id`); suportar `.md` com frontmatter + `depends_on_capabilities` + `code_owners` + `capability_hotspot`; resolver `file_path/symbol → (capability_id, REQ-ID)`; gerar `catalog.yaml` (com `capability_dag` e `repo_dag`) e `Dashboard.base`. | Testes cobrindo resolução de dono, `capability_dag`, atualização de status, hotspot e extração real de AST. |
| `orchestrator.py` / `spec/waves.py` | Implementar `calculate_composite_waves()` sobre nós `(capability, repo)`, detecção de ciclos (Fail-Fast), flag `release_gate` automática em fronteiras entre repositórios e transições `WAVE_MERGED` → `FROZEN`. | Testes cobrindo os 3 cenários (1 cap/N repos, 2+ caps/1 repo, 2+ caps/N repos), detecção de ciclos e preservação `FROZEN`. |
| `contracts.py` & `sensors/drift_sensor.py` | Comparar AST real dos módulos em `code_owners` contra `contracts`; detectar `CONTRACT_DRIFT` e `UNOWNED_CODE`; validar `@pytest.mark.spec("REQ-...")` via coleta do pytest. | Testes cobrindo assinatura alterada, parâmetro removido, símbolo órfão, refatoração interna livre e requisito sem teste. |
| `bug.py` | Unificar `BugPlan` com `ChangeProposal` (`BUG-XXX.md`); remover dependência frouxa de `linked_spec`; implementar roteamento Tipo A / Tipo B, bloqueio de promoção silenciosa Tipo A → B, persistência de `escape_stage` e consolidação em `harness bug finish`. | Testes cobrindo Tipo A (sem Gate 2, exige cenário), Tipo B (exige Gate 2), bloqueio por alteração de contrato em Tipo A, emissão de `escape_stage` e proteção multi-onda. |
| `learner.py` | Motor `harness learn synthesize`: agregar violações de sensores + padrões de bugs (`escape_stage`, `ishikawa_axis`, `capability`), detectar `capability_hotspot` e priorizar propostas pela Hierarquia de Prevenção (1 → 4). | Testes cobrindo classificação de prioridade, detecção de hotspot e geração determinística de propostas sem inflar *Role Briefs*. |
| `runtimes/roles.py` & `runtimes/pydantic_coder.py` | `RoleBriefBuilder` com orçamento enxuto de tokens e isolamento de `rca_guidelines.md` + taxonomia `escape_stage` no `RCA Investigator`; `Language Packs` plugáveis (`spec_router.py` no `Coder` e `Idiom Reviewer` condicional); execução real no `PydanticCoderRunner`. | Testes garantindo que `Coder` não carrega `rca_guidelines.md`, `RCA Investigator` é read-only e `Idiom Reviewer` só dispara com sinais `A`–`E`. |
| `mcp_server.py` & `cli.py` | Expor Control Plane único via `harness mcp serve` / `harness mcp config` (**11 tools**: `cap_tree`, `cap_get`, `propose_change`, `get_role_brief`, `get_language_rules`, `verify_code`, `check_drift`, `propose_spec_amendment`, `advance_gate`, `run_sensors`, `validate_diff`) espelhado nos comandos `harness cap`, `harness bug`, `harness mcp`, `harness judge` e `harness learn`. | Testes de contrato garantindo paridade entre chamada CLI e tool MCP. |

**Requisito transversal de qualidade:** todo teste novo deve residir em `tests/`, iniciar sua docstring com `Business Rule:`, declarar `@pytest.mark.spec("REQ-...")` (e `@pytest.mark.bug("ISSUE-...")` quando aplicável) e manter zero valores reais de infraestrutura em arquivos versionados (`tests/unit/test_doc_sanitization.py`).
