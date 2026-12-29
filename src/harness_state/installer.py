"""Instalador do catálogo unificado de Harnesses (`harness init`) por linguagem."""

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from harness_state.capabilities import (
    RepoMetadata,
    find_restricted_repos_in_manifest,
    load_manifest,
)
from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK

SPEC_HUB_RULES_START_TAG = "<!-- SPEC-HUB-RULES:START -->"
SPEC_HUB_RULES_END_TAG = "<!-- SPEC-HUB-RULES:END -->"


@dataclass(slots=True)
class HarnessInitResult:
    """Resultado da instalação do harness no pacote local.

    Attributes:
        project_root: Diretório raiz do módulo onde o harness foi instalado.
        language: Linguagem detectada ou selecionada para o módulo.
        installed_skills: Lista de caminhos relativos de skills instaladas.
        installed_pipeline_files: Lista de arquivos de pipeline instalados.
        config_file: Caminho do arquivo de configuração local instalado/verificado.
    """

    project_root: Path
    language: str
    installed_skills: list[str] = field(default_factory=list)
    installed_pipeline_files: list[str] = field(default_factory=list)
    config_file: str = ""


def get_catalog_root() -> Path:
    """Retorna o diretório raiz do catálogo de harnesses embutido no pacote.

    Returns:
        Path apontando para `src/harness_state/catalog`.
    """
    return Path(__file__).resolve().parent / "catalog"


def get_templates_root() -> Path:
    """Retorna o diretório de templates de sensores do repositório.

    Returns:
        Path apontando para `templates/harness` na raiz do repositório.
    """
    return Path(__file__).resolve().parents[2] / "templates" / "harness"


def is_spec_hub_root(project_root: Path) -> bool:
    """Identifica se o diretório raiz corresponde a um Spec Hub federado.

    Args:
        project_root: Caminho para a raiz do repositório local.

    Returns:
        True quando existir `manifest.yaml` na raiz do diretório.
    """
    return (project_root / "manifest.yaml").is_file()


def detect_project_language(project_root: Path) -> str:
    """Detecta a linguagem principal do módulo local a partir de arquivos de manifesto.

    Args:
        project_root: Caminho para a raiz do pacote local.

    Returns:
        Identificador da linguagem ('python', 'go', 'typescript', 'cicd' ou 'hub').
    """
    if (project_root / "pyproject.toml").is_file() or (
        project_root / "setup.py"
    ).is_file():
        return "python"
    if (project_root / "go.mod").is_file():
        return "go"
    if (project_root / "package.json").is_file() or (
        project_root / "tsconfig.json"
    ).is_file():
        return "typescript"
    if is_spec_hub_root(project_root):
        return "hub"
    if (project_root / ".github" / "workflows").is_dir() or (
        project_root / "cloudbuild"
    ).is_dir():
        return "cicd"
    return "python"


def upsert_guidelines_file(
    file_path: Path,
    block: str,
    *,
    start_tag: str = "<!-- SUPERPOWERS-HARNESS:START -->",
    end_tag: str = "<!-- SUPERPOWERS-HARNESS:END -->",
) -> bool:
    """Insere ou atualiza o bloco de diretrizes em um arquivo markdown.

    Args:
        file_path: Caminho para o arquivo markdown.
        block: Conteúdo do bloco formatado com marcadores de início e fim.
        start_tag: Marcador inicial do bloco gerenciado.
        end_tag: Marcador final do bloco gerenciado.

    Returns:
        True se o arquivo foi modificado ou criado; False caso contrário.
    """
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
    """Localiza o spec-hub próximo ao projeto sem subir indefinidamente na árvore.

    Verifica apenas `project_root/manifest.yaml`, `project_root/*spec-hub*/manifest.yaml`
    e `project_root.parent/*spec-hub*/manifest.yaml`.

    Args:
        project_root: Diretório raiz do módulo local.

    Returns:
        Caminho do diretório do spec-hub encontrado, ou None.
    """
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
    """Monta o bloco Markdown `SPEC-HUB-RULES` a partir do spec-hub.

    Args:
        spec_hub_dir: Diretório raiz do `<project>-spec-hub`.

    Returns:
        Bloco encapsulado por `SPEC_HUB_RULES_START_TAG`/`SPEC_HUB_RULES_END_TAG`,
        ou string vazia quando não houver repositórios restritos nem `agent-rules.md`.
    """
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
    """Instala definições nativas de subagentes Claude Code em `.claude/agents/`.

    Args:
        project_root: Raiz do módulo local.

    Returns:
        Lista de caminhos relativos dos arquivos de agente instalados.
    """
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
    """Garante as diretrizes do Superpowers, SDD e Spec Hub em AGENTS.md, CLAUDE.md e GEMINI.md.

    Args:
        project_root: Raiz do módulo local.
        spec_hub_dir: Diretório opcional do spec-hub para sincronizar regras específicas.

    Returns:
        Lista de caminhos relativos atualizados ou criados.
    """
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
    """Copia todas as pastas de skills de um grupo para o diretório `.claude/skills`.

    Args:
        source_group_dir: Diretório de origem do grupo no catálogo.
        target_skills_dir: Diretório `.claude/skills` no pacote de destino.
        project_root: Raiz do pacote para cálculo de caminhos relativos.

    Returns:
        Lista de caminhos relativos copiados.
    """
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


