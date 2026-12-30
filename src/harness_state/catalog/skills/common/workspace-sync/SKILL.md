---
name: workspace-sync
description: >
  MANDATÓRIO como Passo 0 antes de qualquer exploração, planejamento, RCA ou execução
  de agente de IA em um workspace. Garante que `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`
  (com `SPEC-HUB-RULES`), `.claude/skills/` (incluindo linguagens do projeto), subagentes
  `.claude/agents/harness-*.md` e configs MCP estejam sincronizados com o `harness-state`
  vigente, além de atualizar repositórios Git em `main` limpa de forma segura.
---

# Workspace Sync (Pré-Voo Obrigatório)

Execute **sempre antes** de qualquer tarefa de agente de IA (planejamento, RCA, codificação ou revisão):

## 1. Comando Canônico (Simetria CLI ↔ `harness-mcp`)

- **CLI:**
  ```bash
  harness workspace sync --path <workspace_root> [--spec-hub-dir <hub_dir>]
  ```
- **MCP (`harness-mcp`):** tool `workspace_sync` (`sync_git`, `with_superpowers`, `all_languages`, `include_mcp_config`, `force`).

## 2. O Que É Garantido

1. **Instruções atualizadas via fingerprint SHA-256 (`.harness/workspace-sync.json`):**
   - Atualiza `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` (`SUPERPOWERS-HARNESS` + `SPEC-HUB-RULES`).
   - Copia `.claude/skills/` (`common/`, `hub/` e skills de todas as linguagens detectadas em `manifest.yaml` + subdiretórios, ou todas com `--all-languages`).
   - Copia `.claude/agents/harness-*.md` e provisiona `opencode.json` + `.mcp.json` quando `--mcp-config` estiver ativo.
   - **Zero poluição de spoke:** não cria `justfile`, `.github/workflows/`, `specs/` nem `.harness/sensors/` na raiz do workspace.
2. **Sincronização Git segura (`--sync-git`):**
   - Atualiza o `spec-hub` e spokes com `git pull --ff-only` **apenas** quando estiverem em `main` com working tree limpo.
   - Repositórios em branch de trabalho (`feat/...`, `fix/...`, `change/...`) ou com alterações não commitadas recebem apenas `git fetch --prune` sem descartar estado local.
3. **Sem rede desnecessária:**
   - Quando o fingerprint coincide e os arquivos obrigatórios existem, o sync é no-op imediato.
   - Use `--no-sync-git` quando o caller (ex.: Slack Bot) já tiver executado sincronização Git com credenciais escopadas.
