"""Bloco de diretrizes Superpowers para injeção em AGENTS.md e CLAUDE.md.

Este módulo contém a constante canônica ``SUPERPOWERS_GUIDELINES_BLOCK`` usada
pelo instalador para injetar as regras de execução (skills, ciclo federado SDD,
RCA obrigatória, SSOT de specs e restrição de acesso à infraestrutura
gerenciada) nos arquivos de diretrizes dos repositórios.
"""

SUPERPOWERS_GUIDELINES_BLOCK = """<!-- SUPERPOWERS-HARNESS:START -->
# Superpowers & Federated SDD Workflow

Este repositório é gerenciado pelo **agentic-flywheel** e utiliza o **Superpowers**
como metodologia de engenharia e execução autônoma de agentes de IA.

## Regras de Execução para Agentes de IA:
1. **Invocação Obrigatória de Skills:** Ao iniciar qualquer tarefa, consulte
   `using-superpowers` (independentemente do runtime/harness) e invoque as skills
   pertinentes antes de agir ou responder. Em qualquer fluxo de spec, `spec-run`,
   planejamento ou atualização guiada por spec, siga obrigatoriamente a cadeia
   **`using-superpowers` ➔ `hub-orchestration`** (para garantir descoberta prévia
   `SPEC-011` anti-duplicação de specs e sincronia de `capabilities/*/capability.yaml`).
   **Simetria Estrita CLI vs. Agente Direto:**
   não deve haver diferença entre executar o fluxo de `spec` ou `bug` pela CLI
   (`harness spec` / `harness bug`) ou chamando diretamente um agente — todo agente
   operando diretamente DEVE invocar a CLI `harness` para todas as transições de
   estado e efeitos colaterais determinísticos (descoberta `SPEC-011`, fan-out H3,
   State Tracker Redis, consulta de logs WIF, transições de labels/marcadores de
   Issue, sync `draft` ➔ `production` no Langfuse e fechamento transacional/telemetria),
   atuando na camada cognitiva sem simular manualmente esses estados.
2. **Ciclo de Desenvolvimento Federado:**
   - **Brainstorming:** Ao conceber novas funcionalidades, use
     `superpowers:brainstorming` estruturando a spec mestre em
     `<project>-spec-hub/specs/SPEC-XXX.md`.
   - **Planejamento & Fan-out:** Use `harness spec plan specs/SPEC-XXX.md` para
     decompor a spec mestre e gerar sub-specs cirúrgicas nos repositórios afetados
     (`<spoke>/specs/<spec_id>.md`).
   - **TDD:** Implemente sob TDD estrito com prefixo `Business Rule:` nos testes
     unitários (`tests/unit/`).
   - **Revisão Pré-PR pela Skill da Linguagem (Obrigatória):** Antes de finalizar
     qualquer tarefa e abrir um PR, o agente gerador de código DEVE carregar e
     executar a revisão do próprio diff usando a skill da linguagem do repositório
     (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react`
     para TypeScript/React), além de `tdd-workflow`, `cicd-strictness` e
     `harness-judge-verification`.
   - **Verificação Contínua:** Execute `just verify` antes de submeter PRs. O feedback
     prescritivo é gerado por `.harness/sensors/format_feedback.sh`.
   - **Sync-Back:** Sincronize qualquer ajuste na sub-spec local de volta ao hub via
     `harness spec sync-hub`.
3. **Análise de Bugs (RCA Mandatória):** Ao diagnosticar ou refinar
   qualquer falha, erro de pipeline ou teste vermelho, **antes de qualquer alteração
   de código**, consulte `.claude/skills/bug-workflow/SKILL.md` (e
   `hub-orchestration` quando no Spec Hub), invoque `superpowers:systematic-debugging`
   e aplique `specs/prompts/rca_guidelines.md` (quando presente no repositório):
   - **Fluxo CLI de Bug:** utilize `harness bug logs`, `harness bug plan`,
     `harness bug ready`, `harness bug run`, `harness bug rca` e `harness bug finish`.
   - **Proibição de Mascaramento:** é terminantemente proibido usar
     `try...except`, `except: pass`, `|| true` ou mocks artificiais apenas para
     fazer a pipeline passar — a exceção indica um desvio real a diagnosticar.
   - **Triagem de Esporadicidade:** verifique se a falha é transiente ou
     estrutural/repetível; RCA é obrigatória para falhas repetíveis.
   - **Diagrama de Ishikawa:** documente os eixos Método, Máquina/Ambiente,
     Mão de Obra/Agente, Material/Dependências, Medição/Testes e Meio Ambiente.
   - **5 Porquês:** rejeite correções que apenas resolvam o sintoma; a correção
     deve atuar na causa raiz estrutural.
4. **Local da Spec (SSOT):** Onde o fluxo `superpowers:brainstorming` indicaria
   gravar o design doc em `docs/superpowers/specs/`, grave no SSOT federado:
   `<project>-spec-hub/specs/SPEC-XXX.md` (spec mestre no hub) ou
   `<spoke>/specs/<spec_id>.md` (sub-spec no spoke), reutilizando o frontmatter
   de `specs/SPEC-TEMPLATE.md`. Numere sequencialmente no formato
   `SPEC-XXX-<slug>.md` (zero-padded, tomando o próximo número disponível) e
   mantenha o `spec_id` do frontmatter igual ao identificador `SPEC-XXX`.
5. **Infraestrutura Gerenciada (Acesso Remoto Restrito):** É TERMINANTEMENTE
   PROIBIDO conectar via SSH (incluindo bastion/jump), executar comandos de
   virtualização remota (`pct`/`qm`/`pvesh`), ou acessar remotamente
   servidores de virtualização e containers LXC gerenciados pelo ecossistema —
   os nomes de host, IPs e identificadores dessas máquinas vivam APENAS em
   arquivos de configuração locais (configs de Ansible e segredos de ambiente),
   nunca nas diretrizes — sem AUTORIZAÇÃO EXPLÍCITA DO OPERADOR, concedida
   manualmente por ele na conversa (autorização pontual, não reutilizável).
   Medições de capacidade/logs/processos nessas máquinas devem ser solicitadas
   ao operador, que executará os comandos manualmente e encaminhará a saída
   ao agente.
6. **Governança e Sincronização Obrigatória de Prompts (Langfuse SSOT):**
   - **Mapeamento em Specs (Sempre Presente):** O mapeamento formal de prompts no
     frontmatter (`prompts:`) e na seção `§3.5` é obrigatório em toda especificação.
     Quando envolver agentes de IA ou alterações em prompts/instruções de LLM, mapeie
     todos os prompts (`name`, `target_repo`, `file`, `symbol`, `description`). Quando
     não houver impacto em prompts de IA/LLM, declare explicitamente `prompts: []` no
     frontmatter e registre a justificativa em `§3.5` (nunca omita).
   - **Onda de Agentes (Draft):** Quando houver prompts mapeados, tanto na execução
     pela CLI quanto na execução direta por agente, a onda que implementa o código DEVE
     sempre usar o fluxo canônico (`harness spec run` / `harness bug run`) para baixar
     a versão vigente, atualizar o fallback local (ex: `prompts.py`) e salvar como
     `draft` no Langfuse.
   - **Fechamento (Production):** Ao concluir formalmente a spec (`harness spec finish`
     / Gate 5) ou o bug (`harness bug finish`), os prompts mapeados devem ser
     promovidos de forma atômica para `production` no Langfuse SSOT.
   - **Simetria de Sincronização:** Todo agente (CLI, subprocesso ou chamada direta)
     deve manter os arquivos de prompt sincronizados e executar os comandos canônicos
     de sincronização do `harness`.
<!-- SUPERPOWERS-HARNESS:END -->"""
