"""Parsing de Issues GitHub de bug, modelo BugPlan e descoberta de repositórios candidatos."""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

__all__ = [
    "BugPlan",
    "apply_bug_issue_metadata_line",
    "apply_bug_issue_topology_metadata",
    "collect_manifest_repos",
    "discover_candidate_repositories",
    "extract_git_remote_slug",
    "extract_repos_from_manifest_file",
    "fetch_github_issue_bug_plan",
    "find_latest_bug_spec_file",
    "load_bug_plan_target",
    "parse_bug_issue_markdown",
    "parse_bug_issue_prompts_line",
    "process_bug_issue_section_line",
    "resolve_bug_plan_by_issue_id",
]


@dataclass
class BugPlan:
    """Estrutura formal de especificação de um defeito no ecossistema SDD.

    Attributes:
        title: Título sintético da Issue do defeito.
        summary: Resumo executivo da falha.
        observed_behavior: Comportamento observado anômalo.
        expected_behavior: Comportamento esperado conforme a regra de negócio.
        affected_spoke: Repositório ou componente suspeito / identificado.
        affected_capability: Capacidade DDD afetada.
        runtime_contract: Contrato de runtime violado.
        reproduction_steps: Lista de passos determinísticos de reprodução.
        test_file_path: Caminho relativo do arquivo de teste de reprodução.
        test_function_name: Nome da função de teste unitário.
        business_rule: Regra de negócio obrigatória para o docstring do teste.
        selected_cloud_log: Evidência de log curada do Cloud Logging.
        intake_prompt: Prompt original informado pelo operador / usuário.
        issue_id: Identificador numérico da Issue (se já atribuído).
        linked_spec: Identificador opcional da especificação vinculada.
        spec_approved: Flag indicando aprovação da especificação no Gate 2.
        prompts: Lista de prompts governados associados ao defeito.
        origin_spoke: Spoke onde o incidente foi originalmente detectado.
        wave: Onda de execução topológica (1 para libs/SDKs, 2+ para consumidores).
        depends_on: Lista de dependências diretas mapeadas pelo manifesto.
    """

    title: str
    summary: str
    observed_behavior: str
    expected_behavior: str
    affected_spoke: str
    affected_capability: str
    runtime_contract: str
    reproduction_steps: list[str] = field(default_factory=list)
    test_file_path: str = ""
    test_function_name: str = ""
    business_rule: str = ""
    selected_cloud_log: str | None = None
    intake_prompt: str = ""
    issue_id: int | None = None
    linked_spec: str | None = None
    spec_approved: bool = False
    prompts: list[str] = field(default_factory=list)
    origin_spoke: str = ""
    wave: int = 1
    depends_on: list[str] = field(default_factory=list)
    req_id: str = ""

