"""Issues de rastreamento no GitHub para Specs (`SPEC-XXX`), Changes e Bugs."""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness_state.spec.proposals import (
    extract_yaml_frontmatter,
    render_markdown_with_frontmatter,
)

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]

GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
ISSUE_URL_NUM_RE = re.compile(r"/issues/(\d+)")
ARTIFACT_ID_RE = re.compile(r"\b((?:SPEC|CHG|BUG|ISSUE)-\d+)\b", re.IGNORECASE)
MAX_TRACKING_ISSUE_BODY_CHARS = 60000

__all__ = [
    "close_artifact_tracking_issue",
    "close_tracking_issue",
    "comment_artifact_tracking_issue",
    "comment_tracking_issue",
    "ensure_change_tracking_issue",
    "extract_change_heading",
    "extract_tracking_issue",
    "find_existing_tracking_issue",
    "record_tracking_issue_in_frontmatter",
    "resolve_artifact_identity",
    "resolve_artifact_spec_hub_dir",
    "resolve_hub_github_repo",
    "sync_artifact_tracking_issue",
    "update_tracking_issue_via_gh",
]


def default_command_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Executa comando CLI externo capturando stdout e stderr."""
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def resolve_artifact_spec_hub_dir(
    artifact_path: Path,
    spec_hub_dir: Path | None = None,
) -> Path:
    """Resolve a raiz do Spec Hub para `specs/*.md` ou `changes/active/*.md`.

    Args:
        artifact_path: Caminho do arquivo Markdown do artefato.
        spec_hub_dir: Diretório explícito opcional do Spec Hub.

    Returns:
        Diretório raiz do Spec Hub.
    """
    if spec_hub_dir is not None:
        return spec_hub_dir
    resolved = artifact_path.resolve()
    parent = resolved.parent
    for _ in range(4):
        if (parent / ".git").exists():
            return parent
        if parent.parent == parent:
            break
        parent = parent.parent
    parts_lower = [part.lower() for part in resolved.parts]
    if "changes" in parts_lower and len(resolved.parents) >= 3:
        return resolved.parents[2]
    if "specs" in parts_lower and len(resolved.parents) >= 2:
        return resolved.parents[1]
    return resolved.parent


def resolve_artifact_identity(
    artifact_path: Path,
    frontmatter: dict[str, Any],
) -> tuple[str, str]:
    """Resolve `(artifact_id, kind)` para `SPEC-*`, `CHG-*` ou `BUG-*`.

    Args:
        artifact_path: Caminho do arquivo Markdown.
        frontmatter: Dicionário YAML extraído do cabeçalho.

    Returns:
        Tupla `(artifact_id, kind)` onde `kind` é `"bug"` ou `"spec"`.
    """
    raw_id = str(
        frontmatter.get("change_id") or frontmatter.get("spec_id") or ""
    ).strip()
    if not raw_id:
        match = ARTIFACT_ID_RE.search(artifact_path.stem)
        raw_id = match.group(1) if match else artifact_path.stem
    artifact_id = raw_id.upper()
    raw_type = str(frontmatter.get("change_type") or "").strip().lower()
    is_bug = raw_type == "bug" or artifact_id.startswith(("BUG-", "ISSUE-"))
    return artifact_id, ("bug" if is_bug else "spec")


def resolve_hub_github_repo(
    spec_hub_dir: Path | None,
    explicit_repo: str | None = None,
    *,
    runner: CommandRunner | None = None,
) -> str | None:
    """Resolve `owner/repo` do Spec Hub via override explícito ou `origin`.

    Args:
        spec_hub_dir: Diretório raiz do Spec Hub local.
        explicit_repo: Slug `owner/repo` opcional passado por parâmetro/CLI.
        runner: Executor de comando injetável para testes.

    Returns:
        Slug `owner/repo` ou None quando não for repositório GitHub.
    """
    cleaned = (explicit_repo or "").strip()
    if "/" in cleaned:
        return cleaned.removesuffix(".git")
    if spec_hub_dir is None or not (spec_hub_dir / ".git").exists():
        return None
    exec_cmd = runner if runner is not None else default_command_runner
    proc = exec_cmd(["git", "-C", str(spec_hub_dir), "remote", "get-url", "origin"])
    if proc.returncode != 0:
        return None
    match = GITHUB_REMOTE_RE.search(proc.stdout.strip())
    return match.group(1) if match else None


def extract_tracking_issue(change_path: Path) -> tuple[int | None, str]:
    """Extrai `(tracking_issue, tracking_issue_url)` do frontmatter YAML.

    Args:
        change_path: Caminho do arquivo `SPEC-*.md`, `CHG-*.md` ou `BUG-*.md`.

    Returns:
        Tupla contendo número inteiro (ou None) e URL (ou string vazia).
    """
    if not change_path.is_file():
        return None, ""
    frontmatter, _ = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    raw_num = frontmatter.get("tracking_issue")
    raw_url = str(frontmatter.get("tracking_issue_url") or "").strip()
    issue_num: int | None = None
    if isinstance(raw_num, int) and not isinstance(raw_num, bool):
        issue_num = raw_num
    elif isinstance(raw_num, str) and raw_num.strip().isdigit():
        issue_num = int(raw_num.strip())
    return issue_num, raw_url


def record_tracking_issue_in_frontmatter(
    change_path: Path,
    issue_number: int,
    issue_url: str,
) -> None:
    """Grava `tracking_issue` e `tracking_issue_url` preservando o corpo Markdown.

    Args:
        change_path: Caminho do arquivo do artefato.
        issue_number: Número da Issue no GitHub.
        issue_url: URL completa da Issue no GitHub.
    """
    text = change_path.read_text(encoding="utf-8")
    frontmatter, body = extract_yaml_frontmatter(text)
    frontmatter["tracking_issue"] = issue_number
    frontmatter["tracking_issue_url"] = issue_url
    updated = render_markdown_with_frontmatter(frontmatter, body)
    change_path.write_text(updated, encoding="utf-8")


def extract_change_heading(change_id: str, body: str) -> str:
    """Extrai um título conciso a partir do primeiro heading Markdown."""
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            prefix = f"{change_id}:"
            if title.upper().startswith(prefix.upper()):
                title = title[len(prefix) :].strip()
            return title[:120] or change_id
    return change_id


def find_existing_tracking_issue(
    change_id: str,
    repo: str,
    *,
    runner: CommandRunner | None = None,
) -> tuple[int | None, str | None]:
    """Busca Issue aberta existente cujo título contenha `[<change_id>]`.

    Args:
        change_id: Identificador `SPEC-XXX`, `CHG-XXX` ou `BUG-XXX`.
        repo: Repositório alvo `owner/repo`.
        runner: Executor de comando injetável para testes.

    Returns:
        Tupla `(issue_number, issue_url)` ou `(None, None)` se inexistente.
    """
    exec_cmd = runner if runner is not None else default_command_runner
    proc = exec_cmd(
        [
            "gh",
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "open",
            "--search",
            f"[{change_id}] in:title",
            "--json",
            "number,url,title",
        ]
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, None
    try:
        items: Any = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(items, list):
        return None, None
    marker = f"[{change_id.upper()}]"
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").upper()
        number = item.get("number")
        url = str(item.get("url") or "").strip()
        if marker in title and isinstance(number, int) and url:
            return number, url
    return None, None


def create_tracking_issue_via_gh(
    repo: str,
    title: str,
    body: str,
    labels: list[str],
    exec_cmd: CommandRunner,
) -> tuple[int | None, str | None]:
    """Cria Issue via `gh issue create`, com fallback sem labels quando ausentes."""
    base_cmd = ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body]
    labeled_cmd = [*base_cmd]
    for label in labels:
        labeled_cmd.extend(["--label", label])
    proc = exec_cmd(labeled_cmd)
    if proc.returncode != 0 and labels:
        proc = exec_cmd(base_cmd)
    if proc.returncode != 0:
        return None, None
    created_url = proc.stdout.strip()
    match = ISSUE_URL_NUM_RE.search(created_url)
    created_num = int(match.group(1)) if match else None
    return created_num, created_url or None


def update_tracking_issue_via_gh(
    issue_number: int,
    repo: str,
    title: str,
    body: str,
    exec_cmd: CommandRunner,
) -> bool:
    """Atualiza título e corpo completo de Issue existente via `gh issue edit`."""
    proc = exec_cmd(
        [
            "gh",
            "issue",
            "edit",
            str(issue_number),
            "--repo",
            repo,
            "--title",
            title,
            "--body",
            body,
        ]
    )
    return proc.returncode == 0


def comment_tracking_issue(
    issue_number: int,
    repo: str,
    comment: str,
    *,
    runner: CommandRunner | None = None,
) -> bool:
    """Publica comentário de progresso na Issue via `gh issue comment`."""
    if not comment.strip():
        return False
    exec_cmd = runner if runner is not None else default_command_runner
    proc = exec_cmd(
        [
            "gh",
            "issue",
            "comment",
            str(issue_number),
            "--repo",
            repo,
            "--body",
            comment.strip(),
        ]
    )
    return proc.returncode == 0


def build_tracking_issue_body(
    change_id: str,
    change_type: str,
    change_path: Path,
    body: str,
) -> str:
    """Monta corpo completo em Markdown para a Issue de rastreamento no hub."""
    excerpt = body.strip()[:MAX_TRACKING_ISSUE_BODY_CHARS]
    return (
        f"Tracking automático gerado pelo `harness` para `{change_id}` "
        f"(tipo: `{change_type}`, arquivo: `{change_path.name}`).\n\n"
        f"{excerpt}"
    )


def build_artifact_issue_payload(
    artifact_path: Path,
) -> tuple[str, str, str, list[str], str]:
    """Extrai `(artifact_id, kind, title, labels, issue_body)` de um artefato."""
    frontmatter, body = extract_yaml_frontmatter(artifact_path.read_text(encoding="utf-8"))
    artifact_id, kind = resolve_artifact_identity(artifact_path, frontmatter)
    heading = extract_change_heading(artifact_id, body)
    title = f"[{artifact_id}] {heading}"
    labels = ["bug", "bug:planned"] if kind == "bug" else ["spec"]
    issue_body = build_tracking_issue_body(artifact_id, kind, artifact_path, body)
    return artifact_id, kind, title, labels, issue_body


def sync_existing_tracking_issue(
    change_path: Path,
    issue_num: int,
    issue_url: str,
    target_repo: str | None,
    sync_body: bool,
    exec_cmd: CommandRunner,
) -> tuple[int, str | None]:
    """Atualiza frontmatter/URL e opcionalmente sincroniza corpo de Issue vinculada."""
    resolved_url = issue_url
    if not resolved_url and target_repo:
        resolved_url = f"https://github.com/{target_repo}/issues/{issue_num}"
        record_tracking_issue_in_frontmatter(change_path, issue_num, resolved_url)
    if sync_body and target_repo:
        _, _, title, _, issue_body = build_artifact_issue_payload(change_path)
        update_tracking_issue_via_gh(issue_num, target_repo, title, issue_body, exec_cmd)
    return issue_num, resolved_url or None


def ensure_change_tracking_issue(
    change_path: Path,
    *,
    repo: str | None = None,
    spec_hub_dir: Path | None = None,
    sync_body: bool = False,
    runner: CommandRunner | None = None,
) -> tuple[int | None, str | None]:
    """Cria ou reutiliza Issue GitHub para `SPEC-XXX`, `CHG-XXX` ou `BUG-XXX`.

    Args:
        change_path: Caminho do arquivo Markdown do artefato.
        repo: Repositório GitHub opcional `owner/repo` (auto-resolvido se omitido).
        spec_hub_dir: Raiz opcional do Spec Hub.
        sync_body: Quando True, atualiza título e corpo via `gh issue edit`.
        runner: Executor de comando injetável para testes.

    Returns:
        Tupla `(issue_number, issue_url)` ou `(None, None)` se indisponível.
    """
    if not change_path.is_file():
        return None, None

    exec_cmd = runner if runner is not None else default_command_runner
    existing_num, existing_url = extract_tracking_issue(change_path)
    if existing_num is not None:
        if not sync_body and existing_url:
            return existing_num, existing_url
        resolved_hub = resolve_artifact_spec_hub_dir(change_path, spec_hub_dir)
        target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=exec_cmd)
        return sync_existing_tracking_issue(
            change_path, existing_num, existing_url, target_repo, sync_body, exec_cmd
        )

    resolved_hub = resolve_artifact_spec_hub_dir(change_path, spec_hub_dir)
    target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=exec_cmd)
    if not target_repo:
        return None, None

    artifact_id, _, title, labels, issue_body = build_artifact_issue_payload(change_path)
    found_num, found_url = find_existing_tracking_issue(
        artifact_id, target_repo, runner=exec_cmd
    )
    if found_num is not None and found_url:
        record_tracking_issue_in_frontmatter(change_path, found_num, found_url)
        if sync_body:
            update_tracking_issue_via_gh(
                found_num, target_repo, title, issue_body, exec_cmd
            )
        return found_num, found_url

    created_num, created_url = create_tracking_issue_via_gh(
        target_repo, title, issue_body, labels, exec_cmd
    )
    if created_num is not None and created_url:
        record_tracking_issue_in_frontmatter(change_path, created_num, created_url)
    return created_num, created_url


def sync_artifact_tracking_issue(
    artifact_path: Path,
    *,
    repo: str | None = None,
    spec_hub_dir: Path | None = None,
    comment: str = "",
    runner: CommandRunner | None = None,
) -> tuple[int | None, str | None]:
    """Garante Issue, sincroniza corpo completo e publica comentário opcional."""
    exec_cmd = runner if runner is not None else default_command_runner
    issue_num, issue_url = ensure_change_tracking_issue(
        artifact_path,
        repo=repo,
        spec_hub_dir=spec_hub_dir,
        sync_body=True,
        runner=exec_cmd,
    )
    if issue_num is not None and comment.strip():
        resolved_hub = resolve_artifact_spec_hub_dir(artifact_path, spec_hub_dir)
        target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=exec_cmd)
        if target_repo:
            comment_tracking_issue(issue_num, target_repo, comment, runner=exec_cmd)
    return issue_num, issue_url


def comment_artifact_tracking_issue(
    artifact_path: Path,
    comment: str,
    *,
    repo: str | None = None,
    spec_hub_dir: Path | None = None,
    runner: CommandRunner | None = None,
) -> bool:
    """Publica comentário na Issue vinculada ao artefato Markdown."""
    if not artifact_path.is_file() or not comment.strip():
        return False
    issue_num, _ = extract_tracking_issue(artifact_path)
    if issue_num is None:
        return False
    exec_cmd = runner if runner is not None else default_command_runner
    resolved_hub = resolve_artifact_spec_hub_dir(artifact_path, spec_hub_dir)
    target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=exec_cmd)
    if not target_repo:
        return False
    return comment_tracking_issue(issue_num, target_repo, comment, runner=exec_cmd)


def close_tracking_issue(
    issue_number: int,
    repo: str,
    comment: str,
    *,
    runner: CommandRunner | None = None,
) -> bool:
    """Encerra a Issue de rastreamento no GitHub com comentário final.

    Args:
        issue_number: Número da Issue no GitHub.
        repo: Repositório alvo `owner/repo`.
        comment: Comentário de encerramento.
        runner: Executor de comando injetável para testes.

    Returns:
        True se `gh issue close` retornar exit code 0.
    """
    exec_cmd = runner if runner is not None else default_command_runner
    cmd = ["gh", "issue", "close", str(issue_number), "--repo", repo]
    if comment.strip():
        cmd.extend(["--comment", comment.strip()])
    proc = exec_cmd(cmd)
    return proc.returncode == 0


def close_artifact_tracking_issue(
    artifact_path: Path,
    comment: str,
    *,
    repo: str | None = None,
    spec_hub_dir: Path | None = None,
    runner: CommandRunner | None = None,
) -> int | None:
    """Encerra a Issue vinculada no frontmatter de `SPEC-*.md`/`CHG-*.md`/`BUG-*.md`."""
    if not artifact_path.is_file():
        return None
    issue_num, _ = extract_tracking_issue(artifact_path)
    if issue_num is None:
        return None
    exec_cmd = runner if runner is not None else default_command_runner
    resolved_hub = resolve_artifact_spec_hub_dir(artifact_path, spec_hub_dir)
    target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=exec_cmd)
    if not target_repo:
        return None
    if close_tracking_issue(issue_num, target_repo, comment, runner=exec_cmd):
        return issue_num
    return None
