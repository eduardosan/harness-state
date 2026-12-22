---
name: bug-workflow
description: >
  Fluxo canônico de Spec-Driven Bugfix Lifecycle (Bottom-Up): Bug Intake via prompt,
  triagem cross-repo no Spec Hub, investigação iterativa de logs via WIF (roles/logging.viewer),
  gatilho de status (bug:ready), TDD fail-first, RCA obrigatória (Ishikawa + 5 Porquês),
  reconciliação com specs (Cenários A/B/C), ondas multi-repo e fechamento transacional via `harness bug`.
  Use sempre integrado ao Superpowers (`using-superpowers`, `systematic-debugging`, `test-driven-development`).
---

# Spec-Driven Bugfix Lifecycle (`harness bug`) com Superpowers

Ancorado em `docs/architecture/bug-lifecycle-sdd-flow.md` e `docs/architecture/federated-sdd-platform.md`, o ciclo de bugs é **Bottom-Up** e trata a **Issue como SSOT do defeito** (um bug **não** cria uma nova spec imediatamente — a reconciliação com specs ocorre após a RCA).

## 1. Princípios Inegociáveis (Superpowers + RCA + Simetria CLI)

1. **Superpowers Sempre Primeiro:** Invoque `superpowers:using-superpowers` e `superpowers:systematic-debugging` antes de qualquer hipótese ou edição de código.
2. **Simetria Estrita CLI vs. Agente Direto:** Não há diferença entre executar o fluxo de bug pela CLI ou diretamente via agente — o agente direto **DEVE** invocar `harness bug logs/plan/ready/verify-repro/run/rca/finish` para todas as transições de estado (WIF logs, marcador `<!-- flywheel:bug-plan:v1 -->`, labels `bug:planned` ➔ `bug:ready` ➔ `bug:reproduced`, sync Langfuse e telemetria RCA no Elasticsearch), nunca simulando esses efeitos colaterais manualmente.
3. **Proibição Absoluta de Mascaramento:** Nunca use `try...except`, `except: pass`, `|| true`, fallbacks silenciosos ou mocks artificiais para ocultar erros de ambiente ou contrato.
4. **RCA Mandatória (`specs/prompts/rca_guidelines.md`):**
   - **(a) Triagem de Esporadicidade:** Diferencie falha transiente vs. estrutural/repetível (RCA é mandatória para falhas repetíveis).
   - **(b) Diagrama de Ishikawa (6 eixos):** Método, Máquina/Ambiente, Mão de Obra/Agente, Material/Dependências, Medição/Testes e Meio Ambiente.
   - **(c) 5 Porquês (5 Whys):** Rejeite correções de sintoma; intervenha na causa raiz estrutural.
5. **TDD Fail-First (`superpowers:test-driven-development`):** Gere e execute um teste automatizado (`Red`) em `tests/unit/` com docstring `Business Rule:` comprovando a falha por violação de regra de negócio antes de qualquer patch.

## 2. Etapas Canônicas & Comandos `harness bug`

### Etapa 0 — Bug Intake Planning Mode & Gate 0
- Nenhum bug entra como Issue crua. Elicite estruturadamente via prompt: sumário, comportamento observado vs. esperado, spoke (ou `unknown`), capacidade DDD (`capabilities/<id>/capability.yaml`), `runtime_contract`, passos determinísticos de reprodução, contrato do teste fail-first (`Business Rule:`) e `--prompts` (se afetar prompts do Langfuse).
- Confirme o plano estruturado no **Gate 0** antes de criar/disparar a Issue (`<!-- flywheel:bug-plan:v1 -->`):
  ```bash
  harness bug plan --prompt "<sintomas e contexto>" [--cloud-log /tmp/curated_log.json] [--prompts <nome>]
  # Para refinar uma issue existente:
  harness bug plan --issue <ISSUE-ID> --prompt "<ajustes>"
  ```

### Etapa 1 — Triagem Cross-Repo & Loop Iterativo de Logs via WIF (`< 500ms`)
- Quando o repositório de origem for incerto, abra Issue de Triagem no `<project>-spec-hub` (`bug:triage-needed`).
- Leia configurações declarativas em `manifest.yaml` (`cloud_environments`) e consulte logs diretamente via WIF com menor privilégio estrito (`roles/logging.viewer`), variando janelas (`--since`, `--start`/`--end`, `--container`, `--severity`, `--filter`):
  ```bash
  harness bug logs --container <container> --since 2h --severity ERROR
  harness bug logs --container <container> --start "<ISO>" --end "<ISO>" --out /tmp/curated_log.json
  harness bug logs --filter "jsonPayload.trace_id=<trace_id>"
  ```
