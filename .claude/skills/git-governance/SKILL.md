---
name: git-governance
description: >
  Governança de branches Git, proteção da branch `main`, proibição de tags e abertura de Pull Requests via GitHub CLI (`gh`).
---

# Governança Git e Pull Requests

1. **Proteção Absoluta da Branch `main`:**
   - Em hipótese nenhuma escreva/edite arquivos, commite, faça merge, rebase ou push diretamente na branch `main`. Crie e troque para uma branch dedicada **antes** de iniciar qualquer edição.
   - Toda modificação deve ocorrer em uma branch de trabalho (`feat/...`, `fix/...`, `chore/...`, `docs/...`).
2. **Proibição de Criação de Tags:**
   - Agentes nunca devem executar `git tag` ou `git push --tags`.
3. **Skills de Harness da Linguagem Obrigatórias Antes de Abrir ou Fechar o PR:**
   - Em **qualquer ciclo de desenvolvimento** (spec, bugfix, refatoração ou manutenção), **antes de abrir ou fechar o PR**, execute obrigatoriamente as skills de harness da linguagem do repositório (`fluent-python` e `python-style` para Python; `go-idioms` para Go; `ts-react` para TypeScript/React; além de `tdd-workflow`, `cicd-strictness` e `harness-judge-verification`) e valide `just verify` 100% verde.
4. **Abertura de Pull Request (`gh pr create`):**
   - Após validar as skills da linguagem e `just verify`, envie a branch (`git push -u origin <branch>`) e abra o Pull Request referenciando o identificador `SPEC-XXX` (ou `Ref: SPEC-XXX`) e incluindo obrigatoriamente `Closes #<issue>` (ou `Fixes #<issue>` em bugs) no corpo do PR para fechar automaticamente a issue vinculada no merge (ou deixe o `harness spec run` automatizar o push e abertura do PR).
   - **Finalização Obrigatória com PR:** Toda tarefa que modifica arquivos deve ser concluída em branch dedicada com commit, push e PR aberto via `gh pr create` — nunca finalize deixando alterações locais não commitadas ou na `main`.