def install_sensors(project_root: Path) -> list[str]:
    """Instala os sensores determinísticos do pipeline em `.harness/sensors/`.

    Prioriza os sensores embutidos no catálogo do pacote (`catalog/pipeline/sensors`)
    para funcionar quando instalado globalmente via `uv tool install`.

    Args:
        project_root: Raiz do módulo local.

    Returns:
        Lista de caminhos relativos dos sensores instalados.
    """
    installed: list[str] = []
    sensors_dest = project_root / ".harness" / "sensors"
    sensors_dest.mkdir(parents=True, exist_ok=True)

    catalog_sensors = get_catalog_root() / "pipeline" / "sensors"
    templates_sensors = get_templates_root() / ".harness" / "sensors"
    sensor_names = [
        "format_feedback.sh",
        "ast_sensor.py",
        "complexity_sensor.py",
        "type_baseline.py",
        "spec_router.py",
        "cicd_sensor.py",
        "config_sensor.py",
    ]
    for name in sensor_names:
        src_file = catalog_sensors / name
        if not src_file.is_file():
            src_file = templates_sensors / name
        dest_file = sensors_dest / name
        if src_file.is_file():
            shutil.copy2(src_file, dest_file)
        elif name == "format_feedback.sh":
            dest_file.write_text(
                '#!/usr/bin/env bash\nshift 2\nexec "$@"\n', encoding="utf-8"
            )
        if dest_file.is_file():
            if name.endswith(".sh"):
                dest_file.chmod(0o755)
            installed.append(str(dest_file.relative_to(project_root)))

    return installed


def ensure_gitignore_isolation(resolved_root: Path) -> None:
    """Garante que entradas de isolamento 12-Factor estejam presentes no .gitignore.

    Args:
        resolved_root: Diretório raiz do repositório local.
    """
    gitignore_file = resolved_root / ".gitignore"
    if not gitignore_file.is_file():
        return
    required_ignores = [
        ".harness/config.yaml",
        ".harness/*.yaml",
        ".harness/*.yml",
        ".harness/*.md",
        ".env",
        ".env.*",
        "*.env",
    ]
    content = gitignore_file.read_text(encoding="utf-8")
    missing_ignores = [entry for entry in required_ignores if entry not in content]
    if not missing_ignores:
        return
    with gitignore_file.open("a", encoding="utf-8") as f:
        f.write("\n# Harness & 12-Factor config isolation\n")
        for entry in missing_ignores:
            f.write(f"{entry}\n")


def install_pre_commit_hook(resolved_root: Path, catalog_root: Path) -> None:
    """Instala o hook de pre-commit em `.harness/hooks/` e `.git/hooks/`.

    Args:
        resolved_root: Diretório raiz do módulo local.
        catalog_root: Diretório raiz do catálogo do flywheel.
    """
    hooks_dest = resolved_root / ".harness" / "hooks"
    hooks_dest.mkdir(parents=True, exist_ok=True)
    hook_src = catalog_root / "pipeline" / "hooks" / "pre-commit"
    if not hook_src.is_file():
        return
    hook_dest = hooks_dest / "pre-commit"
    shutil.copy2(hook_src, hook_dest)
    hook_dest.chmod(0o755)
    git_hooks_dir = resolved_root / ".git" / "hooks"
    if git_hooks_dir.is_dir():
        shutil.copy2(hook_src, git_hooks_dir / "pre-commit")
        (git_hooks_dir / "pre-commit").chmod(0o755)


def copy_if_needed(src: Path, dest: Path, force: bool) -> bool:
    """Copia um arquivo caso a origem exista e o destino permita escrita.

    Args:
        src: Caminho do arquivo de origem.
        dest: Caminho do arquivo de destino.
        force: Se True, sobrescreve mesmo que o destino já exista.

    Returns:
        True se o arquivo foi copiado, False caso contrário.
    """
    if src.is_file() and (force or not dest.exists()):
        shutil.copy2(src, dest)
        return True
    return False


