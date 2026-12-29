"""Parsing puro de especificações Markdown, dependências de manifesto e cálculo de ondas."""

from pathlib import Path
from typing import Any

import yaml

from harness_state.models import SpecRun, SubTask, TaskState
from harness_state.spec.proposals import extract_yaml_frontmatter
from harness_state.spec_parser import (
    build_branch,
    derive_ecosystem_from_repo,
    parse_spec_tasks,
    resolve_short_spec_id,
)

__all__ = [
    "build_subtask_from_target_repo_item",
    "calculate_task_wave",
    "calculate_waves",
    "extract_first_markdown_heading",
    "extract_initial_subtasks",
    "extract_prompts_from_spec",
    "load_manifest_dependencies",
    "parse_spec_with_waves",
    "resolve_spec_ecosystem",
    "resolve_spec_id_and_title",
    "resolve_spec_origin_module",
]


def load_manifest_dependencies(
    manifest_path: Path | None = None,
) -> dict[str, list[str]]:
    """Carrega o mapa de dependências a partir do `manifest.yaml` do spec-hub.

    Args:
        manifest_path: Caminho opcional para o arquivo `manifest.yaml`.

    Returns:
        Dicionário mapeando nome ou slug do repositório para suas dependências.
    """
    if manifest_path is None or not manifest_path.is_file():
        return {}

    try:
        content = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        repos_data = content.get("repositories", [])
        dep_map: dict[str, list[str]] = {}
        for entry in repos_data:
            name = entry.get("name", "")
            repo = entry.get("repo", "")
            deps = entry.get("depends_on", [])
            if name:
                dep_map[name] = deps
            if repo:
                dep_map[repo] = deps
        return dep_map
    except (yaml.YAMLError, OSError):
        return {}

def calculate_task_wave(
    tid: str, subtasks: dict[str, SubTask], visited: set[str]
) -> int:
    """Calcula a onda de uma subtarefa recursivamente com proteção de ciclo.

    Args:
        tid: Identificador da subtarefa.
        subtasks: Dicionário completo de subtarefas.
        visited: Conjunto de tarefas já visitadas na cadeia.

    Returns:
        Número inteiro representando a onda de execução (`1`, `2`, ...).
    """
    if tid in visited:
        task = subtasks.get(tid)
        return task.wave if task and task.wave >= 1 else 1
    visited.add(tid)
    task = subtasks.get(tid)
    if task is None:
        return 1
    base_wave = max(task.wave, 1)
    if not task.depends_on:
        return base_wave
    dep_max = max(
        (
            calculate_task_wave(dep_tid, subtasks, visited)
            for dep_tid in task.depends_on
            if dep_tid in subtasks
        ),
        default=0,
    )
    return max(base_wave, 1 + dep_max)

def calculate_waves(
    subtasks: dict[str, SubTask], dep_map: dict[str, list[str]]
) -> dict[str, SubTask]:
    """Calcula a onda (`wave`) e dependências de execução para cada subtarefa.

    Args:
        subtasks: Dicionário de subtarefas extraídas da spec.
        dep_map: Grafo de dependências entre repositórios.

    Returns:
        Dicionário de subtarefas ordenado por onda crescente.
    """
    repo_to_task_id: dict[str, str] = {}
    for tid, task in subtasks.items():
        repo_to_task_id[task.repo] = tid
        repo_to_task_id[task.repo.split("/")[-1]] = tid

    for task in subtasks.values():
        if task.wave == 0:
            continue
        short_name = task.repo.split("/")[-1]
        direct_deps = dep_map.get(task.repo, []) or dep_map.get(short_name, [])
        declared_deps = list(task.depends_on)
        all_deps: list[str] = []
        for dep in declared_deps + direct_deps:
            resolved_dep = repo_to_task_id.get(dep, dep)
            if (
                resolved_dep
                and resolved_dep != task.id
                and resolved_dep in subtasks
                and resolved_dep not in all_deps
            ):
                all_deps.append(resolved_dep)
        task.depends_on = all_deps

    for tid, task in subtasks.items():
        if task.wave == 0:
            continue
        task.wave = calculate_task_wave(tid, subtasks, set())

    ordered = dict(sorted(subtasks.items(), key=lambda item: (item[1].wave, item[0])))
    return ordered

def extract_first_markdown_heading(body: str) -> str:
    """Extrai o primeiro título Markdown (`# ...`) do corpo da especificação.

    Args:
        body: Corpo Markdown da spec.

    Returns:
        Texto do título ou string vazia.
    """
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("#"):
            continue
        candidate = stripped.lstrip("#").strip()
        if candidate:
            return candidate
    return ""

