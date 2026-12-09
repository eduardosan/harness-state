---
name: bug-workflow
description: >
  Fluxo oficial de refinamento, triagem, diagnóstico RCA e resolução de defeitos
  via `harness bug` integrado ao Superpowers (`systematic-debugging` e `test-driven-development`).
  Use esta skill sempre que um bug, erro de produção, regressão ou falha de teste for reportado.
---

# Spec-Driven Bugfix Workflow (`harness bug`) com Superpowers

Esta skill governa o ciclo completo de refinamento e correção de defeitos no ecossistema federado (`agentic-flywheel` + `harness-state`), sempre operando em conjunto com o **Superpowers**.

## 1. Princípios Obrigatórios (Superpowers + RCA)

1. **Superpowers Primeiro:** Invoque sempre `superpowers:using-superpowers` e `superpowers:systematic-debugging` antes de propor qualquer alteração de código.
2. **RCA Mandatória Antes do Fix:** Leia e aplique `specs/prompts/rca_guidelines.md` (quando presente no repositório):
   - **Triagem de Esporadicidade:** Diferencie falha transiente vs. estrutural/repetível.
   - **Diagrama de Ishikawa:** Analise Método, Máquina/Ambiente, Agente, Material/Dependências, Medição/Testes e Meio Ambiente.
   - **5 Porquês:** Atue exclusivamente na causa raiz estrutural — rejeite remendos no sintoma.
3. **Proibição Absoluta de Mascaramento:** Nunca use `except: pass`, `|| true`, mocks artificiais ou defaults silenciosos para esconder falhas.
4. **TDD Fail-First (`superpowers:test-driven-development`):** Todo defeito exige um teste unitário em `tests/unit/` com docstring iniciando por `Business Rule:` que falhe antes da correção (RED) e passe após o fix (GREEN).

## 2. Ciclo de Refinamento e Execução via CLI (`harness bug`)

1. **Coleta de Evidências / Logs (quando houver observabilidade):**
   ```bash
   harness bug logs --since 1h
   ```
2. **Elicitação e Refinamento do Plano de Bug (Gate 0):**
   - Refine sintomas, comportamento observado vs. esperado, spoke afetado, capacidade DDD, passos determinísticos de reprodução, teste fail-first e prompts governados (se aplicável):
   ```bash
   harness bug plan --prompt "<sintomas e contexto>"
   # Para evoluir/refinar uma issue existente:
   harness bug plan --issue <ISSUE-ID> --prompt "<ajustes>"
   ```
3. **Aprovação do Gate 0 (Pronto para Execução):**
   ```bash
   harness bug ready <ISSUE-ID>
   ```
4. **Execução Autônoma & Validação Fail-First:**
   ```bash
   harness bug verify-repro tests/unit/test_<bug>.py
   harness bug run <ISSUE-ID> --agent pydantic-coder
   ```
   - Sempre execute `just verify` para validar todos os sensores determinísticos.
5. **Revisão RCA (Gate 2) e Encerramento (Gate 5 + Langfuse):**
   ```bash
   harness bug rca <ISSUE-ID>
   harness bug finish <ISSUE-ID>
   ```
   - Quando o defeito envolver prompts de IA, a onda de execução registra a versão `draft` e `harness bug finish` promove atomicamente para `production` no Langfuse SSOT.