- **Curadoria Cirúrgica:** Incorpore à Issue **somente** o trecho de log relevante (`--cloud-log`), descartando ruídos exploratórios.
- Cruze `capabilities/` e `manifest.yaml`: se isolado em 1 spoke, roteie para o spoke; se transversal, mantenha Issue Mestre no Hub + Fan-Out de sub-issues.

### Etapa 2 e 3 — Gatilho de Status (`bug:ready`) & Reprodução Fail-First (`Red`)
- A transição `bug:planned` ➔ `bug:ready` (`status:bug/ready`) é o **Gatilho Canônico de Disparo** da esteira:
  ```bash
  harness bug ready <ISSUE-ID>
  harness bug verify-repro tests/unit/test_<bug>.py
  ```
- O teste deve falhar deterministicamente (`bug:reproduced`). Se passar sem correção (`False Green`), bloqueie em `bug:repro-failed`.

### Etapa 4 e 5 — RCA & Reconciliação com Specs no Spec Hub
Após isolar a causa raiz (`harness bug rca <ISSUE-ID>`), avalie o acervo `<project>-spec-hub/specs/`:
- **Cenário A (Alteração de Spec Existente):** Regra existia mas estava ambígua/incompleta ➔ atualizar spec no Hub + **Gate 2** (`bug:spec-approval-needed`).
- **Cenário B (Criação de Nova Spec):** Comportamento novo/caso omisso ➔ criar nova spec no Hub + **Gate 2** (`bug:spec-approval-needed`).
- **Cenário C (Nenhuma Alteração de Spec):** Spec já estava clara; defeito puramente de implementação ➔ vincular à spec vigente (`Ref: SPEC-XXX`).

### Etapa 6 e 7 — Ondas Multi-Repo, Fix (`Green`), Gate e Fechamento Transacional
- **Mapeamento e Sincronização de Prompts (Langfuse SSOT — SPEC-PROMPT-01):** Sempre que o bug envolver instruções de agentes ou prompts LLM (incluindo reconciliação nos Cenários A/B com spec no Hub), mapeie explicitamente o prompt em `prompts:` (`name`, `target_repo`, `file`, `symbol`, `description`) e na seção `§3.5` da spec afetada (além de `--prompts <nome>` no `harness bug plan`). O `harness bug run` baixa a última versão do **Langfuse**, salva a versão `draft` durante o fix e atualiza o fallback local (`prompts.py`).
- **Ondas Topológicas (DAG somente-leitura via `manifest.yaml`):**
  - Branch obrigatória de agente: `agent/bug-issue-{N}-{slug}`.
  - Em bugs multi-repo: **Wave 1** (SDK/lib upstream) faz PR ➔ merge ➔ tag SemVer; `harness bug finish` em spoke intermediário **NÃO** fecha a Issue originária (comenta progresso e registra `UPSTREAM_MERGED`). **Wave 2** (consumidor) atualiza dependência (`uv lock --upgrade-package`), valida reprodução e abre PR com `Fixes #<issue>` e `Ref: SPEC-XXX`.
- Execute `harness bug run <ISSUE-ID> --agent pydantic-coder` e valide `just verify` (100% verde) + Cross-Repo Gate (**Score >= 90 & APPROVED**) + **Gate 3** (Code Review).
- **Entregáveis Obrigatórios no GitHub:**
  - Na Issue SSOT: plano (`<!-- flywheel:bug-plan:v1 -->`), evidência curada (`--cloud-log`), status (`bug:planned` ➔ `bug:ready` ➔ `bug:reproduced`) e RCA completa (`Ishikawa + 5 Porquês`).
  - No PR do spoke (`agent/bug-issue-{N}-{slug}`): teste fail-first (`Business Rule:`), fix mínimo, fallback local de prompts (`prompts.py`) quando aplicável, revisão obrigatória pelas skills de harness da linguagem antes de abrir ou fechar o PR (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react` para TypeScript/React; além de `tdd-workflow`, `cicd-strictness` e `harness-judge-verification`), `just verify` verde, `git push -u origin agent/bug-issue-{N}-{slug}` e `gh pr create --title "fix(<escopo>): ..." --body "... Fixes #<issue> Ref: SPEC-XXX"`.
  - No Spec Hub (Cenários A/B): PR em branch dedicada com a spec atualizada/criada + `capabilities/<id>/capability.yaml`.
  - **Proibido ao agente:** push/commit direto na `main` e criação/envio de tags (`git tag`, `git push --tags`).
- Encerre transacionalmente no `origin_spoke`:
  ```bash
  harness bug finish <ISSUE-ID> [--pr <NUM>]
  ```
  Isso fecha a Issue originária, promove atomicamente os prompts vinculados para `production` no Langfuse, sincroniza contratos e emite telemetria RCA para o Elasticsearch.
