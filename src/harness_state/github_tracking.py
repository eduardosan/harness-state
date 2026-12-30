"""Issues de rastreamento no GitHub para Change Proposals (`CHG-XXX` e `BUG-XXX`)."""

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

__all__ = [
    "close_tracking_issue",
    "ensure_change_tracking_issue",
    "extract_change_heading",
    "extract_tracking_issue",
    "find_existing_tracking_issue",
    "record_tracking_issue_in_frontmatter",
    "resolve_hub_github_repo",
]


def default_command_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Executa comando CLI externo capturando stdout e stderr."""
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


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
        change_path: Caminho do arquivo `CHG-*.md` ou `BUG-*.md`.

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
        change_path: Caminho do arquivo do Change Proposal.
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
    """Extrai um título conciso a partir do primeiro heading Markdown do delta."""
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
        change_id: Identificador `CHG-XXX` ou `BUG-XXX`.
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


def build_tracking_issue_body(
    change_id: str,
    change_type: str,
    change_path: Path,
    body: str,
) -> str:
    """Monta corpo conciso em Markdown para a Issue de rastreamento no hub."""
    excerpt = body.strip()[:4000]
    return (
        f"Tracking automático gerado pelo `harness` para `{change_id}` "
        f"(tipo: `{change_type}`, arquivo: `{change_path.name}`).\n\n"
        f"{excerpt}"
    )


def ensure_change_tracking_issue(
    change_path: Path,
    *,
    repo: str | None = None,
    spec_hub_dir: Path | None = None,
    runner: CommandRunner | None = None,
) -> tuple[int | None, str | None]:
    """Cria ou reutiliza Issue de rastreamento no GitHub para `CHG-XXX`/`BUG-XXX`.

    Args:
        change_path: Caminho do arquivo Markdown do Change Proposal.
        repo: Repositório GitHub opcional `owner/repo` (auto-resolvido se omitido).
        spec_hub_dir: Raiz opcional do Spec Hub.
        runner: Executor de comando injetável para testes.

    Returns:
        Tupla `(issue_number, issue_url)` ou `(None, None)` se indisponível.
    """
    if not change_path.is_file():
        return None, None

    existing_num, existing_url = extract_tracking_issue(change_path)
    if existing_num is not None:
        return existing_num, existing_url or None

    resolved_hub = spec_hub_dir if spec_hub_dir is not None else change_path.parents[2]
    target_repo = resolve_hub_github_repo(resolved_hub, repo, runner=runner)
    if not target_repo:
        return None, None

    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    change_id = str(frontmatter.get("change_id") or change_path.stem).strip().upper()
    change_type = str(frontmatter.get("change_type") or "feature").strip().lower()
    exec_cmd = runner if runner is not None else default_command_runner

    found_num, found_url = find_existing_tracking_issue(
        change_id, target_repo, runner=exec_cmd
    )
    if found_num is not None and found_url:
        record_tracking_issue_in_frontmatter(change_path, found_num, found_url)
        return found_num, found_url

    heading = extract_change_heading(change_id, body)
    title = f"[{change_id}] {heading}"
    labels = ["bug", "bug:planned"] if change_type == "bug" else ["spec"]
    issue_body = build_tracking_issue_body(change_id, change_type, change_path, body)

    created_num, created_url = create_tracking_issue_via_gh(
        target_repo, title, issue_body, labels, exec_cmd
    )
    if created_num is not None and created_url:
        record_tracking_issue_in_frontmatter(change_path, created_num, created_url)
    return created_num, created_url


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
