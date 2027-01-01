"""Instalador do catálogo unificado de Harnesses (`harness init`) por linguagem."""

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from harness_state import superpowers
from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK
from harness_state.installer_assets import (
    SPEC_HUB_RULES_END_TAG,
    SPEC_HUB_RULES_START_TAG,
    build_spec_hub_rules_block,
    copy_skill_group,
    discover_spec_hub_dir,
    get_catalog_root,
    get_templates_root,
    install_agent_guidelines,
    install_claude_agents,
    is_spec_hub_root,
    upsert_guidelines_file,
)
from harness_state.pyproject_packages import read_project_name

__all__ = [
    "BOUNDARY_CONTRACT_REL_PATH",
    "ROOT_PACKAGES_PLACEHOLDER",
    "SPEC_HUB_RULES_END_TAG",
    "SPEC_HUB_RULES_START_TAG",
    "SUPERPOWERS_GUIDELINES_BLOCK",
    "HarnessInitResult",
    "build_spec_hub_rules_block",
    "collect_root_package_names",
    "copy_if_needed",
    "copy_skill_group",
    "detect_project_language",
    "discover_spec_hub_dir",
    "ensure_gitignore_isolation",
    "get_catalog_root",
    "get_default_user_config_path",
    "get_templates_root",
    "install_agent_guidelines",
    "install_boundary_contract",
    "install_claude_agents",
    "install_module_harness",
    "install_pre_commit_hook",
    "install_sensors",
    "is_spec_hub_root",
    "parse_git_dir_pointer",
    "read_core_hooks_path",
    "resolve_contract_root_packages",
    "resolve_git_common_dir",
    "resolve_git_dir",
    "resolve_git_hooks_dir",
    "upsert_guidelines_file",
]

BOUNDARY_CONTRACT_REL_PATH = Path(".harness") / "sensors" / "rules" / "importlinter.ini"
ROOT_PACKAGES_PLACEHOLDER = "{{ROOT_PACKAGES}}"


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


def collect_root_package_names(project_root: Path) -> list[str]:
    """Enumera os nomes dos pacotes-raiz importáveis presentes no spoke.

    Considera o layout `src` quando presente e, na ausência dele, a própria
    raiz do projeto. Somente diretórios com `__init__.py` contam como pacote.

    Args:
        project_root: Raiz do módulo local.

    Returns:
        Lista ordenada de nomes de pacotes-raiz encontrados no disco.
    """
    src_dir = project_root / "src"
    base_dir = src_dir if src_dir.is_dir() else project_root
    if not base_dir.is_dir():
        return []
    return [
        child.name
        for child in sorted(base_dir.iterdir())
        if child.is_dir()
        and not child.name.startswith(".")
        and (child / "__init__.py").is_file()
    ]


def resolve_contract_root_packages(project_root: Path) -> list[str]:
    """Resolve os pacotes-raiz declarados no contrato de fronteiras do spoke.

    Args:
        project_root: Raiz do módulo local.

    Returns:
        Pacotes encontrados no disco ou, na ausência destes, o nome do projeto
        normalizado (`-` e `.` viram `_`); lista vazia quando indetectável.
    """
    discovered = collect_root_package_names(project_root)
    if discovered:
        return discovered
    normalized = re.sub(r"[-.]+", "_", read_project_name(project_root).strip())
    return [normalized] if normalized else []


def install_boundary_contract(project_root: Path, force: bool = False) -> str:
    """Provisiona o contrato consumido pelo gate de fronteiras arquiteturais.

    O hook de pre-commit só executa o `lint-imports` quando o contrato existe em
    `.harness/sensors/rules/importlinter.ini`; provisioná-lo junto ao hook é o
    que torna o gate de fronteiras (REQ-BL-018-04) exigível em todo spoke.

    Args:
        project_root: Raiz do módulo local.
        force: Se True, sobrescreve um contrato já existente no spoke.

    Returns:
        Caminho relativo do contrato no spoke, ou string vazia quando não há
        contrato a provisionar (template ausente ou nenhum pacote-raiz Python).
    """
    template_path = (
        get_catalog_root() / "pipeline" / "sensors" / "rules" / "importlinter.ini"
    )
    root_packages = resolve_contract_root_packages(project_root)
    if not template_path.is_file() or not root_packages:
        return ""
    contract_path = project_root / BOUNDARY_CONTRACT_REL_PATH
    if contract_path.exists() and not force:
        return str(contract_path.relative_to(project_root))
    rendered = template_path.read_text(encoding="utf-8").replace(
        ROOT_PACKAGES_PLACEHOLDER, "\n    ".join(root_packages)
    )
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(rendered, encoding="utf-8")
    return str(contract_path.relative_to(project_root))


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


