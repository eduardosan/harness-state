"""Bloco de diretrizes Superpowers para injeção em AGENTS.md, CLAUDE.md e GEMINI.md.

Este módulo contém a constante canônica ``SUPERPOWERS_GUIDELINES_BLOCK`` usada
pelo instalador para injetar as regras de execução (skills, ciclo federado SDD,
orquestração multi-agente real no Claude/Gemini, failover LLM
``opencode -> openrouter -> ollama`` com budget exclusivo no Ollama, RCA
obrigatória, SSOT de specs e restrição de acesso à infraestrutura gerenciada).
"""

SUPERPOWERS_GUIDELINES_BLOCK = """<!-- SUPERPOWERS-HARNESS:START -->
# Superpowers & Federated SDD (MCP-First)

1. **Mandatory Skill Invocation:** Run `workspace-sync` (`harness workspace sync` or MCP `workspace_sync`) before any agent execution and check `project-baseline` (`harness baseline status`, non-blocking); use `harness-mcp` (`harness mcp serve`) or the `harness` CLI for all discovery, validation, and gate transitions; follow `using-superpowers` -> `hub-orchestration` with strict CLI vs. direct-agent symmetry.
2. **Federated Development Cycle:** NEVER execute specialist roles inline; delegate isolated roles (`NAVIGATOR`, `SPEC_ARCHITECT`, `TEST_ENGINEER`, `RCA_INVESTIGATOR`, `CODER`, `MODULARITY_REVIEWER`, `IDIOM_REVIEWER`, `VERIFIER`) via `get_role_brief` (Claude Code: `Agent`/`Task` tool with `.claude/agents/harness-*.md`; Gemini/Antigravity: `invoke_subagent` with `EnableWriteTools=false` for `READ_ONLY`). Use `harness spec plan` (legacy) or `harness cap change`, `CODER` loads the Language Pack, `MODULARITY_REVIEWER` (conditional & educational) runs before `IDIOM_REVIEWER` (`spec_router`), and `just verify` validates before PR. All agents and Judge use `opencode -> openrouter -> ollama` failover; token budgets apply **only** on the `ollama` fallback (unlimited otherwise).
3. **Bug Analysis (Mandatory RCA):** On failures, invoke `RCA_INVESTIGATOR` (read-only) with `rca_guidelines.md`, applying Sporadicity Triage, Ishikawa Diagram, and 5 Whys; **Error Masking Prohibition** (never use `except: pass` or `|| true`).
4. **Spec Location (SSOT):** Write specs in the federated hub (`<project>-spec-hub/changes/active/` or legacy `<project>-spec-hub/specs/SPEC-XXX.md` / `SPEC-XXX-<slug>.md`), never in `docs/superpowers/specs/`.
5. **Managed Infrastructure (Restricted Remote Access):** Never access remote hosts/containers via SSH/`pct`/`qm`/`pvesh` without explicit one-time operator approval.
6. **Mandatory Prompt Governance & Sync (Langfuse SSOT):** Always declare `prompts:` in frontmatter (or `prompts: []`), save `draft` in Langfuse during the wave, and promote to `production` in Langfuse on closure.
7. **No Writes to `main` & Mandatory PR Closure:** Never write/edit files, commit, push, or merge directly to `main`. Create and switch to a dedicated branch (`feat/...`, `fix/...`, `chore/...`, `docs/...`) **before** any change and finish with green `just verify`, commit, `git push -u origin <branch>`, and PR via `gh pr create` (never create or push `git tag`).
<!-- SUPERPOWERS-HARNESS:END -->"""
