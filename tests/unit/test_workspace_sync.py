"""Testes TDD Fail-First para sincronização canônica de workspace e pré-voo (REQ-AR-06)."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from harness_state.change_orchestrator import run_change_wave
from harness_state.cli import main
from harness_state.mcp_server import create_mcp_server
from harness_state.workspace_sync import (
    compute_workspace_catalog_fingerprint,
    resolve_workspace_languages,
    sync_workspace_context,
    sync_workspace_git_repos,
)


def create_workspace_with_hub(
    tmp_path: Path,
    *,
    repositories: list[dict[str, Any]] | None = None,
    agent_rules_text: str | None = "Regra customizada do ecossistema.\n",
) -> tuple[Path, Path]:
    """Cria workspace e spec-hub temporários para testes de sync."""
    ws = tmp_path / "workspace"
    hub = ws / "demo-spec-hub"
    hub.mkdir(parents=True, exist_ok=True)
    repos = (
        repositories
        if repositories is not None
        else [
            {
                "name": "py-svc",
                "repo": "org/py-svc",
                "role": "service",
                "language": "python",
                "depends_on": [],
            },
            {
                "name": "go-svc",
                "repo": "org/go-svc",
                "role": "service",
                "language": "go",
                "depends_on": [],
            },
            {
                "name": "ts-web",
                "repo": "org/ts-web",
                "role": "frontend",
                "language": "typescript",
                "depends_on": [],
            },
        ]
    )
    (hub / "manifest.yaml").write_text(
        yaml.safe_dump(
            {"version": "1.0", "project": "demo", "repositories": repos},
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    if agent_rules_text is not None:
        guidelines_dir = hub / "guidelines"
        guidelines_dir.mkdir(parents=True, exist_ok=True)
        (guidelines_dir / "agent-rules.md").write_text(
            agent_rules_text, encoding="utf-8"
        )
    return ws, hub


def init_bare_and_clone(
    tmp_path: Path, name: str, clone_parent: Path
) -> tuple[Path, Path]:
    """Cria repositório bare origin + clone local em branch `main`."""
    bare_dir = tmp_path / "origins" / f"{name}.git"
    bare_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(bare_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    clone_dir = clone_parent / name
    subprocess.run(
        ["git", "clone", str(bare_dir), str(clone_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(clone_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(clone_dir), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )
    (clone_dir / "README.md").write_text(f"# {name}\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(clone_dir), "add", "README.md"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(clone_dir), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(clone_dir), "push", "-u", "origin", "main"],
        check=True,
        capture_output=True,
    )
    return bare_dir, clone_dir


def push_remote_commit(
    tmp_path: Path, bare_dir: Path, name: str, filename: str, content: str
) -> None:
    """Adiciona um novo commit diretamente via clone temporário para simular origin ahead."""
    pusher = tmp_path / f"pusher-{name}"
    subprocess.run(
        ["git", "clone", str(bare_dir), str(pusher)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(pusher), "config", "user.email", "remote@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(pusher), "config", "user.name", "Remote User"],
        check=True,
        capture_output=True,
    )
    (pusher / filename).write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(pusher), "add", filename],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(pusher), "commit", "-m", f"update {filename}"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(pusher), "push", "origin", "main"],
        check=True,
        capture_output=True,
    )


class StubChangeRunner:
    """Runner fake que registra se o workspace já estava sincronizado."""

    def __init__(self, workspace_root: Path) -> None:
        """Inicializa o stub com o diretório raiz esperado."""
        self.workspace_root = workspace_root
        self.mcp_server: Any = None
        self.marker_existed_before_run = False
        self.agents_existed_before_run = False

    def attach_mcp_server(self, mcp_server: Any) -> None:
        """Anexa servidor MCP no stub."""
        self.mcp_server = mcp_server

    async def run_task(
        self,
        task: Any,
        spec_path: Path,
        spoke_dir: Path,
        feedback: str = "",
        diff: str = "",
    ) -> tuple[int, str]:
        """Inspeciona arquivos de pré-voo antes de retornar sucesso."""
        marker = self.workspace_root / ".harness" / "workspace-sync.json"
        self.marker_existed_before_run = marker.is_file()
        self.agents_existed_before_run = (self.workspace_root / "AGENTS.md").is_file()
        return 0, "ok"


@pytest.mark.spec("REQ-AR-06")
def test_sync_workspace_context_installs_instructions_language_skills_agents_and_mcp_without_spoke_files(
    tmp_path: Path,
) -> None:
    """Business Rule: sync_workspace_context instala instruções, skills multi-linguagem, agentes e MCP sem poluir raiz."""
    ws, hub = create_workspace_with_hub(tmp_path)

    result = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )

    assert result.instructions_updated is True
    assert {"python", "go", "typescript"}.issubset(set(result.languages))

    for filename in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        content = (ws / filename).read_text(encoding="utf-8")
        assert "<!-- SUPERPOWERS-HARNESS:START -->" in content
        assert "<!-- SPEC-HUB-RULES:START -->" in content
        assert "Regra customizada do ecossistema." in content

    skills_dir = ws / ".claude" / "skills"
    assert (skills_dir / "workspace-sync" / "SKILL.md").is_file()
    assert (skills_dir / "hub-orchestration" / "SKILL.md").is_file()
    assert (skills_dir / "fluent-python" / "SKILL.md").is_file()
    assert (skills_dir / "python-style" / "SKILL.md").is_file()
    assert (skills_dir / "go-idioms" / "SKILL.md").is_file()
    assert (skills_dir / "ts-react" / "SKILL.md").is_file()

    assert (ws / ".claude" / "agents" / "harness-coder.md").is_file()
    assert (ws / ".claude" / "agents" / "harness-modularity-reviewer.md").is_file()

    opencode_cfg = json.loads((ws / "opencode.json").read_text(encoding="utf-8"))
    mcp_cfg = json.loads((ws / ".mcp.json").read_text(encoding="utf-8"))
    assert "harness-mcp" in str(opencode_cfg)
    assert "harness-mcp" in str(mcp_cfg)

    marker = json.loads(
        (ws / ".harness" / "workspace-sync.json").read_text(encoding="utf-8")
    )
    assert marker["fingerprint"] == result.fingerprint

    # Nenhuma poluição de arquivos de spoke na raiz do workspace
    assert not (ws / "justfile").exists()
    assert not (ws / ".github").exists()
    assert not (ws / "specs").exists()
    assert not (ws / ".harness" / "sensors").exists()


@pytest.mark.spec("REQ-AR-06")
def test_resolve_workspace_languages_detects_manifest_subdirs_and_falls_back_to_all(
    tmp_path: Path,
) -> None:
    """Business Rule: resolve_workspace_languages combina manifesto e subdiretórios, ou usa todas as linguagens."""
    empty_ws = tmp_path / "empty-ws"
    empty_ws.mkdir()
    assert resolve_workspace_languages(empty_ws, spec_hub_dir=None) == [
        "cicd",
        "go",
        "python",
        "typescript",
    ]

    ws, hub = create_workspace_with_hub(
        tmp_path,
        repositories=[
            {
                "name": "py-svc",
                "repo": "org/py-svc",
                "role": "service",
                "language": "python",
                "depends_on": [],
            }
        ],
    )
    go_dir = ws / "local-go"
    go_dir.mkdir()
    (go_dir / "go.mod").write_text("module example.com/local\n", encoding="utf-8")
    assert resolve_workspace_languages(ws, spec_hub_dir=hub) == ["go", "python"]
    assert resolve_workspace_languages(ws, spec_hub_dir=hub, all_languages=True) == [
        "cicd",
        "go",
        "python",
        "typescript",
    ]


@pytest.mark.spec("REQ-AR-06")
def test_sync_workspace_context_detects_catalog_or_rules_update_via_fingerprint(
    tmp_path: Path,
) -> None:
    """Business Rule: re-sync só ocorre quando fingerprint muda ou arquivo obrigatório some."""
    ws, hub = create_workspace_with_hub(tmp_path)

    first = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert first.instructions_updated is True

    second = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert second.instructions_updated is False
    assert second.fingerprint == first.fingerprint

    # Mudança em SPEC-HUB-RULES altera fingerprint e dispara nova escrita
    (hub / "guidelines" / "agent-rules.md").write_text(
        "Nova regra atualizada do hub.\n", encoding="utf-8"
    )
    expected_fp = compute_workspace_catalog_fingerprint(
        languages=first.languages, spec_hub_dir=hub, include_mcp_config=True
    )
    assert expected_fp != first.fingerprint

    third = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert third.instructions_updated is True
    assert third.fingerprint == expected_fp
    assert "Nova regra atualizada do hub." in (ws / "AGENTS.md").read_text(
        encoding="utf-8"
    )

    # Remover skill obrigatória força re-sync mesmo com fingerprint preservado
    (ws / ".claude" / "skills" / "workspace-sync" / "SKILL.md").unlink()
    fourth = sync_workspace_context(
        workspace_root=ws,
        spec_hub_dir=hub,
        sync_git=False,
        with_superpowers=False,
    )
    assert fourth.instructions_updated is True
    assert (ws / ".claude" / "skills" / "workspace-sync" / "SKILL.md").is_file()


@pytest.mark.spec("REQ-AR-06")
def test_sync_workspace_git_repos_pulls_clean_main_and_skips_dirty_or_feature_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: sync_workspace_git_repos faz pull apenas em main limpa e preserva repos sujos ou em feature branch."""
    ws = tmp_path / "ws"
    ws.mkdir()

    hub_bare, _ = init_bare_and_clone(tmp_path, "demo-spec-hub", ws)
    clean_bare, clean_dir = init_bare_and_clone(tmp_path, "clean-spoke", ws)
    _, dirty_dir = init_bare_and_clone(tmp_path, "dirty-spoke", ws)
    _, feat_dir = init_bare_and_clone(tmp_path, "feature-spoke", ws)

    hub = ws / "demo-spec-hub"
    (hub / "manifest.yaml").write_text(
        "version: '1.0'\nproject: demo\nrepositories: []\n", encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(hub), "add", "manifest.yaml"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(hub), "commit", "-m", "add manifest"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(hub), "push", "origin", "main"],
        check=True,
        capture_output=True,
    )

    push_remote_commit(tmp_path, hub_bare, "demo-spec-hub", "REMOTE.md", "hub ok\n")
    push_remote_commit(tmp_path, clean_bare, "clean-spoke", "REMOTE.md", "spoke ok\n")

    (dirty_dir / "README.md").write_text("# dirty local edit\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(feat_dir), "checkout", "-b", "feat/wip"],
        check=True,
        capture_output=True,
    )

    results = sync_workspace_git_repos(ws, spec_hub_dir=hub)
    by_name = {item.repo_name: item for item in results}

    assert by_name["demo-spec-hub"].action == "pulled"
    assert by_name["demo-spec-hub"].updated is True
    assert (hub / "REMOTE.md").is_file()

    assert by_name["clean-spoke"].action == "pulled"
    assert by_name["clean-spoke"].updated is True
    assert (clean_dir / "REMOTE.md").is_file()

    assert by_name["dirty-spoke"].action == "skipped_dirty"
    assert by_name["dirty-spoke"].updated is False
    assert (dirty_dir / "README.md").read_text(encoding="utf-8") == (
        "# dirty local edit\n"
    )

    assert by_name["feature-spoke"].action == "skipped_branch"
    assert by_name["feature-spoke"].updated is False
    current_branch = subprocess.run(
        ["git", "-C", str(feat_dir), "branch", "--show-current"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert current_branch == "feat/wip"


@pytest.mark.spec("REQ-AR-06")
def test_workspace_sync_cli_and_mcp_tool_parity(tmp_path: Path) -> None:
    """Business Rule: CLI `workspace sync`, `install --workspace-only` e tool MCP `workspace_sync` mantêm paridade."""
    ws1, hub1 = create_workspace_with_hub(tmp_path / "case1")
    ws2, hub2 = create_workspace_with_hub(tmp_path / "case2")
    ws3, hub3 = create_workspace_with_hub(tmp_path / "case3")

    runner = CliRunner()
    cli_res = runner.invoke(
        main,
        [
            "workspace",
            "sync",
            "--path",
            str(ws1),
            "--spec-hub-dir",
            str(hub1),
            "--no-sync-git",
            "--no-superpowers",
            "--json-output",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    payload = json.loads(cli_res.output)
    assert payload["fingerprint"]
    assert "python" in payload["languages"]
    assert (ws1 / ".claude" / "skills" / "workspace-sync" / "SKILL.md").is_file()

    install_res = runner.invoke(
        main,
        [
            "install",
            "--path",
            str(ws2),
            "--spec-hub-dir",
            str(hub2),
            "--workspace-only",
            "--no-superpowers",
        ],
    )
    assert install_res.exit_code == 0, install_res.output
    assert (ws2 / "AGENTS.md").is_file()
    assert (ws2 / ".claude" / "skills" / "go-idioms" / "SKILL.md").is_file()
    assert not (ws2 / "justfile").exists()
    assert not (ws2 / ".github").exists()

    server = create_mcp_server(hub3, ws3)
    tool_names = {tool["name"] for tool in server.list_tools()}
    assert "workspace_sync" in tool_names
    mcp_res = server.call_tool(
        "workspace_sync",
        {"sync_git": False, "with_superpowers": False},
    )
    assert mcp_res["instructions_updated"] is True
    assert (ws3 / "AGENTS.md").is_file()
    assert (ws3 / ".claude" / "skills" / "workspace-sync" / "SKILL.md").is_file()


@pytest.mark.spec("REQ-AR-06")
def test_run_change_wave_invokes_workspace_sync_preflight(tmp_path: Path) -> None:
    """Business Rule: run_change_wave executa pré-voo de sync do workspace antes de rodar o agente."""
    ws, hub = create_workspace_with_hub(tmp_path)
    spoke_dir = ws / "py-svc"
    spoke_dir.mkdir(parents=True)
    cap_dir = hub / "capabilities" / "demo-cap"
    cap_dir.mkdir(parents=True)
    (cap_dir / "demo-cap.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: demo-cap\n"
        "product: demo\n"
        "status: active\n"
        "phase: 1\n"
        "depends_on_capabilities: []\n"
        "code_owners: []\n"
        "requirements:\n"
        '  - "[[REQ-AR-06]]"\n'
        "---\n\n# Demo Cap\n",
        encoding="utf-8",
    )
    active_dir = hub / "changes" / "active"
    active_dir.mkdir(parents=True)
    change_path = active_dir / "CHG-013-demo.md"
    change_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-013\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: demo-cap\n"
        "affected_capabilities:\n"
        '  - capability: "[[demo-cap]]"\n'
        "    role: upstream-contract\n"
        "    requirements:\n"
        '      - "[[REQ-AR-06]]"\n'
        "execution_waves:\n"
        "  - wave: 1\n"
        "    capability: demo-cap\n"
        "    repo: org/py-svc\n"
        "    requirements:\n"
        "      - REQ-AR-06\n"
        "    depends_on: []\n"
        "    status: PENDING\n"
        "prompts: []\n"
        "---\n\n# CHG-013\n",
        encoding="utf-8",
    )

    stub_runner = StubChangeRunner(ws)
    outcome = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub,
        workspace_root=ws,
        wave_number=1,
        enforce_fail_first=False,
        runner=stub_runner,  # type: ignore[arg-type]
    )

    assert outcome.get("blocked") is False
    assert stub_runner.marker_existed_before_run is True
    assert stub_runner.agents_existed_before_run is True
    assert (ws / ".claude" / "skills" / "workspace-sync" / "SKILL.md").is_file()
