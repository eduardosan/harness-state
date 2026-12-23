# harness-state

Núcleo open-source e desacoplado de **State Tracking**, **Control Plane MCP (`harness-mcp`)**, **Orquestração Multi-Agente**, **Quality Gates com Pydantic AI** e **Ciclo de Vida SDD v2 (Capability-First)** federado.

Distribuído sob a licença [GNU Affero General Public License v3 (AGPL-3.0)](./LICENSE).

---

## O Que É (Arquitetura v2: `CHG-001` + `CHG-002` + `CHG-003`)

O `harness-state` concentra **100% das regras** do ecossistema e pode ser instalado em múltiplos flywheels e Spec Hubs sem duplicação de lógica:

- **Capability-First SDD & Ondas Topológicas (`CHG-001`)**: Living Capability Specs (`capabilities/<id>/<id>.md` + `REQ-*.md`) separadas de deltas temporários (`changes/active/<CHG|BUG>.md` → `changes/archive/`), com DAG composto (`Capabilities × Repositórios`), `catalog.yaml`, `Dashboard.base` (Obsidian Git-Backed Vault) e lockfiles read-only nos spokes (`.harness/spec-lock.json`).
- **Control Plane Único — `harness-mcp` (11 tools) + CLI `harness` (`CHG-003`)**: Paridade entre IDE/Chat (JSON-RPC 2.0 sobre `stdio`) e CLI/CI. Inclui `harness mcp config --format opencode|mcp-json` com proteção idempotente em `.git/info/exclude`, `run_sensors`, `validate_diff` e `PydanticCoderRunner.attach_mcp_server`.
- **Avaliação de Código 100% Pydantic AI (`CHG-002`, zero DeepEval)**: `PydanticValidatorRunner` (`AgentRole.VERIFIER`, `pydantic-ai-slim[openai]` com `PromptedOutput`), bateria negativa `FunctionalRuleBattery` (3 `PydanticRuleMetric`, maioria de 3 votos) e *escape hatch* HITL auditável `judge_override_reason` exclusivo via `workflow_dispatch`.
- **SSOT de Workflows Reutilizáveis Multi-Flywheel (`SPEC-015` / `SPEC-016`)**: Catálogo canônico de *thin callers* gerenciado por `harness flywheel init|update` e `harness hub init|update`. Os workflows reutilizáveis integram `harness-mcp` (`opencode` → `pydantic-coder` → `aider`), *traceability/contracts/drift* reais, `record_wave_completion` em bugs e `harness learn synthesize` (agnóstico de `flywheel.learner`).
- **Sensores Determinísticos & Bidirecionalidade `Spec ↔ Code`**: `ast_sensor.py` (`PYF000`–`PYF007`), `complexity_sensor.py` (`complexipy <= 15`), `type_baseline.py`, `cicd_sensor.py`, `config_sensor.py`, `spec_router.py`, Traceability Gate (`@pytest.mark.spec`), Contract-to-AST Gate e Drift Sensor (`CONTRACT_DRIFT` / `UNOWNED_CODE`).
- **Auditoria e Higienização**: `harness audit --mask-sensitive-data` impede vazamento de IPs privados, hostnames internos ou segredos neste repositório público.

---

## Instalação

O binário disponibilizado é o **`harness`** (pacote Python `harness-state`):

```bash
# Instalação global via uv tool
uv tool install --force git+https://github.com/eduardosan/harness-state.git

# Ou via pip
pip install git+https://github.com/eduardosan/harness-state.git
```

---

## Como Executar o Novo Fluxo (Guia Rápido)

1. **Setup local (Spec Hub no Obsidian + `harness-mcp`)**
   ```bash
   # No diretório do repositório alvo (spoke, hub ou flywheel):
   harness mcp config --format opencode --spec-hub-dir ../<project>-spec-hub
   # ou para clientes compatíveis com .mcp.json:
   harness mcp config --format mcp-json --spec-hub-dir ../<project>-spec-hub
   harness mcp list-tools   # confirma as 11 ferramentas registradas
   ```
   Abra o clone local do `<project>-spec-hub` como Vault dedicado do Obsidian (sincronizado exclusivamente via Git; nunca use cloud sync sobre `.git/`).

