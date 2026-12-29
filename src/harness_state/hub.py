"""Gerenciamento do ciclo de vida e atualização de CI/CD de Spec Hubs (SPEC-015).

Permite instanciar novos Spec Hubs federados (`harness hub init`) e atualizar
os workflows thin callers, sensores e skills de Spec Hubs existentes
(`harness hub update`) sem sobrescrever artefatos de domínio.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml
from rich.console import Console

from harness_state.installer import (
    copy_if_needed,
    copy_skill_group,
    ensure_gitignore_isolation,
    get_catalog_root,
    install_agent_guidelines,
    install_claude_agents,
    install_pre_commit_hook,
    install_sensors,
)

console = Console()

HUB_WORKFLOW_NAMES: tuple[str, ...] = (
    "capabilities-sync.yml",
    "hub-update.yml",
    "spec-dispatch.yml",
    "spec-lint.yml",
)

DEFAULT_FLYWHEEL_REPO = "eduardosan/agentic-flywheel"


@dataclass(slots=True)
class SpecHubSyncResult:
    """Resultado de uma operação de inicialização ou atualização de Spec Hub.

    Attributes:
        hub_root: Diretório raiz do Spec Hub processado.
        project: Nome do projeto registrado no manifest.yaml.
        updated_workflows: Caminhos relativos dos workflows CI/CD gerados/atualizados.
        preserved_files: Artefatos de domínio preservados na atualização.
        dry_run: Indica se a execução ocorreu em modo simulação.
    """

    hub_root: Path
    project: str
    updated_workflows: list[str] = field(default_factory=list)
    preserved_files: list[str] = field(default_factory=list)
    dry_run: bool = False


def render_hub_workflows(
    harness_ref: str = "main",
    flywheel_repo: str = DEFAULT_FLYWHEEL_REPO,
) -> dict[str, str]:
    """Renderiza os thin callers canônicos de CI/CD para Spec Hubs.

    Args:
        harness_ref: Branch, tag ou SHA do `harness-state` a referenciar.
        flywheel_repo: Slug `org/repo` do Flywheel Execution Engine consumidor.

    Returns:
        Dicionário mapeando nome do arquivo YAML para o conteúdo renderizado.

    Raises:
        FileNotFoundError: Se algum template canônico estiver ausente no catálogo.
    """
    templates_dir = get_catalog_root() / "pipeline" / "hub"
    rendered: dict[str, str] = {}
    for filename in HUB_WORKFLOW_NAMES:
        template_path = templates_dir / filename
        if not template_path.is_file():
            raise FileNotFoundError(
                f"Template canônico de Spec Hub ausente no catálogo: {template_path}"
            )
        raw = template_path.read_text(encoding="utf-8")
        rendered[filename] = raw.replace("__HARNESS_REF__", harness_ref).replace(
            "__FLYWHEEL_REPO__", flywheel_repo
        )
    return rendered


def infer_flywheel_repo_from_manifest(manifest_path: Path) -> str:
    """Infere o repositório do Flywheel a partir do manifest.yaml do Spec Hub.

    Args:
        manifest_path: Caminho para o arquivo `manifest.yaml`.

    Returns:
        Slug `org/repo` do repositório com `role: platform`, ou o padrão canônico.
    """
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    for entry in data.get("repositories", []):
        if not isinstance(entry, dict):
            continue
        repo_slug = str(entry.get("repo", "")).strip()
        if not repo_slug:
            continue
        if entry.get("role") == "platform" or entry.get("name") == "agentic-flywheel":
            return repo_slug
    return DEFAULT_FLYWHEEL_REPO


def infer_project_from_manifest(manifest_path: Path) -> str:
    """Lê o identificador de projeto declarado no manifest.yaml.

    Args:
        manifest_path: Caminho para o arquivo `manifest.yaml`.

    Returns:
        Nome do projeto ou nome do diretório pai como fallback.
    """
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    project = str(data.get("project", "")).strip()
    return project or manifest_path.parent.name


def sync_hub_skills_and_sensors(
    hub_root: Path,
    force_pipeline: bool = False,
    with_superpowers: bool = False,
) -> None:
    """Sincroniza skills de Hub, diretrizes, sensores, pre-commit e justfile.

    Args:
        hub_root: Diretório raiz do Spec Hub.
        force_pipeline: Se True, sobrescreve `justfile` e `SPEC-TEMPLATE.md`.
        with_superpowers: Se True, baixa skills upstream do Superpowers.
    """
    catalog_root = get_catalog_root()
    target_skills_dir = hub_root / ".claude" / "skills"
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    copy_skill_group(catalog_root / "skills" / "common", target_skills_dir, hub_root)
    copy_skill_group(catalog_root / "skills" / "hub", target_skills_dir, hub_root)
    install_claude_agents(hub_root)
    install_agent_guidelines(hub_root)

    if with_superpowers:
        from harness_state.superpowers import install_superpowers_from_upstream

        install_superpowers_from_upstream(project_root=hub_root)

    install_sensors(hub_root)
    install_pre_commit_hook(hub_root, catalog_root)
    ensure_gitignore_isolation(hub_root)

    justfile_src = catalog_root / "pipeline" / "cicd" / "justfile"
    copy_if_needed(justfile_src, hub_root / "justfile", force=force_pipeline)

    specs_dir = hub_root / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    template_src = catalog_root / "pipeline" / "common" / "SPEC-TEMPLATE.md"
    copy_if_needed(template_src, specs_dir / "SPEC-TEMPLATE.md", force=force_pipeline)


def write_hub_workflows(
    hub_root: Path,
    harness_ref: str,
    flywheel_repo: str,
    dry_run: bool = False,
) -> list[str]:
    """Escreve ou simula a escrita dos thin callers em `.github/workflows/`.

    Args:
        hub_root: Diretório raiz do Spec Hub.
        harness_ref: Ref do `harness-state` a referenciar nos thin callers.
        flywheel_repo: Repositório do Flywheel usado no `spec-dispatch.yml`.
        dry_run: Se True, não grava arquivos no disco.

    Returns:
        Lista de caminhos relativos dos workflows processados.
    """
    workflows = render_hub_workflows(
        harness_ref=harness_ref, flywheel_repo=flywheel_repo
    )
    workflows_dir = hub_root / ".github" / "workflows"
    if not dry_run:
        workflows_dir.mkdir(parents=True, exist_ok=True)

    updated: list[str] = []
    for filename, content in workflows.items():
        rel_path = f".github/workflows/{filename}"
        if not dry_run:
            (workflows_dir / filename).write_text(content, encoding="utf-8")
        updated.append(rel_path)
    return updated


def build_initial_manifest_payload(
    hub_name: str,
    project: str,
    org: str,
    flywheel_repo: str,
) -> dict[str, object]:
    """Monta o dicionário inicial do `manifest.yaml` para um novo Spec Hub.

    Args:
        hub_name: Nome do diretório/repositório do Spec Hub.
        project: Identificador lógico do projeto.
        org: Organização ou usuário GitHub proprietário do hub.
        flywheel_repo: Slug `org/repo` do Flywheel associado.

    Returns:
        Dicionário pronto para serialização YAML.
    """
    flywheel_name = flywheel_repo.split("/")[-1]
    return {
        "version": "1.0",
        "project": project,
        "repositories": [
            {
                "name": hub_name,
                "repo": f"{org}/{hub_name}",
                "role": "hub",
                "language": "yaml",
                "depends_on": [],
            },
            {
                "name": flywheel_name,
                "repo": flywheel_repo,
                "role": "platform",
                "language": "python",
                "depends_on": [hub_name],
            },
        ],
    }


def init_spec_hub(
    path: Path,
    project: str,
    org: str = "eduardosan",
    flywheel_repo: str = DEFAULT_FLYWHEEL_REPO,
    harness_ref: str = "main",
    with_superpowers: bool = False,
) -> SpecHubSyncResult:
    """Instancia um novo Spec Hub federado com thin callers apontando para `harness-state`.

    Args:
        path: Diretório de destino (deve ser inexistente ou vazio).
        project: Nome identificador do projeto no ecossistema.
        org: Organização ou usuário GitHub proprietário do Spec Hub.
        flywheel_repo: Repositório do Flywheel Execution Engine (`org/repo`).
        harness_ref: Ref do `harness-state` para os workflows reutilizáveis.
        with_superpowers: Se True, baixa skills upstream do Superpowers.

    Returns:
        Instância de `SpecHubSyncResult` descrevendo os artefatos criados.
    """
    hub_root = path.resolve()
    if hub_root.exists() and any(hub_root.iterdir()):
        console.print(f"[bold red]Erro:[/bold red] Diretório {hub_root} não está vazio.")
        raise SystemExit(1)

    for rel_dir in ("products", "capabilities", "specs", ".github/workflows"):
        (hub_root / rel_dir).mkdir(parents=True, exist_ok=True)

    gitignore = hub_root / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(
            ".harness/\n.flywheel_src/\n__pycache__/\n*.log\n", encoding="utf-8"
        )

    manifest_payload = build_initial_manifest_payload(
        hub_name=hub_root.name,
        project=project,
        org=org,
        flywheel_repo=flywheel_repo,
    )
    (hub_root / "manifest.yaml").write_text(
        yaml.dump(manifest_payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    product_payload = {
        "version": "1.0",
        "product_id": project,
        "name": project,
        "client_segment": "platform",
        "description": f"Produto {project} gerenciado via Spec Hub federado.",
        "repositories": [f"{org}/{hub_root.name}", flywheel_repo],
        "capabilities": [],
    }
    (hub_root / "products" / f"{project}.yaml").write_text(
        yaml.dump(product_payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    sync_hub_skills_and_sensors(
        hub_root=hub_root,
        force_pipeline=True,
        with_superpowers=with_superpowers,
    )
    updated_workflows = write_hub_workflows(
        hub_root=hub_root,
        harness_ref=harness_ref,
        flywheel_repo=flywheel_repo,
        dry_run=False,
    )

    console.print(f"[bold green]✓[/bold green] Spec Hub inicializado em {hub_root}")
    return SpecHubSyncResult(
        hub_root=hub_root,
        project=project,
        updated_workflows=updated_workflows,
        preserved_files=[],
        dry_run=False,
    )


def update_spec_hub(
    path: Path,
    harness_ref: str = "main",
    flywheel_repo: str | None = None,
    dry_run: bool = False,
    with_superpowers: bool = False,
    skip_workflows: bool = False,
) -> SpecHubSyncResult:
    """Atualiza o CI/CD (thin callers), sensores e skills de um Spec Hub existente.

    Preserva integralmente `manifest.yaml`, `products/`, `capabilities/` e `specs/`.

    Args:
        path: Diretório raiz do Spec Hub existente.
        harness_ref: Ref/tag/branch do `harness-state` a aplicar nos thin callers.
        flywheel_repo: Repositório opcional do Flywheel; inferido do manifesto se omitido.
        dry_run: Se True, apenas reporta as alterações sem modificar o disco.
        with_superpowers: Se True, sincroniza skills upstream do Superpowers.
        skip_workflows: Se True, sincroniza apenas skills/sensores preservando `.github/workflows/`.

    Returns:
        Instância de `SpecHubSyncResult` com os workflows atualizados e arquivos preservados.
    """
    hub_root = path.resolve()
    manifest_path = hub_root / "manifest.yaml"
    if not hub_root.is_dir() or not manifest_path.is_file():
        console.print(
            f"[bold red]Erro:[/bold red] {hub_root} não é um Spec Hub válido (manifest.yaml ausente)."
        )
        raise SystemExit(1)

    project = infer_project_from_manifest(manifest_path)
    resolved_flywheel = flywheel_repo or infer_flywheel_repo_from_manifest(
        manifest_path
    )
    preserved = ["manifest.yaml", "products/", "capabilities/", "specs/"]
    if skip_workflows:
        preserved.append(".github/workflows/")

    if dry_run:
        planned = (
            []
            if skip_workflows
            else write_hub_workflows(
                hub_root=hub_root,
                harness_ref=harness_ref,
                flywheel_repo=resolved_flywheel,
                dry_run=True,
            )
        )
        console.print(
            f"[yellow]DRY RUN:[/yellow] {len(planned)} workflows seriam atualizados em {hub_root}"
        )
        return SpecHubSyncResult(
            hub_root=hub_root,
            project=project,
            updated_workflows=planned,
            preserved_files=preserved,
            dry_run=True,
        )

    sync_hub_skills_and_sensors(
        hub_root=hub_root,
        force_pipeline=False,
        with_superpowers=with_superpowers,
    )
    updated_workflows = (
        []
        if skip_workflows
        else write_hub_workflows(
            hub_root=hub_root,
            harness_ref=harness_ref,
            flywheel_repo=resolved_flywheel,
            dry_run=False,
        )
    )

    console.print(
        f"[bold green]✓[/bold green] Spec Hub {hub_root} atualizado ({len(updated_workflows)} workflows thin callers)."
    )
    return SpecHubSyncResult(
        hub_root=hub_root,
        project=project,
        updated_workflows=updated_workflows,
        preserved_files=preserved,
        dry_run=False,
    )
