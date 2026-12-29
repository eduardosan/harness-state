"""Operações Git de merge, validação de diff e publicação de branches no Spec Hub."""

import logging
import subprocess
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path

from harness_state.spec.lifecycle import extract_yaml_frontmatter

logger = logging.getLogger(__name__)

__all__ = [
    "MergeOutcome",
    "abort_pending_git_merge",
    "hub_unmerged_branches",
    "merge_and_publish_hub_branches",
    "merge_completed_hub_branches",
    "merge_hub_branch",
    "push_merged_hub_branch",
    "run_git",
    "sync_hub_with_origin",
    "validate_branch_diff",
]


@dataclass
class MergeOutcome:
    """Resultado do auto-merge seguro de branches de fatias no fechamento (SPEC-004 B2).

    Attributes:
        merged: Branches efetivamente mergeadas em main.
        skipped: Branches pendentes deixadas intactas (aborto global).
        warnings: Falhas de sincronização com origin (push/pull) reportadas
            sem abortar o merge local.
        aborted_reason: Motivo do aborto (vazio quando não há aborto).
    """

    merged: list[str] = dataclass_field(default_factory=list)
    skipped: list[str] = dataclass_field(default_factory=list)
    warnings: list[str] = dataclass_field(default_factory=list)
    aborted_reason: str = ""

def abort_pending_git_merge(hub_dir: Path) -> None:
    """Desfaz um merge em conflito pendente no hub, restaurando main limpa.

    Rollback transacional do merge abortado (não é mascaramento): o estado
    local volta ao ponto pré-merge, sem MERGE_HEAD pendente, para que o
    próximo re-run funcione.

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
    """
    subprocess.run(
        ["git", "merge", "--abort"],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )

def hub_unmerged_branches(hub_dir: Path, spec_id: str) -> list[str]:
    """Lista branches do hub contendo o spec_id e ainda não mergeadas em main.

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
        spec_id: Identificador da spec mestre (ex: SPEC-004).

    Returns:
        Lista de nomes de branches pendentes (merge-base com main ≠ ancestral).
    """
    listing = run_git(hub_dir, ["branch", "--format", "%(refname:short)"], check=False)
    needle = spec_id.lower()
    branches = [
        line.strip()
        for line in listing.splitlines()
        if line.strip() and needle in line.strip().lower()
    ]
    pending: list[str] = []
    for branch in branches:
        proc_ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", branch, "main"],
            cwd=hub_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc_ancestor.returncode != 0:
            pending.append(branch)
    return pending

def merge_and_publish_hub_branches(
    hub_dir: Path, branches: list[str], spec_id: str, outcome: MergeOutcome
) -> str:
    """Mergeia as branches validadas em main, publica e apaga as branches.

    Rollback transacional por branch: em falha de merge, desfaz o merge
    pendente (`git merge --abort`), preserva as merges concluídas no
    `outcome` e reporta o resto como skipped.

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
        branches: Branches validadas, na ordem de merge.
        spec_id: Identificador da spec mestre (mensagem de merge commit).
        outcome: Outcome acumulado do auto-merge.

    Returns:
        Vazio quando tudo mergeia; motivo do aborto em caso contrário.
    """
    merged: list[str] = []
    for branch in branches:
        reason = merge_hub_branch(hub_dir, branch, spec_id)
        if reason:
            abort_pending_git_merge(hub_dir)
            outcome.merged = merged
            outcome.skipped = [b for b in branches if b not in merged]
            return reason
        merged.append(branch)
        outcome.merged = list(merged)

    for branch in outcome.merged:
        push_ok, warning = push_merged_hub_branch(hub_dir, branch)
        if warning:
            outcome.warnings.append(warning)
        if push_ok:
            run_git(hub_dir, ["branch", "-D", branch], check=False)
    return ""

def merge_completed_hub_branches(spec_id: str, hub_dir: Path) -> MergeOutcome:
    """Executa o auto-merge seguro das branches de fatias do spec no hub (SPEC-004 B2).

    Lista branches contendo o spec_id ainda não mergeadas em main; valida o
    diff de todas ANTES de qualquer merge (aborto global sem tocar o estado
    local); mescla cada branch válida, empurra main quando houver origin e
    apaga as branches (local e remota). Sem branches pendentes → no-op.

    Args:
        spec_id: Identificador da spec mestre (ex: SPEC-004).
        hub_dir: Diretório raiz do repositório do spec-hub.

    Returns:
        MergeOutcome com o resultado da operação.
    """
    outcome = MergeOutcome()
    branches = hub_unmerged_branches(hub_dir, spec_id)
    if not branches:
        return outcome

    for branch in branches:
        reason = validate_branch_diff(hub_dir, branch)
        if reason:
            outcome.skipped = list(branches)
            outcome.aborted_reason = reason
            return outcome

    run_git(hub_dir, ["checkout", "main"])
    sync_warning = sync_hub_with_origin(hub_dir)
    if sync_warning:
        outcome.warnings.append(sync_warning)
    abort_reason = merge_and_publish_hub_branches(hub_dir, branches, spec_id, outcome)
    if abort_reason:
        outcome.aborted_reason = abort_reason
    return outcome

