# Referência de Comandos da CLI `harness`

> Plataforma de Harness SDD Federada (`eduardosan/harness-state`).
> A CLI é unificada no binário **`harness`** — os antigos aliases `flywheel` e
> `harness-state` foram removidos. Todos os comandos abaixo refletem a arquitetura
> alvo v2 (**`CHG-001` Capability-First + `CHG-002` Pydantic AI Judge + `CHG-003`
> `harness-mcp` e Multi-Flywheel SSOT `SPEC-015`/`SPEC-016`**).

---

## 1. Mapa Geral de Comandos

| Grupo / Comando | Papel no Fluxo v2 |
|---|---|
| `harness cap` | Navegação, criação de `Change Proposals`, catálogo e travas `Spec ↔ Code` (`tree`, `show`, `change`, `build-catalog`, `check-traceability`, `verify-contracts`, `check-drift`) |
| `harness mcp` | Servidor local JSON-RPC 2.0 `harness-mcp` (11 tools) e gerador de configuração de cliente (`serve`, `list-tools`, `config`) |
| `harness learn` | Loop de melhoria contínua orientado por sensores e RCAs de bugs (`synthesize`) |
| `harness flywheel` | Lifecycle de Flywheel Execution Engines (`init`, `update`, `status`, `update-all`) — *thin callers* `SPEC-016` |
| `harness hub` | Lifecycle de Spec Hubs federados (`init`, `update`) — *thin callers* e sensores `SPEC-015` |
| `harness judge` | Execução do LLM-as-a-Judge canônico (**Pydantic AI**) ou auto-avaliação local (`--local`, `--fast`) |
| `harness spec` | Ciclo de vida de especificações e ondas no State Tracker (Redis) |
| `harness bug` | Ciclo de vida de bugs (Spec-Driven Bugfix) — Gate 0 a fechamento |
| `harness audit` | Auditoria de dados sensíveis (`--mask-sensitive-data`) e conformidade |
| `harness install` | Instala templates de harness, skills de hub/spoke e Superpowers |
| `harness verify` | Verificação estática local (`ast_sensor`, `complexity_sensor`, `type_baseline`, `cicd_sensor`, `config_sensor`) |
| `harness release` | Calcula ou emite a próxima release semântica |
| `harness map-all` | Mapeia e sincroniza o grafo de produtos, capabilities e contratos |
| `harness init` / `plan` / `status` / `update` / `resume` / `get-spec` | Primitivas de rastreamento de estado (Redis) usadas pela esteira e compatibilidade de ondas |

---

## 2. Como Executar o Novo Fluxo (Passo a Passo)

### Passo 1 — Setup Local (Obsidian Git-Backed Vault + `harness-mcp`)
1. Clone `<project>-spec-hub` e os spokes como diretórios irmãos no workspace.
2. Abra `<project>-spec-hub` como **Vault dedicado do Obsidian** usando plugin de Git Sync (nunca use iCloud/Obsidian Sync sobre `.git/`).
3. Gere a configuração local do `harness-mcp` (adicionada automaticamente em `.git/info/exclude`):
   ```bash
   # OpenCode:
   harness mcp config --format opencode --target-dir . --spec-hub-dir ../<project>-spec-hub
   # Clientes .mcp.json (IDE / agentes compatíveis):
   harness mcp config --format mcp-json --target-dir . --spec-hub-dir ../<project>-spec-hub
   # Conferir as 11 ferramentas registradas:
   harness mcp list-tools --spec-hub-dir ../<project>-spec-hub
   ```

### Passo 2 — Feature em Ondas Topológicas (`CHG-XXX`)
1. Navegue pela árvore de capabilities e inspecione contratos/donos:
   ```bash
   harness cap tree --spec-hub-dir ../<project>-spec-hub
   harness cap show <capability-id> --spec-hub-dir ../<project>-spec-hub
   ```
2. Crie o Change Proposal (`changes/active/CHG-XXX.md`) com as `execution_waves` topológicas:
   ```bash
   harness cap change <capability-id> "Descrição da mudança" \
     --change-type feature --spec-hub-dir ../<project>-spec-hub
   ```
3. Aprove o PR do `CHG-XXX.md` (Gate 2) e execute cada onda via agente conectado ao `harness-mcp` (`get_role_brief` → `Test Engineer` Red → `Coder` Green → `Idiom Reviewer` condicional → `VERIFIER`).
4. Valide localmente as travas determinísticas antes do PR:
   ```bash
   harness cap check-traceability --req REQ-XX-01 --repo-dir .
   harness cap verify-contracts --repo-dir . --spec-hub-dir ../<project>-spec-hub
   harness cap check-drift --repo-dir . --spec-hub-dir ../<project>-spec-hub \
     --change ../<project>-spec-hub/changes/active/CHG-XXX.md
   harness verify
   ```