2. **Feature em Ondas Topológicas (`CHG-XXX`)**
   ```bash
   harness cap tree --spec-hub-dir ../<project>-spec-hub
   harness cap show <capability-id> --spec-hub-dir ../<project>-spec-hub
   harness cap change <capability-id> "Descrição da mudança" --change-type feature --spec-hub-dir ../<project>-spec-hub
   # Após implementar testes @pytest.mark.spec("REQ-...") e src/:
   harness cap check-traceability --req REQ-XX-01 --repo-dir .
   harness cap verify-contracts --repo-dir . --spec-hub-dir ../<project>-spec-hub
   harness cap check-drift --repo-dir . --spec-hub-dir ../<project>-spec-hub --change ../<project>-spec-hub/changes/active/CHG-XXX.md
   harness cap build-catalog --spec-hub-dir ../<project>-spec-hub --with-dashboard
   ```

3. **Bug Unificado (`BUG-XXX` — Tipo A ou Tipo B)**
   ```bash
   harness cap change <capability-id> "Sintoma observado" --change-type bug --spec-hub-dir ../<project>-spec-hub
   harness bug logs --container <app> --severity ERROR --since 1h
   harness bug plan "Sintoma" --repo <org>/<spoke>
   harness bug run <issue-id>
   harness bug finish <issue-id> --pr <num>
   harness learn synthesize --days 7 --spec-hub-dir ../<project>-spec-hub
   ```

4. **Propagação Multi-Flywheel e Multi-Hub (`SPEC-015` / `SPEC-016`)**
   ```bash
   # Atualiza os thin callers de um flywheel a partir do catálogo canônico do harness-state:
   harness flywheel update . --harness-ref main --no-sync
   # Atualiza os thin callers e sensores de um Spec Hub federado:
   harness hub update . --harness-ref main --no-superpowers
   ```

5. **Override HITL Auditável do Judge em Release**
   Em caso de falso positivo comprovado durante o corte de release, dispare `release.yml` manualmente via **`workflow_dispatch`** preenchendo `judge_override_reason` (ignorado em pushes automáticos; registrado integralmente nos logs/sumário da release).

6. **Auditoria de Segurança**
   ```bash
   harness audit --mask-sensitive-data
   ```

---

## Configuração 12-Factor

O `harness-state` é agnóstico de infraestrutura física. Configure via variáveis de ambiente ou `~/.config/harness/config.yaml` (gitignored):

```bash
export HARNESS_REDIS_HOST="127.0.0.1"
export HARNESS_REDIS_PORT="6379"
export ES_URL="http://127.0.0.1:9200"
export ES_INDEX="harness-sensor-telemetry"
export SPEC_HUB_REPO="org/spec-hub"
export LLM_JUDGE_MODEL="<modelo-primario>"
export LLM_JUDGE_FALLBACK_MODEL="<modelo-fallback>"
```

---

## Documentação

- [Fluxo Operacional v2 (Guia Completo)](./docs/flow.md)
- [Referência de Comandos da CLI `harness`](./docs/cli.md)
- [Índice de Arquitetura](./docs/architecture/README.md)
- [Plataforma de Harness SDD Federada](./docs/architecture/federated-sdd-platform.md)
- [Ciclo de Resolução de Bugs Guiado por SDD](./docs/architecture/bug-lifecycle-sdd-flow.md)
- [Staged Code Evaluation & Cross-Repo Gate](./docs/architecture/code-evaluation-flow.md)

---

## Desenvolvimento e Testes

Consulte [`CONTRIBUTING.md`](./CONTRIBUTING.md) para diretrizes de contribuição e convenções de estilo.

```bash
uv sync              # sincroniza dependências
just verify          # executa pyright (strict), ruff, isort, sensores e testes
```

---

## Licença

Software livre sob a licença [GNU Affero General Public License v3 (AGPL-3.0)](./LICENSE).