def extract_repos_from_manifest_file(m_path: Path) -> list[str]:
    """Extrai os identificadores `repo` de um arquivo `manifest.yaml`.

    Args:
        m_path: Caminho do arquivo `manifest.yaml`.

    Returns:
        Lista de identificadores `owner/repo` declarados no manifesto.
    """
    if not m_path.is_file():
        return []
    try:
        data = yaml.safe_load(m_path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return []

    repos: list[str] = []
    for repo_item in data.get("repositories", []):
        if isinstance(repo_item, dict) and repo_item.get("repo"):
            repos.append(str(repo_item["repo"]))
    return repos

def collect_manifest_repos(workspace_root: Path) -> list[str]:
    """Coleta slugs de repositórios declarados em manifestos do workspace."""
    manifest_paths: list[Path] = [workspace_root / "manifest.yaml"]
    if workspace_root.is_dir():
        manifest_paths.extend(
            hub_dir / "manifest.yaml"
            for hub_dir in sorted(workspace_root.glob("*-spec-hub"))
        )
    repos: list[str] = []
    for m_path in manifest_paths:
        for repo_id in extract_repos_from_manifest_file(m_path):
            if repo_id not in repos:
                repos.append(repo_id)
    return repos

def extract_git_remote_slug(repo_dir: Path) -> str | None:
    """Obtém o slug `owner/repo` a partir do remote `origin` de um diretório git.

    Args:
        repo_dir: Diretório contendo `.git`.

    Returns:
        Slug `owner/repo` ou None.
    """
    if not (repo_dir.is_dir() and (repo_dir / ".git").is_dir()):
        return None
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:  # noqa: BLE001
        return None

    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    raw_url = proc.stdout.strip()
    repo_str = raw_url.removesuffix(".git").split(":")[-1]
    cleaned_repo = repo_str.split("github.com/")[-1].strip("/")
    return cleaned_repo if "/" in cleaned_repo else None

def discover_candidate_repositories(
    workspace_root: Path = Path("."),
) -> list[str]:
    """Descobre repositórios GitHub candidatos no workspace e no manifesto.

    Args:
        workspace_root: Diretório raiz para busca.

    Returns:
        Lista de strings no formato 'owner/repo'.
    """
    candidates = collect_manifest_repos(workspace_root)
    if not workspace_root.is_dir():
        return candidates

    for child in workspace_root.iterdir():
        slug = extract_git_remote_slug(child)
        if not slug or slug in candidates:
            continue
        candidates.append(slug)

    return candidates

def parse_bug_issue_prompts_line(stripped: str) -> list[str] | None:
    """Extrai a lista de prompts governados de uma linha de metadado de Issue.

    Args:
        stripped: Linha do Markdown sem espaços nas bordas.

    Returns:
        Lista de nomes de prompts ou None se a linha não for de prompts.
    """
    prefixes = (
        "- **Prompts Afetados:**",
        "- **Prompts Governados:**",
        "- **Prompts:**",
    )
    for pfx in prefixes:
        if stripped.startswith(pfx):
            raw_prompts = stripped[len(pfx) :].strip()
            return [
                p.strip().strip("`")
                for p in raw_prompts.split(",")
                if p.strip().strip("`")
            ]
    return None

def apply_bug_issue_topology_metadata(plan: BugPlan, stripped: str) -> bool:
    """Extrai metadados de onda topológica e dependências de uma linha de Issue.

    Args:
        plan: Instância mutável de BugPlan.
        stripped: Linha do Markdown sem espaços nas bordas.

    Returns:
        True se a linha continha metadados de topologia, False caso contrário.
    """
    if stripped.startswith("- **Onda Topológica:**"):
        raw_wave = stripped[len("- **Onda Topológica:**") :].replace("`", "").strip()
        digits = re.findall(r"\d+", raw_wave)
        if digits:
            plan.wave = int(digits[0])
        return True

    if stripped.startswith("- **Depende de:**"):
        raw_deps = stripped[len("- **Depende de:**") :].strip()
        plan.depends_on = [
            d.strip().strip("`") for d in raw_deps.split(",") if d.strip().strip("`")
        ]
        return True

    return False

def apply_bug_issue_metadata_line(plan: BugPlan, stripped: str) -> None:
    """Atualiza o `BugPlan` com base em uma linha de metadado chave-valor.

    Args:
        plan: Instância mutável de `BugPlan`.
        stripped: Linha do Markdown sem espaços nas bordas.
    """
    prompts = parse_bug_issue_prompts_line(stripped)
    if prompts is not None:
        plan.prompts = prompts
        return

    if apply_bug_issue_topology_metadata(plan, stripped):
        return

    simple_prefix_map: list[tuple[str, str, bool]] = [
        ("- **Comportamento Observado:**", "observed_behavior", False),
        ("- **Comportamento Esperado:**", "expected_behavior", False),
        ("- **Spoke Afetado:**", "affected_spoke", True),
        ("- **Spoke Originário:**", "origin_spoke", True),
        ("- **Business Capability:**", "affected_capability", True),
        ("- **Runtime Contract:**", "runtime_contract", True),
        ("- **Especificação Vinculada:**", "linked_spec", True),
        ("- **Arquivo Alvo:**", "test_file_path", True),
        ("- **Nome da Função de Teste:**", "test_function_name", True),
    ]
    for prefix, attr_name, strip_backticks in simple_prefix_map:
        if not stripped.startswith(prefix):
            continue
        val = stripped[len(prefix) :]
        if strip_backticks:
            val = val.replace("`", "")
        setattr(plan, attr_name, val.strip())
        return

    if '"""Business Rule:' in stripped:
        plan.business_rule = (
            stripped.replace('"""Business Rule:', "").replace('"""', "").strip()
        )
    elif stripped.startswith('> **Prompt Original:** "'):
        plan.intake_prompt = stripped.replace('> **Prompt Original:** "', "").rstrip(
            '"'
        )

def process_bug_issue_section_line(
    line: str,
    stripped: str,
    plan: BugPlan,
    in_summary: bool,
    in_log: bool,
    summary_lines: list[str],
    log_lines: list[str],
) -> tuple[bool, bool, bool]:
    """Processa cabeçalhos, seção de sumário e bloco de log JSON de uma Issue.

    Args:
        line: Linha original da Issue.
        stripped: Linha sem espaços nas bordas.
        plan: Instância mutável de `BugPlan`.
        in_summary: Estado atual de leitura do sumário.
        in_log: Estado atual de leitura do bloco JSON de log.
        summary_lines: Lista acumuladora de linhas do sumário.
        log_lines: Lista acumuladora de linhas de log.

    Returns:
        Tupla `(handled, new_in_summary, new_in_log)`.
    """
    if stripped.startswith("# ") and not stripped.startswith("## "):
        plan.title = stripped[2:].strip()
        return True, in_summary, in_log
    if stripped == "## 📋 Sumário Executivo do Defeito":
        return True, True, in_log
    if in_summary:
        if stripped.startswith(("## ", "<!--")):
            plan.summary = " ".join(summary_lines).strip()
            in_summary = False
        elif stripped:
            summary_lines.append(stripped)
            return True, in_summary, in_log

    if stripped == "```json":
        return True, in_summary, True
    if stripped == "```" and in_log:
        plan.selected_cloud_log = "\n".join(log_lines)
        return True, in_summary, False
    if in_log:
        log_lines.append(line)
        return True, in_summary, in_log

    return False, in_summary, in_log

def parse_bug_issue_markdown(markdown_content: str) -> BugPlan:
    """Extrai os dados de um BugPlan a partir do Markdown de uma Issue do GitHub.

    Args:
        markdown_content: Conteúdo em Markdown da Issue.

    Returns:
        Instância reconstituída de BugPlan.
    """
    plan = BugPlan(
        title="",
        summary="",
        observed_behavior="",
        expected_behavior="",
        affected_spoke="",
        affected_capability="",
        runtime_contract="",
    )
    in_log = False
    in_summary = False
    log_lines: list[str] = []
    summary_lines: list[str] = []

    for line in markdown_content.splitlines():
        stripped = line.strip()
        handled, in_summary, in_log = process_bug_issue_section_line(
            line, stripped, plan, in_summary, in_log, summary_lines, log_lines
        )
        if not handled:
            apply_bug_issue_metadata_line(plan, stripped)

    if in_summary and summary_lines:
        plan.summary = " ".join(summary_lines).strip()

    if not plan.origin_spoke and plan.affected_spoke:
        plan.origin_spoke = plan.affected_spoke

    return plan

def fetch_github_issue_bug_plan(
    clean_id: str,
    repo: str | None = None,
) -> BugPlan | None:
    """Consulta o corpo de uma Issue no GitHub via `gh` e converte em `BugPlan`.

    Args:
        clean_id: Identificador numérico da Issue (sem `#`).
        repo: Slug opcional `owner/repo`.

    Returns:
        Instância de `BugPlan` se localizada, senão None.
    """
    gh_cmd = ["gh", "issue", "view", clean_id]
    if repo:
        gh_cmd.extend(["--repo", repo])
    gh_cmd.extend(["--json", "body", "-q", ".body"])

    proc = subprocess.run(gh_cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        plan = parse_bug_issue_markdown(proc.stdout)
        plan.issue_id = int(clean_id)
        if repo and (not plan.affected_spoke or plan.affected_spoke == "unknown"):
            plan.affected_spoke = repo.split("/")[-1]
        return plan
    return None

def resolve_bug_plan_by_issue_id(
    clean_id: str,
    workspace_root: Path,
    repo: str | None,
) -> BugPlan | None:
    """Busca um `BugPlan` por ID numérico de Issue no repo alvo, local ou candidatos.

    Args:
        clean_id: ID numérico da Issue.
        workspace_root: Raiz do workspace.
        repo: Repositório explícito opcional.

    Returns:
        Instância de `BugPlan` se encontrada, senão None.
    """
    if repo:
        plan = fetch_github_issue_bug_plan(clean_id, repo)
        if plan is not None:
            return plan

    local_plan = fetch_github_issue_bug_plan(clean_id, None)
    if local_plan is not None:
        return local_plan

    for cand_repo in discover_candidate_repositories(workspace_root):
        cand_plan = fetch_github_issue_bug_plan(clean_id, cand_repo)
        if cand_plan is not None:
            return cand_plan
    return None

def find_latest_bug_spec_file(workspace_root: Path) -> Path | None:
    """Busca o arquivo Markdown mais recente de bug em `specs/bugs/`.

    Args:
        workspace_root: Raiz do workspace.

    Returns:
        Path do arquivo encontrado ou None.
    """
    specs_bugs_dir = workspace_root / "specs" / "bugs"
    if not specs_bugs_dir.is_dir():
        return None
    for candidate in sorted(specs_bugs_dir.glob("*.md"), reverse=True):
        content = candidate.read_text(encoding="utf-8")
        if "<!-- flywheel:bug-plan:v1 -->" in content:
            return candidate
    return None

def load_bug_plan_target(
    target: str | Path | None = None,
    workspace_root: Path = Path("."),
    repo: str | None = None,
) -> tuple[BugPlan, Path | None]:
    """Carrega a especificação do defeito a partir de arquivo, issue ou padrão local.

    Args:
        target: Caminho para arquivo Markdown de bug, ID de issue ou None.
        workspace_root: Raiz do workspace para busca de arquivos padrão.
        repo: Identificador opcional do repositório remoto (ex: owner/repo).

    Returns:
        Tupla contendo a instância de BugPlan e o caminho do arquivo (se local).

    Raises:
        FileNotFoundError: Caso nenhum plano de defeito seja localizado.
    """
    if target:
        target_str = str(target).strip()
        candidate_path = Path(target_str)
        if candidate_path.is_file():
            return parse_bug_issue_markdown(
                candidate_path.read_text(encoding="utf-8")
            ), candidate_path

        clean_id = target_str.lstrip("#")
        if clean_id.isdigit():
            issue_plan = resolve_bug_plan_by_issue_id(clean_id, workspace_root, repo)
            if issue_plan is not None:
                return issue_plan, None

    for fallback_path in (workspace_root / "bug_issue.md", Path("/tmp/bug_plan.md")):
        if fallback_path.is_file():
            return parse_bug_issue_markdown(
                fallback_path.read_text(encoding="utf-8")
            ), fallback_path

    latest_spec = find_latest_bug_spec_file(workspace_root)
    if latest_spec is not None:
        return parse_bug_issue_markdown(
            latest_spec.read_text(encoding="utf-8")
        ), latest_spec

    raise FileNotFoundError(
        "Nenhum plano de defeito encontrado. Execute "
        "'harness bug plan \"<relato>\"' primeiro."
    )