5. Abra PR HITL no spoke (nunca mergeie em `main` direto). Ao final da última onda (**Gate 5**), consolide `changes/active/` em `capabilities/`, mova para `changes/archive/` e regenere o catálogo/dashboard:
   ```bash
   harness cap build-catalog --spec-hub-dir ../<project>-spec-hub --with-dashboard
   ```

### Passo 3 — Bug Unificado (`BUG-XXX` — Tipo A ou Tipo B)
```bash
# 1. Criar proposta ancorada na capability (ou usar harness bug plan)
harness cap change <capability-id> "Sintoma observado" \
  --change-type bug --spec-hub-dir ../<project>-spec-hub

# 2. Investigar logs (opcional) e rodar ciclo TDD Fail-First
harness bug logs --container <app> --severity ERROR --since 1h
harness bug plan "Sintoma" --repo <org>/<spoke>
harness bug run <issue-id>

# 3. No pós-merge de ondas intermediárias/final, o reusable-bug-post-merge.yml
#    recebe bug_change_path e wave_number e chama record_wave_completion()
harness bug finish <issue-id> --pr <num>

# 4. Síntese periódica de aprendizado contínuo (Prioridades 1 -> 4)
harness learn synthesize --days 7 --spec-hub-dir ../<project>-spec-hub
```

### Passo 4 — Propagação Multi-Flywheel e Multi-Hub (`SPEC-015` / `SPEC-016`)
Nunca copie ou edite workflows reutilizáveis manualmente nos repositórios consumidores — regenere os *thin callers* a partir do catálogo canônico do `harness-state`:
```bash
# Em um Flywheel Execution Engine:
harness flywheel update . --harness-ref main --no-sync
# (ou com --sync para rodar `uv sync` após regenerar workflows)

# Em um Spec Hub federado:
harness hub update . --harness-ref main --no-superpowers
```

### Passo 5 — Override HITL Auditável do Judge em Release
Se o `PydanticValidatorRunner` (`AgentRole.VERIFIER`) bloquear um corte de release por falso positivo comprovado, **não desative gates no código**. Dispare `release.yml` manualmente via **`workflow_dispatch`** preenchendo `judge_override_reason` com a justificativa auditável (o parâmetro é ignorado em pushes automáticos e gravado integralmente nos logs e metadados da release).

---

## 3. Grupo `cap` — Living Capability Specs & Travas `Spec ↔ Code`

| Subcomando | Descrição |
|---|---|
| `cap tree [--spec-hub-dir PATH]` | Exibe a árvore de capabilities, dependências (`capability_dag`) e `REQ-ID`s. |
| `cap show CAPABILITY_ID [--spec-hub-dir PATH]` | Exibe detalhes da capability (`code_owners`, contratos e `REQ-ID`s). |
| `cap change CAPABILITY_ID INTENT [--change-type feature\|bug] [--spec-hub-dir PATH]` | Descobre requisitos existentes e cria um Change Proposal em `changes/active/`. |
| `cap build-catalog [--spec-hub-dir PATH] [--with-dashboard]` | Gera deterministicamente `catalog.yaml` (e opcionalmente `Dashboard.base` do Obsidian). |
| `cap check-traceability [--req REQ-ID]... [--repo-dir PATH]` | Valida cobertura `@pytest.mark.spec("REQ-...")` para os `REQ-ID`s informados (ou lista todos os encontrados). |
| `cap verify-contracts [--repo-dir PATH] [--spec-hub-dir PATH]` | Valida contratos públicos das Living Capabilities contra a AST real. |
| `cap check-drift [--repo-dir PATH] [--spec-hub-dir PATH] [--change PATH]` | Detecta `CONTRACT_DRIFT` e `UNOWNED_CODE`; aceita `--change` autorizando evolução de contratos. |

---

## 4. Grupo `mcp` — Servidor Local `harness-mcp` (11 Tools)

| Subcomando | Flags Principais | Descrição |
|---|---|---|
| `mcp serve` | `--spec-hub-dir`, `--workspace-root` | Inicia o servidor JSON-RPC 2.0 `harness-mcp` sobre `stdio`. |
| `mcp list-tools` | `--spec-hub-dir`, `--workspace-root` | Lista as 11 tools registradas no servidor local. |
| `mcp config` | `--format opencode\|mcp-json`, `--target-dir`, `--spec-hub-dir`, `--workspace-root`, `--project-dir`, `--no-git-exclude`, `--stdout` | Gera e grava o JSON canônico de cliente MCP registrando o arquivo em `.git/info/exclude` (salvo `--no-git-exclude`). |

As **11 ferramentas** expostas pelo `harness-mcp`:
`cap_tree`, `cap_get`, `propose_change`, `get_role_brief`, `get_language_rules`, `verify_code`, `check_drift`, `propose_spec_amendment`, `advance_gate`, `run_sensors` e `validate_diff` (detalhes em [`docs/architecture/federated-sdd-platform.md`](./architecture/federated-sdd-platform.md)).