def merge_hub_branch(hub_dir: Path, branch: str, spec_id: str) -> str:
    """Mescla uma branch validada em main (ff-only, fallback merge commit).

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
        branch: Nome da branch de fatia já validada.
        spec_id: Identificador da spec mestre (usado na mensagem de merge).

    Returns:
        Vazio quando o merge acontece; caso contrário, motivo do aborto.
    """
    proc_ff = subprocess.run(
        ["git", "merge", "--ff-only", branch],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_ff.returncode == 0:
        return ""
    proc_noff = subprocess.run(
        ["git", "merge", "--no-ff", "-m", f"merge(spec): fatias de {spec_id}", branch],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_noff.returncode != 0:
        return (
            f"merge de {branch} em main falhou (conflito?): "
            f"{proc_noff.stderr.strip()} — revisão manual necessária."
        )
    return ""

def push_merged_hub_branch(hub_dir: Path, branch: str) -> tuple[bool, str]:
    """Empurra main para origin e apaga a branch remota; falha é reportada.

    Nunca apaga a branch (nem local, nem remota) quando o push de main
    falha: as fatias precisam sobreviver em algum ref remoto (anti perda
    de dados no SSOT).

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
        branch: Branch já mergeada localmente em main.

    Returns:
        Tupla `(push_ok, warning)` — warning descreve a falha de sync.
    """
    has_origin = (
        subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=hub_dir,
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    if not has_origin:
        return True, ""
    proc_push = subprocess.run(
        ["git", "push", "origin", "main"],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_push.returncode != 0:
        error_details = proc_push.stderr.strip() or proc_push.stdout.strip()
        return (
            False,
            (
                f"push de main para origin falhou ({error_details}) — "
                f"branch {branch} preservada localmente e remotamente."
            ),
        )
    subprocess.run(
        ["git", "push", "origin", "--delete", branch],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return True, ""

def run_git(repo_dir: Path, args: list[str], check: bool = True) -> str:
    """Executa um comando git no diretório informado.

    Args:
        repo_dir: Diretório raiz do repositório.
        args: Argumentos do comando git (sem o binário).
        check: Se True, lança RuntimeError em código de saída ≠ 0.

    Returns:
        Saída padrão do comando, stripada.
    """
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} falhou: {proc.stderr.strip()}")
    return proc.stdout.strip()

def sync_hub_with_origin(hub_dir: Path) -> str:
    """Sincroniza main local com origin antes dos merges (SPEC-004 review).

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.

    Returns:
        Vazio quando sincronizado (ou sem origin); motivo (warning) em
        falha de pull/divergência.
    """
    has_origin = (
        subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=hub_dir,
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    if not has_origin:
        return ""
    proc_pull = subprocess.run(
        ["git", "pull", "--ff-only", "origin", "main"],
        cwd=hub_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_pull.returncode != 0:
        return (
            f"pull --ff-only de origin/main falhou "
            f"({proc_pull.stderr.strip() or proc_pull.stdout.strip()}) — "
            "merge local prossegue; sincronize com origin manualmente."
        )
    return ""

def validate_branch_diff(hub_dir: Path, branch: str) -> str:
    """Valida o diff de uma branch de fatia contra main (regras do B2).

    Somente arquivos `specs/SPEC-*.md` com `task_id` no frontmatter podem
    mudar; a mestre (frontmatter sem `task_id`) e arquivos fora de `specs/`
    abortam o auto-merge.

    Args:
        hub_dir: Diretório raiz do repositório do spec-hub.
        branch: Nome da branch de fatia.

    Returns:
        Vazio quando a branch é válida; caso contrário, motivo do aborto.
    """
    listing = run_git(hub_dir, ["diff", "--name-only", f"main..{branch}"])
    files = [line.strip() for line in listing.splitlines() if line.strip()]
    for file_path in files:
        if not file_path.startswith("specs/"):
            return (
                f"branch {branch} altera arquivo fora de specs/ ({file_path}) "
                "— auto-merge abortado, revisão manual necessária."
            )
        proc_show = subprocess.run(
            ["git", "show", f"{branch}:{file_path}"],
            cwd=hub_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc_show.returncode != 0:
            return (
                f"branch {branch} remove o arquivo ({file_path}) "
                "— auto-merge abortado, revisão manual necessária."
            )
        frontmatter, _ = extract_yaml_frontmatter(proc_show.stdout)
        if not str(frontmatter.get("task_id") or ""):
            return (
                f"branch {branch} altera a mestre ({file_path}) — arquivo sem "
                "task_id; auto-merge abortado, revisão manual necessária."
            )
    return ""
