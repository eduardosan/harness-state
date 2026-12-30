"""Gerador de configuração JSON para clientes do servidor `harness-mcp` (REQ-AR-04)."""

import json
from pathlib import Path
from typing import Any

__all__ = [
    "build_mcp_client_config",
    "ensure_git_info_exclude",
    "resolve_git_exclude_path",
    "write_mcp_client_config",
]


def resolve_git_exclude_path(target_dir: Path) -> Path | None:
    """Localiza `info/exclude` do repositório Git (diretório ou worktree)."""
    current = target_dir.resolve()
    for candidate in (current, *current.parents):
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return dot_git / "info" / "exclude"
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8").strip()
            if raw.startswith("gitdir:"):
                gitdir_raw = raw.split(":", 1)[1].strip()
                gitdir_path = Path(gitdir_raw)
                if not gitdir_path.is_absolute():
                    gitdir_path = (candidate / gitdir_path).resolve()
                return gitdir_path / "info" / "exclude"
    return None


def ensure_git_info_exclude(target_dir: Path, entry: str) -> None:
    """Registra `entry` em `.git/info/exclude` de forma idempotente."""
    exclude_path = resolve_git_exclude_path(target_dir)
    if exclude_path is None:
        return
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = (
        exclude_path.read_text(encoding="utf-8").splitlines()
        if exclude_path.is_file()
        else []
    )
    if entry in existing_lines:
        return
    existing_lines.append(entry)
    exclude_path.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")


def build_mcp_client_config(
    spec_hub_dir: Path,
    workspace_root: Path,
    client_format: str = "opencode",
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """Gera a configuração JSON canônica do servidor `harness-mcp`."""
    fmt = client_format.strip().lower()
    base_cmd = (
        ["uv", "run", "--project", str(project_dir), "--frozen", "harness"]
        if project_dir is not None
        else ["harness"]
    )
    command = [
        *base_cmd,
        "mcp",
        "serve",
        "--spec-hub-dir",
        str(spec_hub_dir),
        "--workspace-root",
        str(workspace_root),
    ]
    if fmt == "opencode":
        return {
            "mcp": {
                "harness-mcp": {
                    "type": "local",
                    "command": command,
                    "enabled": True,
                }
            }
        }
    if fmt == "mcp-json":
        return {
            "mcpServers": {
                "harness-mcp": {
                    "command": command[0],
                    "args": command[1:],
                }
            }
        }
    raise ValueError(f"Formato MCP não suportado: {client_format}")


def write_mcp_client_config(
    target_dir: Path,
    spec_hub_dir: Path,
    workspace_root: Path,
    client_format: str = "opencode",
    project_dir: Path | None = None,
    exclude_from_git: bool = True,
) -> Path:
    """Grava a configuração MCP no diretório alvo preservando chaves existentes."""
    fmt = client_format.strip().lower()
    payload = build_mcp_client_config(
        spec_hub_dir=spec_hub_dir,
        workspace_root=workspace_root,
        client_format=fmt,
        project_dir=project_dir,
    )
    filename = "opencode.json" if fmt == "opencode" else ".mcp.json"
    config_path = target_dir / filename
    target_dir.mkdir(parents=True, exist_ok=True)

    merged: dict[str, Any] = {}
    if config_path.is_file():
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            merged = loaded

    section_key = "mcp" if fmt == "opencode" else "mcpServers"
    existing_section = merged.get(section_key)
    if not isinstance(existing_section, dict):
        existing_section = {}
    existing_section.update(payload[section_key])
    merged[section_key] = existing_section

    config_path.write_text(
        json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    if exclude_from_git:
        ensure_git_info_exclude(target_dir, filename)
    return config_path
