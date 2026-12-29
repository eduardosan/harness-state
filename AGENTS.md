# AGENTS.md — `harness-state`

- **Git & Proteção:** Proibido commit/push/merge direto em `main` e proibido criar/enviar tags. Use branch dedicada e abra PR com `gh pr create`.
- **Qualidade Python:** `uv run pytest`, `uv run ruff check .`, `uv run isort --check-only .`, `uv run pyright` e `just verify`. Sem funções aninhadas, sem `try` aninhado/em import, sem `_` fora de classe e docstrings Google Style (`Business Rule:` em testes).
- **Configuração:** Nunca commitar hosts/IPs/segredos reais; use variáveis 12-Factor e `local.mk` não versionado.

<!-- SUPERPOWERS-HARNESS:START -->
# Superpowers & Federated SDD (MCP-First)

1. **Invocação Obrigatória de Skills:** Use `harness-mcp` (`harness mcp serve`) ou a CLI `harness` para toda descoberta, validação e transição de gate; siga `using-superpowers` -> `hub-orchestration` com simetria CLI vs. agente direto.
2. **Ciclo de Desenvolvimento Federado:** NUNCA execute papéis especialistas inline; delegue papéis isolados (`NAVIGATOR`, `SPEC_ARCHITECT`, `TEST_ENGINEER`, `RCA_INVESTIGATOR`, `CODER`, `MODULARITY_REVIEWER`, `IDIOM_REVIEWER`, `VERIFIER`) via `get_role_brief` (Claude Code: tool `Agent`/`Task` com `.claude/agents/harness-*.md`; Gemini/Antigravity: `invoke_subagent` com `EnableWriteTools=false` em `READ_ONLY`). Use `harness spec plan` (legado) ou `harness cap change`, `CODER` carrega o Language Pack, `MODULARITY_REVIEWER` (condicional e educativo) roda antes do `IDIOM_REVIEWER` (`spec_router`), e `just verify` valida antes do PR. Todos os agentes e Judge usam failover `opencode -> openrouter -> ollama`; budget de tokens aplica-se **apenas** no fallback `ollama` (ilimitado nos demais).
3. **Análise de Bugs (RCA Mandatória):** Em falhas, acione `RCA_INVESTIGATOR` (read-only) com `rca_guidelines.md`, aplicando Triagem de Esporadicidade, Diagrama de Ishikawa e 5 Porquês; **Proibição de Mascaramento** (sem `except: pass` ou `|| true`).
4. **Local da Spec (SSOT):** Grave no hub federado (`<project>-spec-hub/changes/active/` ou legado `<project>-spec-hub/specs/SPEC-XXX.md` / `SPEC-XXX-<slug>.md`), nunca em `docs/superpowers/specs/`.
5. **Infraestrutura Gerenciada (Acesso Remoto Restrito):** Nunca acesse hosts/containers remotos via SSH/`pct`/`qm`/`pvesh` sem autorização explícita pontual do operador.
6. **Governança e Sincronização Obrigatória de Prompts (Langfuse SSOT):** Declare sempre `prompts:` no frontmatter (ou `prompts: []`), salve `draft` no Langfuse durante a onda e promova para `production` no Langfuse no fechamento.
7. **Proibido Escrever na `main` & Finalização Obrigatória com PR:** Em hipótese nenhuma escreva/edite arquivos, commite, dê push ou faça merge na `main`. Crie e troque para uma branch dedicada (`feat/...`, `fix/...`, `chore/...`, `docs/...`) **antes** de qualquer alteração e finalize sempre com `just verify` verde, commit, `git push -u origin <branch>` e abertura de PR via `gh pr create` (nunca crie ou envie tags).
<!-- SUPERPOWERS-HARNESS:END -->