def resolve_spec_id_and_title(
    frontmatter: dict[str, Any],
    body: str,
    file_path: Path,
) -> tuple[str, str]:
    """Resolve o identificador canônico (`spec_id`) e o título da especificação.

    Args:
        frontmatter: Metadados YAML extraídos da spec.
        body: Corpo Markdown da spec.
        file_path: Caminho do arquivo da spec.

    Returns:
        Tupla `(spec_id, title)`.
    """
    spec_id = str(
        frontmatter.get("spec_id") or file_path.stem.split("-")[0] or file_path.stem
    )
    if spec_id.upper().startswith("SPEC") and "-" in file_path.stem:
        parts = file_path.stem.split("-")
        if len(parts) >= 2 and parts[1].isdigit():
            spec_id = f"{parts[0].upper()}-{parts[1]}"

    title = (
        str(frontmatter.get("title") or "")
        or extract_first_markdown_heading(body)
        or spec_id
    )
    return spec_id, title

def resolve_spec_origin_module(
    frontmatter: dict[str, Any],
    file_path: Path,
) -> str:
    """Resolve o módulo de origem (`origin_module`) do frontmatter ou diretório.

    Args:
        frontmatter: Metadados YAML extraídos da spec.
        file_path: Caminho do arquivo da spec.

    Returns:
        Nome do módulo de origem.
    """
    raw_origin = str(frontmatter.get("origin_module") or "").strip()
    if raw_origin and raw_origin not in ("module-name", "unknown"):
        return raw_origin

    parent_dir_name = file_path.resolve().parent.parent.name
    is_hub = parent_dir_name.endswith(("-hub", "-spec-hub"))
    is_invalid = parent_dir_name in ("specs", "paralax-ia", "")
    if not is_hub and not is_invalid:
        return parent_dir_name
    return "paralax-common"

def build_subtask_from_target_repo_item(
    item: Any,
    tid: str,
    spec_id: str,
    origin_module: str,
    file_path: Path,
    ecosystem: str = "",
) -> SubTask | None:
    """Constrói uma `SubTask` a partir de um item de `target_repositories`.

    Args:
        item: Dicionário ou string declarada em `target_repositories`.
        tid: Identificador sequencial da tarefa (ex: `task-1`).
        spec_id: Identificador da spec.
        origin_module: Módulo de origem resolvido.
        file_path: Caminho da spec.
        ecosystem: Namespace do ecossistema (prefixa a branch, SPEC-008).

    Returns:
        Instância de `SubTask` ou None se o item não declarar repositório.
    """
    if isinstance(item, dict):
        repo = str(item.get("repo", "")).strip()
        explicit_wave = int(item.get("wave", 1))
        explicit_deps_raw = item.get("depends_on", [])
        if isinstance(explicit_deps_raw, list):
            explicit_deps = [str(d) for d in explicit_deps_raw]
        elif explicit_deps_raw:
            explicit_deps = [str(explicit_deps_raw)]
        else:
            explicit_deps = []
    else:
        repo = str(item).strip()
        explicit_wave = 1
        explicit_deps = []

    if not repo:
        return None
    if "module-name" in repo:
        repo = repo.replace("module-name", origin_module)
    short_repo = repo.split("/")[-1]
    if short_repo in ("module-name", "unknown"):
        short_repo = origin_module

    return SubTask(
        id=tid,
        repo=repo,
        branch=build_branch(ecosystem, resolve_short_spec_id(spec_id), short_repo),
        wave=explicit_wave,
        depends_on=explicit_deps,
        sub_spec_path=str(file_path),
    )

def extract_initial_subtasks(
    frontmatter: dict[str, Any],
    body: str,
    spec_id: str,
    origin_module: str,
    file_path: Path,
    ecosystem: str = "",
) -> dict[str, SubTask]:
    """Extrai o mapa inicial de `SubTask` do frontmatter ou checkboxes do corpo.

    Args:
        frontmatter: Metadados YAML da spec.
        body: Corpo Markdown da spec.
        spec_id: Identificador da spec.
        origin_module: Módulo de origem.
        file_path: Caminho do arquivo da spec.
        ecosystem: Namespace do ecossistema (prefixa as branches, SPEC-008).

    Returns:
        Dicionário de `SubTask` indexado por ID.
    """
    subtasks: dict[str, SubTask] = {}
    target_repos = frontmatter.get("target_repositories", [])
    task_index = 1

    if isinstance(target_repos, list) and target_repos:
        for item in target_repos:
            tid = f"task-{task_index}"
            subtask = build_subtask_from_target_repo_item(
                item, tid, spec_id, origin_module, file_path, ecosystem
            )
            if subtask is not None:
                subtasks[tid] = subtask
                task_index += 1

    if not subtasks:
        parsed_tasks = parse_spec_tasks(
            body.splitlines(), spec_id=spec_id, ecosystem=ecosystem
        )
        for parsed in parsed_tasks:
            subtasks[parsed.task_id] = SubTask(
                id=parsed.task_id,
                repo=parsed.repo,
                branch=parsed.branch,
                status=TaskState.APPROVED if parsed.checked else TaskState.PENDING,
                sub_spec_path=str(file_path),
            )

    if not subtasks:
        subtasks["task-1"] = SubTask(
            id="task-1",
            repo=origin_module,
            branch=build_branch(
                ecosystem, resolve_short_spec_id(spec_id), origin_module
            ),
            wave=1,
            sub_spec_path=str(file_path),
        )

    return subtasks