def parse_git_dir_pointer(dot_git: Path) -> Path | None:
    """Resolve o destino de um `.git` em arquivo (`gitdir: <caminho>`).

    Worktrees e submódulos Git substituem o diretório `.git` por um arquivo que
    aponta para o diretório administrativo real do repositório.

    Args:
        dot_git: Caminho do arquivo `.git` presente na raiz do spoke.

    Returns:
        Diretório administrativo apontado pelo ponteiro ou `None` quando o
        arquivo não declara um `gitdir:` existente.
    """
    pointer = dot_git.read_text(encoding="utf-8").strip()
    prefix = "gitdir:"
    if not pointer.lower().startswith(prefix):
        return None
    target_text = pointer[len(prefix) :].strip()
    if not target_text:
        return None
    target = Path(target_text)
    if not target.is_absolute():
        target = dot_git.parent / target
    return target if target.is_dir() else None


def resolve_git_dir(project_root: Path) -> Path | None:
    """Retorna o diretório Git efetivo do spoke.

    Args:
        project_root: Raiz do spoke.

    Returns:
        Diretório `.git` (ou o destino de um `.git` em arquivo) ou `None`
        quando `project_root` não é um repositório Git.
    """
    dot_git = project_root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        return parse_git_dir_pointer(dot_git)
    return None


def resolve_git_common_dir(git_dir: Path) -> Path:
    """Resolve o diretório Git comum compartilhado entre worktrees.

    Args:
        git_dir: Diretório Git efetivo do worktree (ex: `.../worktrees/<nome>`).

    Returns:
        Diretório Git comum (onde vivem `hooks/` e `config`), ou o próprio
        `git_dir` quando não há ponteiro `commondir`.
    """
    commondir_file = git_dir / "commondir"
    if not commondir_file.is_file():
        return git_dir
    pointer = commondir_file.read_text(encoding="utf-8").strip()
    if not pointer:
        return git_dir
    candidate = Path(pointer)
    if not candidate.is_absolute():
        candidate = git_dir / candidate
    resolved = candidate.resolve()
    return resolved if resolved.is_dir() else git_dir


def read_core_hooks_path(config_text: str) -> str:
    """Extrai o valor de `core.hooksPath` de um arquivo `config` do Git.

    Args:
        config_text: Conteúdo textual do arquivo `config` do repositório.

    Returns:
        Valor configurado de `core.hooksPath` ou string vazia quando ausente.
    """
    in_core_section = False
    hooks_path = ""
    for raw_line in config_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_core_section = line[1:-1].strip().lower() == "core"
            continue
        if not in_core_section or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip().lower() == "hookspath":
            hooks_path = value.strip().strip('"')
    return hooks_path


def resolve_git_hooks_dir(project_root: Path) -> Path | None:
    """Resolve o diretório de hooks que o Git efetivamente consulta no spoke.

    Cobre os layouts em que `.git/hooks` não é o caminho executado pelo Git:
    worktrees e submódulos (`.git` em arquivo + `commondir`), repositórios com
    `core.hooksPath` configurado e repositórios cujo diretório `hooks` ainda
    não existe.

    Args:
        project_root: Raiz do spoke.

    Returns:
        Diretório de hooks efetivo ou `None` quando não há repositório Git.
    """
    git_dir = resolve_git_dir(project_root)
    if git_dir is None:
        return None
    common_dir = resolve_git_common_dir(git_dir)
    for config_file in (git_dir / "config", common_dir / "config"):
        if not config_file.is_file():
            continue
        configured = read_core_hooks_path(config_file.read_text(encoding="utf-8"))
        if not configured:
            continue
        hooks_dir = Path(configured).expanduser()
        if hooks_dir.is_absolute():
            return hooks_dir
        return project_root / hooks_dir
    return common_dir / "hooks"


def install_pre_commit_hook(resolved_root: Path, catalog_root: Path) -> None:
    """Instala o hook de pre-commit em `.harness/hooks/` e no hooks dir efetivo.

    O hook só torna os gates determinísticos (lint, complexidade e fronteiras)
    exigíveis quando é gravado no diretório que o Git realmente consulta ao
    criar um commit — resolvido por `resolve_git_hooks_dir`, que cobre
    worktrees, `core.hooksPath` e repositórios sem `.git/hooks` pré-existente.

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
    git_hooks_dir = resolve_git_hooks_dir(resolved_root)
    if git_hooks_dir is None:
        return
    git_hooks_dir.mkdir(parents=True, exist_ok=True)
    effective_hook = git_hooks_dir / "pre-commit"
    shutil.copy2(hook_src, effective_hook)
    effective_hook.chmod(0o755)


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
        installed_skills.extend(
            superpowers.install_superpowers_from_upstream(project_root=resolved_root)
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
    boundary_contract = install_boundary_contract(resolved_root, force=force)
    if boundary_contract:
        installed_pipeline.append(boundary_contract)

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
