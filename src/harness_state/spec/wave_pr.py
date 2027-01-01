"""Automação determinística de branch Git e Pull Request por onda de execução."""

import json
import logging
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from harness_state.models import ChangeProposal, ExecutionWave
from harness_state.spec.lifecycle import COMPLETED_WAVE_STATES

PROTECTED_BRANCHES: frozenset[str] = frozenset({"main", "master"})
DEFAULT_CMD_TIMEOUT_SECONDS: int = 60
GITHUB_ISSUE_URL_REPO_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/"
    r"([^/\s]+/[^/\s]+?)(?:\.git)?/issues/\d+(?:[/?#]|$)"
)


def is_git_repository(spoke_dir: Path) -> bool:
    """Verifica se o diretório informado contém um repositório Git local.

    Args:
        spoke_dir: Caminho do diretório do repositório spoke.

    Returns:
        ``True`` quando ``.git`` existir em ``spoke_dir``; caso contrário ``False``.
    """
    return (spoke_dir / ".git").exists()


def run_git_command(
    spoke_dir: Path,
    args: list[str],
    timeout: int = DEFAULT_CMD_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """Executa um comando Git no diretório do repositório spoke.

    Args:
        spoke_dir: Diretório de trabalho do repositório spoke.
        args: Argumentos passados ao executável ``git``.
        timeout: Tempo limite em segundos para o comando.

    Returns:
        Objeto ``CompletedProcess`` com ``stdout`` e ``stderr`` em texto.
    """
    return subprocess.run(
        ["git", *args],
        cwd=spoke_dir,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def format_command_error(proc: subprocess.CompletedProcess[str], fallback: str) -> str:
    """Formata a mensagem de erro de um subprocesso priorizando ``stderr``.

    Args:
        proc: Resultado do subprocesso finalizado com erro.
        fallback: Mensagem base usada quando ``stderr`` e ``stdout`` estiverem vazios.

    Returns:
        Texto descritivo da falha.
    """
    return (
        proc.stderr.strip()
        or proc.stdout.strip()
        or f"{fallback} ({proc.returncode})"
    )


def resolve_new_branch_base_ref(spoke_dir: Path) -> str:
    """Resolve a referência remota base para criar uma nova branch de onda.

    Preserva a working tree quando houver alterações locais e realiza
    ``git fetch origin`` antes de consultar referências remotas. Falhas no
    fetch são não-fatais para permitir operação offline ou sem remote acessível.

    Args:
        spoke_dir: Caminho do repositório local do spoke.

    Returns:
        Referência remota verificada (ex.: ``origin/main``) ou string vazia
        para fallback seguro em ``HEAD``.
    """
    status_proc = run_git_command(spoke_dir, ["status", "--porcelain"])
    if status_proc.returncode != 0 or status_proc.stdout.strip():
        return ""

    remote_proc = run_git_command(spoke_dir, ["remote", "get-url", "origin"])
    if remote_proc.returncode != 0:
        return ""

    # Business Rule: fetch failure or timeout is non-fatal (offline fallback).
    try:
        run_git_command(spoke_dir, ["fetch", "origin"])
    except subprocess.TimeoutExpired as exc:
        logging.getLogger(__name__).warning(
            "git fetch origin timed out in %s (%s); using cached refs.",
            spoke_dir,
            exc.timeout,
        )

    candidates = [
        ref
        for ref in resolve_base_ref_candidates(spoke_dir)
        if ref not in PROTECTED_BRANCHES
    ]
    for ref in candidates:
        verify_proc = run_git_command(
            spoke_dir,
            ["rev-parse", "--verify", "--quiet", ref],
        )
        if verify_proc.returncode == 0:
            return ref
    return ""


def ensure_wave_branch(spoke_dir: Path, branch: str) -> tuple[bool, str]:
    """Garante que o repositório spoke esteja na branch dedicada da onda.

    Args:
        spoke_dir: Caminho do repositório local do spoke.
        branch: Nome da branch da onda a preparar.

    Returns:
        Tupla ``(ok, error)`` indicando sucesso ou motivo explícito da falha.
    """
    if not branch.strip():
        return False, "Nome de branch inválido."
    if not is_git_repository(spoke_dir):
        return False, f"Diretório não é um repositório git: {spoke_dir}"

    try:
        head_proc = run_git_command(spoke_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        if head_proc.returncode == 0 and head_proc.stdout.strip() == branch:
            return True, ""

        ref_proc = run_git_command(
            spoke_dir,
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        )
        if ref_proc.returncode == 0:
            checkout_args = ["checkout", branch]
        else:
            base_ref = resolve_new_branch_base_ref(spoke_dir)
            checkout_args = (
                ["checkout", "-b", branch, "--no-track", base_ref]
                if base_ref
                else ["checkout", "-b", branch]
            )
        checkout_proc = run_git_command(spoke_dir, checkout_args)
        if checkout_proc.returncode != 0:
            return False, format_command_error(checkout_proc, "git checkout failed")
        return True, ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def normalize_issue_ref(issue_ref: str | None) -> str:
    """Normaliza uma referência de Issue do GitHub para o corpo do PR.

    Args:
        issue_ref: Referência bruta da Issue (ex.: ``"120"``, ``"#120"`` ou repo#num).

    Returns:
        Referência normalizada ou string vazia quando ausente.
    """
    if issue_ref is None:
        return ""
    stripped = issue_ref.strip()
    if not stripped:
        return ""
    if stripped.isdigit():
        return f"#{stripped}"
    return stripped


def is_final_execution_wave(
    proposal: ChangeProposal,
    wave: ExecutionWave,
) -> bool:
    """Verifica se a onda atual é a última onda pendente da proposta.

    Args:
        proposal: Proposta de mudança contendo todas as ondas de execução.
        wave: Onda sendo publicada no Pull Request atual.

    Returns:
        ``True`` quando ``wave`` pertence à proposta e todas as demais ondas
        estiverem em estado concluído.
    """
    if not any(item.wave == wave.wave for item in proposal.execution_waves):
        return False
    return all(
        item.status.upper() in COMPLETED_WAVE_STATES
        for item in proposal.execution_waves
        if item.wave != wave.wave
    )


def extract_repo_slug_from_issue_url(issue_url: str) -> str:
    """Extrai o slug ``owner/repo`` de uma URL de Issue do GitHub.

    Args:
        issue_url: URL completa da Issue no GitHub.

    Returns:
        Slug ``owner/repo`` extraído ou string vazia quando inválida.
    """
    match = GITHUB_ISSUE_URL_REPO_RE.search(issue_url.strip())
    return match.group(1) if match else ""


def resolve_wave_issue_reference(
    proposal: ChangeProposal,
    tracking_issue: int | None = None,
    tracking_issue_url: str = "",
    hub_repo: str | None = None,
) -> str:
    """Resolve a referência de Issue (preferencialmente cross-repo) para o PR.

    Args:
        proposal: Proposta de mudança associada à onda.
        tracking_issue: Número opcional da Issue de rastreamento no hub.
        tracking_issue_url: URL opcional da Issue de rastreamento no hub.
        hub_repo: Slug ``owner/repo`` opcional do repositório Spec Hub.

    Returns:
        Referência formatada (ex.: ``owner/repo#120``, ``#120``) ou string vazia.
    """
    cleaned_hub = (hub_repo or "").strip().rstrip("/").removesuffix(".git")
    repo_slug = extract_repo_slug_from_issue_url(tracking_issue_url) or cleaned_hub
    normalized = normalize_issue_ref(proposal.issue_ref)
    if normalized:
        if "/" in normalized:
            return normalized
        if normalized.startswith("#") and repo_slug:
            return f"{repo_slug}{normalized}"
        return normalized
    if tracking_issue is not None and tracking_issue > 0:
        return f"{repo_slug}#{tracking_issue}" if repo_slug else f"#{tracking_issue}"
    return ""


def build_wave_commit_message(proposal: ChangeProposal, wave: ExecutionWave) -> str:
    """Constrói mensagem de commit convencional para uma onda de execução.

    Args:
        proposal: Proposta de mudança associada à onda.
        wave: Definição da onda executada.

    Returns:
        Mensagem de commit no padrão ``<tipo>(<escopo>): implement <id> wave <n>``.
    """
    prefix = "fix" if proposal.change_type.lower() == "bug" else "feat"
    scope = wave.capability.strip() or "change"
    return f"{prefix}({scope}): implement {proposal.change_id} wave {wave.wave}"


def build_wave_pr_body(
    proposal: ChangeProposal,
    wave: ExecutionWave,
    branch: str,
    *,
    is_final_wave: bool = False,
    issue_ref_override: str | None = None,
) -> str:
    """Monta o corpo estruturado do Pull Request da onda.

    Args:
        proposal: Proposta de mudança associada à onda.
        wave: Definição da onda executada.
        branch: Nome da branch head do Pull Request.
        is_final_wave: Quando ``True``, usa palavra-chave de fechamento da Issue.
        issue_ref_override: Referência de Issue pré-resolvida que substitui
            ``proposal.issue_ref`` quando fornecida.

    Returns:
        Markdown estruturado com metadados, requisitos e referência à Issue.
    """
    lines = [
        f"## {proposal.change_id} — Wave {wave.wave}",
        "",
        f"- **Change ID:** `{proposal.change_id}`",
        f"- **Wave:** `{wave.wave}`",
        f"- **Capability:** `{wave.capability}`",
        f"- **Repo:** `{wave.repo}`",
        f"- **Branch:** `{branch}`",
    ]
    if wave.requirements:
        reqs = ", ".join(f"`{req}`" for req in wave.requirements)
        lines.append(f"- **Requirements:** {reqs}")
    resolved_ref = (
        issue_ref_override
        if issue_ref_override is not None
        else normalize_issue_ref(proposal.issue_ref)
    )
    if resolved_ref:
        if is_final_wave:
            keyword = "Fixes" if proposal.change_type.lower() == "bug" else "Closes"
        else:
            keyword = "Refs"
        lines.extend(["", f"{keyword} {resolved_ref}"])
    return "\n".join(lines)


def find_open_wave_pr_url(
    spoke_dir: Path,
    branch: str,
    cmd_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, str]:
    """Consulta se já existe Pull Request aberto para a branch da onda.

    Args:
        spoke_dir: Diretório do repositório spoke.
        branch: Nome da branch head pesquisada.
        cmd_runner: Executor compatível com ``subprocess.run``.

    Returns:
        Tupla ``(url, error)``. Retorna ``("", "")`` quando não há PR aberto,
        ``(url, "")`` quando encontrado e ``("", erro)`` em caso de falha.
    """
    try:
        proc = cmd_runner(
            [
                "gh",
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "open",
                "--json",
                "url",
                "--limit",
                "1",
            ],
            cwd=spoke_dir,
            capture_output=True,
            text=True,
            check=False,
            timeout=DEFAULT_CMD_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            return "", format_command_error(proc, "gh pr list failed")
        items = json.loads(proc.stdout or "[]")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return str(items[0].get("url") or "").strip(), ""
        return "", ""
    except json.JSONDecodeError as exc:
        return "", f"Saída JSON inválida de gh pr list: {exc}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", str(exc)


def resolve_base_ref_candidates(spoke_dir: Path) -> list[str]:
    """Retorna referências base candidatas priorizando ``origin/HEAD``.

    Args:
        spoke_dir: Diretório do repositório spoke.

    Returns:
        Lista ordenada de refs base candidatas para comparação com ``HEAD``.
    """
    candidates: list[str] = []
    sym_proc = run_git_command(
        spoke_dir,
        ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
    )
    if sym_proc.returncode == 0:
        origin_head = sym_proc.stdout.strip()
        if origin_head:
            candidates.append(origin_head)
    for fallback_ref in ("origin/main", "main", "origin/master", "master"):
        if fallback_ref not in candidates:
            candidates.append(fallback_ref)
    return candidates


def has_ahead_commits(spoke_dir: Path) -> bool:
    """Verifica se ``HEAD`` possui commits além da branch base do repositório.

    Args:
        spoke_dir: Diretório do repositório spoke.

    Returns:
        ``True`` se houver pelo menos um commit à frente da referência base.
    """
    for base_ref in resolve_base_ref_candidates(spoke_dir):
        proc = run_git_command(spoke_dir, ["rev-list", "--count", f"{base_ref}..HEAD"])
        if proc.returncode == 0:
            raw_count = proc.stdout.strip()
            return raw_count.isdigit() and int(raw_count) > 0
    return False


def extract_pr_url(stdout: str) -> str:
    """Extrai a última URL HTTP(S) presente na saída de ``gh pr create``.

    Args:
        stdout: Saída padrão produzida pelo comando ``gh pr create``.

    Returns:
        URL extraída ou string vazia quando nenhuma URL for encontrada.
    """
    found = ""
    for line in stdout.splitlines():
        for token in line.strip().split():
            if token.startswith(("https://", "http://")):
                found = token.rstrip(".,);]")
    return found


def commit_wave_changes(spoke_dir: Path, commit_msg: str) -> tuple[bool, str]:
    """Commita alterações pendentes da onda ou confirma commits locais já existentes.

    Args:
        spoke_dir: Diretório do repositório spoke.
        commit_msg: Mensagem usada ao criar o commit de alterações pendentes.

    Returns:
        Tupla ``(ok, error)`` indicando sucesso ou ausência/erro de alterações.
    """
    status_proc = run_git_command(spoke_dir, ["status", "--porcelain"])
    if status_proc.returncode != 0:
        return False, format_command_error(status_proc, "git status failed")
    if not status_proc.stdout.strip():
        if has_ahead_commits(spoke_dir):
            return True, ""
        return False, "Nenhuma alteração ou commit pendente para publicar PR."

    add_proc = run_git_command(spoke_dir, ["add", "-A"])
    if add_proc.returncode != 0:
        return False, format_command_error(add_proc, "git add failed")

    commit_proc = run_git_command(spoke_dir, ["commit", "-m", commit_msg])
    if commit_proc.returncode != 0:
        return False, format_command_error(commit_proc, "git commit failed")
    return True, ""


def create_wave_pr(
    spoke_dir: Path,
    branch: str,
    title: str,
    body: str,
    cmd_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, str]:
    """Reutiliza um PR aberto existente ou cria um novo via ``gh pr create``.

    Args:
        spoke_dir: Diretório do repositório spoke.
        branch: Nome da branch head enviada ao remoto.
        title: Título do Pull Request.
        body: Corpo Markdown do Pull Request.
        cmd_runner: Executor compatível com ``subprocess.run``.

    Returns:
        Tupla ``(pr_url, error)``.
    """
    existing_url, lookup_err = find_open_wave_pr_url(
        spoke_dir,
        branch,
        cmd_runner=cmd_runner,
    )
    if lookup_err:
        return "", lookup_err
    if existing_url:
        return existing_url, ""

    create_proc = cmd_runner(
        [
            "gh",
            "pr",
            "create",
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ],
        cwd=spoke_dir,
        capture_output=True,
        text=True,
        check=False,
        timeout=DEFAULT_CMD_TIMEOUT_SECONDS,
    )
    if create_proc.returncode != 0:
        return "", format_command_error(create_proc, "gh pr create failed")

    pr_url = extract_pr_url(create_proc.stdout)
    if not pr_url:
        return "", "gh pr create não retornou URL do Pull Request."
    return pr_url, ""


def validate_publish_branch(spoke_dir: Path, branch: str) -> tuple[str, str]:
    """Valida a branch atual e a branch alvo antes de publicar o PR da onda.

    Args:
        spoke_dir: Diretório do repositório spoke.
        branch: Nome da branch alvo informada pelo chamador.

    Returns:
        Tupla ``(branch_to_publish, error)``. Em caso de bloqueio, branch é vazia.
    """
    head_proc = run_git_command(spoke_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
    if head_proc.returncode != 0:
        return "", format_command_error(head_proc, "git rev-parse failed")

    current_branch = head_proc.stdout.strip()
    if current_branch in PROTECTED_BRANCHES:
        return (
            "",
            f"Recusado publicar PR a partir da branch protegida '{current_branch}'.",
        )

    branch_to_publish = branch.strip() or current_branch
    if branch_to_publish in PROTECTED_BRANCHES:
        return (
            "",
            f"Recusado publicar PR para a branch protegida '{branch_to_publish}'.",
        )
    if branch_to_publish != current_branch:
        msg = (
            f"Branch alvo '{branch_to_publish}' diverge da branch atual "
            f"'{current_branch}'."
        )
        return "", msg
    return branch_to_publish, ""


def publish_wave_pr(
    spoke_dir: Path,
    proposal: ChangeProposal,
    wave: ExecutionWave,
    branch: str,
    cmd_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    is_final_wave: bool | None = None,
    tracking_issue: int | None = None,
    tracking_issue_url: str = "",
    hub_repo: str | None = None,
) -> tuple[str, str]:
    """Commita, envia ao remoto e abre (ou reutiliza) o Pull Request da onda.

    Args:
        spoke_dir: Diretório do repositório spoke.
        proposal: Proposta de mudança associada à onda.
        wave: Definição da onda executada.
        branch: Nome da branch alvo da onda.
        cmd_runner: Executor compatível com ``subprocess.run`` usado para ``gh``.
        is_final_wave: Override opcional indicando se esta é a última onda.
        tracking_issue: Número opcional da Issue de rastreamento no Spec Hub.
        tracking_issue_url: URL opcional da Issue de rastreamento no Spec Hub.
        hub_repo: Slug ``owner/repo`` opcional do Spec Hub.

    Returns:
        Tupla ``(pr_url, error)``. Em caso de bloqueio ou falha, ``pr_url`` é vazio.
    """
    if not is_git_repository(spoke_dir):
        return "", f"Diretório não é um repositório git: {spoke_dir}"

    try:
        branch_to_publish, branch_err = validate_publish_branch(spoke_dir, branch)
        if branch_err:
            return "", branch_err

        commit_msg = build_wave_commit_message(proposal, wave)
        commit_ok, commit_err = commit_wave_changes(spoke_dir, commit_msg)
        if not commit_ok:
            return "", commit_err

        push_proc = run_git_command(
            spoke_dir,
            ["push", "-u", "origin", branch_to_publish],
        )
        if push_proc.returncode != 0:
            return "", format_command_error(push_proc, "git push failed")

        final_wave = (
            is_final_execution_wave(proposal, wave)
            if is_final_wave is None
            else is_final_wave
        )
        resolved_ref = resolve_wave_issue_reference(
            proposal,
            tracking_issue=tracking_issue,
            tracking_issue_url=tracking_issue_url,
            hub_repo=hub_repo,
        )
        pr_body = build_wave_pr_body(
            proposal,
            wave,
            branch_to_publish,
            is_final_wave=final_wave,
            issue_ref_override=resolved_ref,
        )
        return create_wave_pr(
            spoke_dir,
            branch_to_publish,
            commit_msg,
            pr_body,
            cmd_runner=cmd_runner,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", str(exc)