def get_default_user_config_path() -> Path:
    """Retorna o caminho padrão do arquivo de configuração do usuário."""
    return Path.home() / ".config" / "harness" / "config.yaml"


def install_module_harness(
    project_root: Path,
    language: str | None = None,
    ci_mode: bool = False,
    force: bool = False,
    with_superpowers: bool = False,
    spec_hub_dir: Path | None = None,
) -> HarnessInitResult:
    """Instala o harness no módulo local.

    Args:
        project_root: Raiz do módulo onde o harness será instalado.
        language: Linguagem opcional; se omitida, é detectada automaticamente.
        ci_mode: Se True, instala apenas pipeline de verificação para CI.
        force: Se True, sobrescreve arquivos de pipeline existentes.
        with_superpowers: Se True, baixa as skills do upstream do Superpowers.
        spec_hub_dir: Diretório opcional do spec-hub para sincronizar regras do ecossistema.

    Returns:
        HarnessInitResult detalhando os artefatos instalados.
    """
    resolved_root = project_root.resolve()
    resolved_lang = language or detect_project_language(resolved_root)
    catalog_root = get_catalog_root()

    # O contexto do agente (skills por linguagem + diretrizes em AGENTS/CLAUDE)
    # é parte estrutural do harness e NÃO depende do modo de execução: a esteira
    # roda agentes headless exatamente onde `harness init --ci` é executado, e
    # omiti-los deixaria o agente sem contexto de estilo, TDD e governança.
    installed_skills: list[str] = []
    target_skills_dir = resolved_root / ".claude" / "skills"
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    common_skills_dir = catalog_root / "skills" / "common"
    lang_skills_dir = catalog_root / "skills" / resolved_lang
    installed_skills.extend(
        copy_skill_group(common_skills_dir, target_skills_dir, resolved_root)
    )
    installed_skills.extend(
        copy_skill_group(lang_skills_dir, target_skills_dir, resolved_root)
    )
    if (
        is_spec_hub_root(resolved_root)
        and resolved_lang != "hub"
    ) or resolved_lang == "yaml":
        hub_skills_dir = catalog_root / "skills" / "hub"
        installed_skills.extend(
            copy_skill_group(hub_skills_dir, target_skills_dir, resolved_root)
        )
    installed_skills.extend(install_claude_agents(resolved_root))
    install_agent_guidelines(resolved_root, spec_hub_dir=spec_hub_dir)

    if with_superpowers:
        from harness_state.superpowers import install_superpowers_from_upstream

        installed_skills.extend(
            install_superpowers_from_upstream(project_root=resolved_root)
        )

    installed_pipeline: list[str] = []
    installed_pipeline.extend(install_sensors(resolved_root))
    ensure_gitignore_isolation(resolved_root)

    justfile_src = catalog_root / "pipeline" / resolved_lang / "justfile"
    if not justfile_src.is_file():
        justfile_src = catalog_root / "pipeline" / "python" / "justfile"
    if copy_if_needed(justfile_src, resolved_root / "justfile", force):
        installed_pipeline.append("justfile")

    install_pre_commit_hook(resolved_root, catalog_root)

    specs_dir = resolved_root / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    template_src = catalog_root / "pipeline" / "common" / "SPEC-TEMPLATE.md"
    if copy_if_needed(template_src, specs_dir / "SPEC-TEMPLATE.md", force):
        installed_pipeline.append("specs/SPEC-TEMPLATE.md")

    workflows_dir = resolved_root / ".github" / "workflows"
    workflows_dir.mkdir(parents=True, exist_ok=True)
    post_merge_src = catalog_root / "pipeline" / "common" / "bug-post-merge.yml"
    if copy_if_needed(post_merge_src, workflows_dir / "bug-post-merge.yml", force):
        installed_pipeline.append(".github/workflows/bug-post-merge.yml")

    tag_gate_src = catalog_root / "pipeline" / "common" / "tag-gate.yml"
    if copy_if_needed(tag_gate_src, workflows_dir / "tag-gate.yml", force):
        installed_pipeline.append(".github/workflows/tag-gate.yml")

    user_cfg = get_default_user_config_path()
    cfg_display = str(user_cfg) if user_cfg.is_file() else ""

    return HarnessInitResult(
        project_root=resolved_root,
        language=resolved_lang,
        installed_skills=installed_skills,
        installed_pipeline_files=installed_pipeline,
        config_file=cfg_display,
    )


if __name__ == "__main__":
    # Teste rápido
    print("Installer module loaded successfully")
