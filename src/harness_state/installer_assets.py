"""Utilitários compartilhados de catálogo, skills e diretrizes do instalador."""

import shutil
from pathlib import Path

from harness_state.capability_manifest import (
    RepoMetadata,
    find_restricted_repos_in_manifest,
    load_manifest,
)
from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK

__all__ = [
    "SPEC_HUB_RULES_END_TAG",
    "SPEC_HUB_RULES_START_TAG",
    "build_spec_hub_rules_block",
    "copy_skill_group",
    "discover_spec_hub_dir",
    "get_catalog_root",
    "get_templates_root",
    "install_agent_guidelines",
    "install_claude_agents",
    "is_spec_hub_root",
    "upsert_guidelines_file",
]

SPEC_HUB_RULES_START_TAG = "<!-- SPEC-HUB-RULES:START -->"
SPEC_HUB_RULES_END_TAG = "<!-- SPEC-HUB-RULES:END -->"


def get_catalog_root() -> Path:
    """Retorna o diretório raiz do catálogo de harnesses embutido no pacote."""
    return Path(__file__).resolve().parent / "catalog"


def get_templates_root() -> Path:
    """Retorna o diretório de templates de sensores do repositório."""
    return Path(__file__).resolve().parents[2] / "templates" / "harness"


def is_spec_hub_root(project_root: Path) -> bool:
    """Identifica se o diretório raiz corresponde a um Spec Hub federado."""
    return (project_root / "manifest.yaml").is_file()


def upsert_guidelines_file(
    file_path: Path,
    block: str,
    *,
    start_tag: str = "<!-- SUPERPOWERS-HARNESS:START -->",
    end_tag: str = "<!-- SUPERPOWERS-HARNESS:END -->",
) -> bool:
    """Insere ou atualiza o bloco de diretrizes em um arquivo markdown."""
    if not file_path.exists():
        file_path.write_text(block.strip() + "\n", encoding="utf-8")
        return True

    existing_content = file_path.read_text(encoding="utf-8")
    if start_tag in existing_content and end_tag in existing_content:
        before = existing_content.split(start_tag, 1)[0]
        after = existing_content.split(end_tag, 1)[1]
        new_content = before + block.strip() + after
    elif existing_content.strip():
        new_content = existing_content.rstrip() + "\n\n" + block.strip() + "\n"
    else:
        new_content = block.strip() + "\n"

    if new_content != existing_content:
        file_path.write_text(new_content, encoding="utf-8")
        return True
    return False


def discover_spec_hub_dir(project_root: Path) -> Path | None:
    """Localiza o spec-hub próximo ao projeto sem subir indefinidamente na árvore."""
    resolved = project_root.resolve()
    if (resolved / "manifest.yaml").is_file():
        return resolved

    for base_dir in (resolved, resolved.parent):
        if not base_dir.is_dir():
            continue
        for child in sorted(base_dir.iterdir()):
            if (
                child.is_dir()
                and "spec-hub" in child.name
                and (child / "manifest.yaml").is_file()
            ):
                return child
    return None


def build_spec_hub_rules_block(spec_hub_dir: Path) -> str:
    """Monta o bloco Markdown `SPEC-HUB-RULES` a partir do spec-hub."""
    manifest_path = spec_hub_dir / "manifest.yaml"
    restricted_repos: list[RepoMetadata] = []
    if manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        restricted_repos = find_restricted_repos_in_manifest(manifest)

    rules_file = spec_hub_dir / "guidelines" / "agent-rules.md"
    rules_text = (
        rules_file.read_text(encoding="utf-8").strip()
        if rules_file.is_file()
        else ""
    )

    if not restricted_repos and not rules_text:
        return ""

    lines: list[str] = [
        SPEC_HUB_RULES_START_TAG,
        "# Regras do Ecossistema (Spec Hub)",
    ]
    if restricted_repos:
        lines.extend(
            [
                "",
                "## Repositórios Protegidos (Política Upstream / Vendor)",
                "",
                "| Repositório | Ownership | Política de Modificação |",
                "| --- | --- | --- |",
            ]
        )
        for repo_meta in restricted_repos:
            repo_label = repo_meta.repo or repo_meta.name
            lines.append(
                f"| `{repo_label}` | `{repo_meta.ownership}` | `{repo_meta.modification_policy}` |"
            )

    if rules_text:
        lines.extend(["", rules_text])

    lines.append(SPEC_HUB_RULES_END_TAG)
    return "\n".join(lines)


def install_claude_agents(project_root: Path) -> list[str]:
    """Instala definições nativas de subagentes Claude Code em `.claude/agents/`."""
    catalog_agents_dir = get_catalog_root() / "agents"
    if not catalog_agents_dir.is_dir():
        return []
    target_agents_dir = project_root / ".claude" / "agents"
    target_agents_dir.mkdir(parents=True, exist_ok=True)
    installed: list[str] = []
    for agent_file in sorted(catalog_agents_dir.glob("harness-*.md")):
        if not agent_file.is_file():
            continue
        dest_file = target_agents_dir / agent_file.name
        shutil.copy2(agent_file, dest_file)
        installed.append(str(dest_file.relative_to(project_root)))
    return installed


def install_agent_guidelines(
    project_root: Path,
    spec_hub_dir: Path | None = None,
) -> list[str]:
    """Garante diretrizes do Superpowers, SDD e Spec Hub em AGENTS/CLAUDE/GEMINI."""
    resolved_hub = (
        spec_hub_dir
        if spec_hub_dir is not None
        else discover_spec_hub_dir(project_root)
    )
    spec_hub_rules_block = (
        build_spec_hub_rules_block(resolved_hub) if resolved_hub is not None else ""
    )

    updated_files: list[str] = []
    for filename in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        doc_path = project_root / filename
        superpowers_changed = upsert_guidelines_file(
            doc_path, SUPERPOWERS_GUIDELINES_BLOCK
        )
        rules_changed = False
        if spec_hub_rules_block:
            rules_changed = upsert_guidelines_file(
                doc_path,
                spec_hub_rules_block,
                start_tag=SPEC_HUB_RULES_START_TAG,
                end_tag=SPEC_HUB_RULES_END_TAG,
            )
        if superpowers_changed or rules_changed:
            updated_files.append(filename)

    return updated_files


def copy_skill_group(
    source_group_dir: Path, target_skills_dir: Path, project_root: Path
) -> list[str]:
    """Copia todas as pastas de skills de um grupo para o diretório `.claude/skills`."""
    installed: list[str] = []
    if not source_group_dir.is_dir():
        return installed

    for skill_dir in sorted(source_group_dir.iterdir()):
        if not skill_dir.is_dir():
            continue
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        dest_dir = target_skills_dir / skill_dir.name
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(skill_dir, dest_dir)
        for copied_file in sorted(dest_dir.rglob("*")):
            if copied_file.is_file():
                installed.append(str(copied_file.relative_to(project_root)))
    return installed