---

## 5. Grupo `learn` — Loop de Melhoria Contínua

```bash
harness learn synthesize \
  [--days 7] \
  [--spec-hub-dir PATH] \
  [--sensor-events-file PATH] \
  [--json-output]
```
Sintetiza propostas priorizadas pela Hierarquia de Prevenção (`1=sensor` → `2=language_pack` → `3=hotspot/eval` → `4=role_brief`) para abertura de PRs HITL. Usado diretamente pelo `reusable-flywheel-learner.yml` (sem dependência de `flywheel.learner`).

---

## 6. Grupos `flywheel` e `hub` — SSOT Multi-Flywheel (`SPEC-015` / `SPEC-016`)

### `harness flywheel`
| Subcomando | Flags Principais | Função |
|---|---|---|
| `flywheel init PATH` | `--version`, `--config`, `--harness-ref` (default `main`) | Inicializa um novo Flywheel Execution Engine com *thin callers*. |
| `flywheel update PATH` | `--version`, `--harness-ref`, `--dry-run`, `--sync / --no-sync` | Regenera workflows *thin callers*, bump de versões e valida imports. Use `--no-sync` para atualizar apenas CI/CD. |
| `flywheel status PATH` | — | Health check: versões instaladas vs. disponíveis e validação de imports. |
| `flywheel update-all` | `--dry-run`, `--strategy patch\|minor\|major`, `--only TEXT` | Atualiza todos os flywheels configurados no `config.yaml` com release automático. |

### `harness hub`
| Subcomando | Flags Principais | Função |
|---|---|---|
| `hub init PATH` | `--project` *(obrigatório)*, `--org`, `--flywheel-repo`, `--harness-ref`, `--with-superpowers / --no-superpowers` | Instancia um novo Spec Hub federado com CI/CD e sensores. |
| `hub update [PATH]` | `--harness-ref`, `--flywheel-repo`, `--dry-run`, `--with-superpowers / --no-superpowers`, `--skip-workflows` | Atualiza os *thin callers* e sensores de um Spec Hub existente. |

---

## 7. `judge`, `audit`, `install`, `verify` e `release`

### `harness judge`
```bash
harness judge [--local] [--fast] [--out-file PATH] [--repo-dir PATH] [--base-ref TEXT]
```
Executa o LLM-as-a-Judge canônico via **Pydantic AI** (`PydanticValidatorRunner`) ou a auto-avaliação local contra as 3 regras normativas (`Gate Rule 1`, `Gate Rule 2`, `Gate Rule 3`). Use `--fast` para voto único consolidado.

### `harness audit`
```bash
harness audit [--path PATH] [--mask-sensitive-data]
```
Audita conformidade e impede vazamento de IPs privados, hostnames internos ou segredos (`--mask-sensitive-data`).

### `harness install`, `verify` e `release`
```bash
harness install [--path PATH] ...   # instala templates de harness, skills e Superpowers
harness verify                      # executa sensores determinísticos locais
harness release ...                 # calcula ou emite a próxima release semântica
```

---

## 8. State Tracker e Ciclos `spec` / `bug`

### Primitivas de State Tracking (Redis)
```bash
harness init                                              # inicializa spec no barramento
harness plan --spec specs/SPEC-042.md                     # registra spec e subtarefas no Redis
harness status SPEC-042                                   # exibe progresso consolidado
harness update SPEC-042 task-1 IN_PROGRESS --worker w1 --pr 42
harness resume SPEC-042                                   # retoma próxima subtarefa pendente
harness get-spec SPEC-042                                 # imprime SpecRun em JSON (read-only)
```

### Grupo `spec` (compatibilidade e execução de ondas)
`spec start`, `spec plan`, `spec approve`, `spec run`, `spec continue`, `spec status`, `spec watch`, `spec finish`, `spec refine`, `spec fanout`, `spec sync-hub`.

### Grupo `bug` (Spec-Driven Bugfix)
`bug logs`, `bug plan`, `bug ready`, `bug generate-test`, `bug verify-repro`, `bug run`, `bug rca`, `bug continue`, `bug finish`.

---

## 9. Remoções e Substituições Canônicas

| Removido / Legado | Substituição Canônica v2 |
|---|---|
| `flywheel` / `harness-state` (binários separados) | `harness` |
| DeepEval / `GEval` | Pydantic AI (`PydanticValidatorRunner` / `FunctionalRuleBattery`) |
| `python -m flywheel.learner` | `harness learn synthesize` |
| Cópia manual de workflows em flywheels/hubs | `harness flywheel update` / `harness hub update` |
| `specs/SPEC-XXX.md` editável nos spokes | `capabilities/` no Spec Hub + `.harness/spec-lock.json` read-only nos spokes |