def extract_prompts_from_spec(
    frontmatter: dict[str, Any],
    raw_text: str,
) -> list[str]:
    """Extrai os nomes dos prompts declarados no frontmatter ou corpo da spec.

    Args:
        frontmatter: Metadados YAML da spec.
        raw_text: Texto completo da spec.

    Returns:
        Lista de nomes de prompts governados.
    """
    raw_prompts = frontmatter.get("prompts", [])
    extracted_prompts: list[str] = []
    if isinstance(raw_prompts, list):
        for p_item in raw_prompts:
            if isinstance(p_item, dict) and p_item.get("name"):
                extracted_prompts.append(str(p_item["name"]))
            elif p_item and not isinstance(p_item, dict):
                extracted_prompts.append(str(p_item))
    elif isinstance(raw_prompts, str) and raw_prompts.strip():
        extracted_prompts.append(raw_prompts.strip())

    return extracted_prompts

def resolve_spec_ecosystem(
    frontmatter: dict[str, Any], manifest_path: Path | None
) -> str:
    """Resolve o namespace do ecossistema da spec (SPEC-007/008).

    Ordem: frontmatter `ecosystem` → `manifest.yaml::ecosystem` → diretório do
    spec-hub (ex: `harness-spec-hub` → `harness`).

    Args:
        frontmatter: Metadados YAML da spec.
        manifest_path: Caminho do `manifest.yaml` do spec-hub, se conhecido.

    Returns:
        Nome curto do ecossistema (string vazia quando indeterminável).
    """
    declared = str(frontmatter.get("ecosystem") or "").strip()
    if declared:
        return declared
    if manifest_path is not None and manifest_path.is_file():
        try:
            manifest_data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            manifest_data = None
        if isinstance(manifest_data, dict):
            manifest_eco = str(manifest_data.get("ecosystem") or "").strip()
            if manifest_eco:
                return manifest_eco
    if manifest_path is not None and manifest_path.parent.name.endswith("-spec-hub"):
        return derive_ecosystem_from_repo(manifest_path.parent.name)
    return ""

def parse_spec_with_waves(
    file_path: Path,
    manifest_path: Path | None = None,
    author: str = "local-dev",
) -> SpecRun:
    """Lê uma especificação em `<modulo>/specs/SPEC-XXX.md` e calcula suas ondas.

    Args:
        file_path: Caminho para o arquivo da especificação.
        manifest_path: Caminho opcional para o `manifest.yaml` do spec-hub.
        author: Autor ou identificador do planejador.

    Returns:
        Instância de `SpecRun` populada com metadados DDD e tarefas ordenadas por onda.
    """
    raw_text = file_path.read_text(encoding="utf-8")
    frontmatter, body = extract_yaml_frontmatter(raw_text)

    spec_id, title = resolve_spec_id_and_title(frontmatter, body, file_path)

    raw_product = frontmatter.get("product", [])
    if isinstance(raw_product, str):
        products = [raw_product]
    elif isinstance(raw_product, list):
        products = [str(item) for item in raw_product]
    else:
        products = []

    capability = str(frontmatter.get("capability") or "")
    scope = str(frontmatter.get("scope") or "platform")
    origin_module = resolve_spec_origin_module(frontmatter, file_path)

    if manifest_path is None:
        from harness_state.workspace import find_manifest_path

        manifest_path = find_manifest_path(workspace_root=file_path.resolve().parent)

    ecosystem = resolve_spec_ecosystem(frontmatter, manifest_path)

    subtasks = extract_initial_subtasks(
        frontmatter, body, spec_id, origin_module, file_path, ecosystem
    )

    dep_map = load_manifest_dependencies(manifest_path)
    if dep_map:
        subtasks = calculate_waves(subtasks, dep_map)
    else:
        for tid, task in subtasks.items():
            if task.wave != 0:
                task.wave = calculate_task_wave(tid, subtasks, set())
        subtasks = dict(
            sorted(subtasks.items(), key=lambda item: (item[1].wave, item[0]))
        )

    declared_status = str(frontmatter.get("status") or "APPROVED")
    extracted_prompts = extract_prompts_from_spec(frontmatter, raw_text)

    return SpecRun(
        spec_id=spec_id,
        title=title,
        author=author,
        product=products,
        capability=capability,
        scope=scope,
        origin_module=origin_module,
        declared_status=declared_status,
        tasks=subtasks,
        prompts=extracted_prompts,
    )
