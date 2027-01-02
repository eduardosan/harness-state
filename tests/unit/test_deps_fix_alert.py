"""Testes unitários para o comando determinístico `harness deps fix-alert` (REQ-BL-03)."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state.cli_deps import deps_group
from harness_state.deps_fix import run_dependabot_fix_alert


class FakeDepsRunner:
    """Executor fake de subprocessos para testes determinísticos de `deps_fix`."""

    def __init__(
        self,
        responses: dict[tuple[str, ...], subprocess.CompletedProcess[str]] | None = None,
        on_command: (
            Callable[[list[str], Path], subprocess.CompletedProcess[str] | None] | None
        ) = None,
    ) -> None:
        """Inicializa o fake com mapa de respostas e callback opcional."""
        self.responses = responses or {}
        self.on_command = on_command
        self.commands: list[list[str]] = []

    def __call__(
        self,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str] | None = None,
        timeout: int = 300,
    ) -> subprocess.CompletedProcess[str]:
        """Registra o comando e retorna a resposta configurada."""
        _ = (cwd, env, timeout)
        self.commands.append(list(cmd))
        if self.on_command is not None:
            custom = self.on_command(cmd, cwd)
            if custom is not None:
                return custom
        key = tuple(cmd)
        if key in self.responses:
            return self.responses[key]
        for prefix, resp in self.responses.items():
            if len(cmd) >= len(prefix) and tuple(cmd[: len(prefix)]) == prefix:
                return resp
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


def init_uv_repo(repo_dir: Path) -> None:
    """Cria estrutura mínima Python/uv com `pyproject.toml`, `uv.lock` e `justfile`."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / ".git").mkdir(exist_ok=True)
    (repo_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = [\n    "urllib3>=2.0.0,<3.0",\n]\n',
        encoding="utf-8",
    )
    (repo_dir / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "urllib3"\nversion = "2.1.0"\n',
        encoding="utf-8",
    )
    (repo_dir / "justfile").write_text("verify:\n    uv run pytest\n", encoding="utf-8")


def simulate_uv_green_cmd(
    cmd: list[str],
    cwd: Path,
    recorded_commands: list[list[str]],
) -> subprocess.CompletedProcess[str] | None:
    """Simula `uv lock`, `git status` e `gh pr create` com sucesso."""
    if cmd[:3] == ["uv", "lock", "--upgrade-package"]:
        (cwd / "uv.lock").write_text(
            'version = 1\n\n[[package]]\nname = "urllib3"\nversion = "2.3.1"\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="Resolved", stderr="")
    if cmd == ["git", "status", "--porcelain"] and any(
        c[:2] == ["uv", "lock"] for c in recorded_commands
    ):
        return subprocess.CompletedProcess(
            cmd, 0, stdout=" M pyproject.toml\n M uv.lock\n", stderr=""
        )
    if cmd[:3] == ["gh", "pr", "create"]:
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="https://github.com/eduardosan/demo-py/pull/88\n",
            stderr="",
        )
    return None


def simulate_uv_verify_fail_cmd(
    cmd: list[str],
    cwd: Path,
    recorded_commands: list[list[str]],
    secret: str,
) -> subprocess.CompletedProcess[str] | None:
    """Simula `uv lock` ok e falha em `just verify` vazando token no stderr."""
    if cmd[:3] == ["uv", "lock", "--upgrade-package"]:
        (cwd / "uv.lock").write_text(
            'version = 1\n\n[[package]]\nname = "urllib3"\nversion = "2.3.1"\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    if cmd == ["git", "status", "--porcelain"] and any(
        c[:2] == ["uv", "lock"] for c in recorded_commands
    ):
        return subprocess.CompletedProcess(cmd, 0, stdout=" M uv.lock\n", stderr="")
    if cmd == ["just", "verify"]:
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="FAILED test_client.py",
            stderr=f"Auth error with token {secret}",
        )
    return None


def simulate_go_green_cmd(
    cmd: list[str],
    cwd: Path,
    recorded_commands: list[list[str]],
) -> subprocess.CompletedProcess[str] | None:
    """Simula `go get`, `git status` e `gh pr create` com sucesso."""
    if cmd[:2] == ["go", "get"]:
        (cwd / "go.mod").write_text(
            "module example.com/demo\n\ngo 1.23\n\nrequire golang.org/x/net v0.33.0\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    if cmd == ["git", "status", "--porcelain"] and any(
        c[:2] == ["go", "get"] for c in recorded_commands
    ):
        return subprocess.CompletedProcess(cmd, 0, stdout=" M go.mod\n", stderr="")
    if cmd[:3] == ["gh", "pr", "create"]:
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="https://github.com/eduardosan/demo-go/pull/12\n",
            stderr="",
        )
    return None


class CommandHandlerCallback:
    """Adaptador callable sem funções aninhadas para `FakeDepsRunner`."""

    def __init__(
        self,
        runner: FakeDepsRunner,
        fn: Callable[..., subprocess.CompletedProcess[str] | None],
        extra: str = "",
    ) -> None:
        """Vincula runner e handler de comando."""
        self.runner = runner
        self.fn = fn
        self.extra = extra

    def __call__(
        self, cmd: list[str], cwd: Path
    ) -> subprocess.CompletedProcess[str] | None:
        """Executa o handler passando o histórico de comandos registrados."""
        if self.extra:
            return self.fn(cmd, cwd, self.runner.commands, self.extra)
        return self.fn(cmd, cwd, self.runner.commands)


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_uv_green_opens_pr(tmp_path: Path) -> None:
    """Business Rule: Bump uv com versão resolvida >= patched e just verify verde deve criar branch, push e abrir PR."""
    repo_dir = tmp_path / "demo-py"
    init_uv_repo(repo_dir)
    runner = FakeDepsRunner()
    runner.on_command = CommandHandlerCallback(runner, simulate_uv_green_cmd)
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="urllib3",
        ecosystem="pip",
        patched_version="2.3.1",
        alert_number=42,
        advisory_id="GHSA-1234-5678",
        alert_url="https://github.com/eduardosan/demo-py/security/dependabot/42",
        runner=runner,
    )

    assert result.status == "pr_opened"
    assert result.exit_code == 0
    assert result.branch == "fix/dependabot-42-urllib3"
    assert result.pr_url == "https://github.com/eduardosan/demo-py/pull/88"
    assert result.pr_number == 88
    assert 'urllib3>=2.3.1,<3.0' in (repo_dir / "pyproject.toml").read_text(encoding="utf-8")
    assert ["just", "verify"] in runner.commands
    assert any(c[:3] == ["gh", "pr", "create"] for c in runner.commands)


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_verify_failed_reverts_cleanly_and_masks_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: Falha em `just verify` deve reverter o repositório para branch base e mascarar tokens no failure_log."""
    secret = "ghp_SUPERSECRETTOKEN999"
    monkeypatch.setenv("GH_TOKEN", secret)
    repo_dir = tmp_path / "demo-fail"
    init_uv_repo(repo_dir)

    runner = FakeDepsRunner()
    runner.on_command = CommandHandlerCallback(
        runner, simulate_uv_verify_fail_cmd, extra=secret
    )
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="urllib3",
        ecosystem="uv",
        patched_version="2.3.1",
        alert_number=42,
        runner=runner,
    )

    assert result.status == "verify_failed"
    assert result.exit_code == 2
    assert secret not in result.failure_log
    assert "***" in result.failure_log
    assert ["git", "reset", "--hard"] in runner.commands
    assert ["git", "clean", "-fd"] in runner.commands
    assert ["git", "checkout", "main"] in runner.commands
    assert not any(c[:3] == ["gh", "pr", "create"] for c in runner.commands)


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_npm_transitive_blocked_returns_upgrade_blocked(
    tmp_path: Path,
) -> None:
    """Business Rule: Dependência transitiva npm bloqueada pela faixa do pai não deve injetar overrides e deve retornar upgrade_blocked."""
    repo_dir = tmp_path / "demo-node"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    pkg_json_content = '{"name": "demo", "dependencies": {"parent": "1.0.0"}}\n'
    (repo_dir / "package.json").write_text(pkg_json_content, encoding="utf-8")
    (repo_dir / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "demo"},
                    "node_modules/semver": {"version": "7.5.1"},
                },
            }
        ),
        encoding="utf-8",
    )

    runner = FakeDepsRunner()
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="semver",
        ecosystem="npm",
        patched_version="7.5.4",
        alert_number=15,
        runner=runner,
    )

    assert result.status == "upgrade_blocked"
    assert result.exit_code == 2
    assert "overrides" not in (repo_dir / "package.json").read_text(encoding="utf-8")
    assert ["npm", "update", "semver"] in runner.commands
    assert ["git", "reset", "--hard"] in runner.commands


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_go_green_opens_pr(tmp_path: Path) -> None:
    """Business Rule: Bump Go deve executar `go get <pkg>@v<ver>`, `go mod tidy`, testes e abrir PR quando verde."""
    repo_dir = tmp_path / "demo-go"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    (repo_dir / "go.mod").write_text(
        "module example.com/demo\n\ngo 1.23\n\nrequire golang.org/x/net v0.20.0\n",
        encoding="utf-8",
    )

    runner = FakeDepsRunner()
    runner.on_command = CommandHandlerCallback(runner, simulate_go_green_cmd)
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="golang.org/x/net",
        ecosystem="go",
        patched_version="0.33.0",
        alert_number=9,
        runner=runner,
    )

    assert result.status == "pr_opened"
    assert result.exit_code == 0
    assert result.pr_number == 12
    assert ["go", "get", "golang.org/x/net@v0.33.0"] in runner.commands
    assert ["go", "mod", "tidy"] in runner.commands
    assert ["go", "test", "./..."] in runner.commands


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_unsupported_ecosystem_and_restricted_repo(
    tmp_path: Path,
) -> None:
    """Business Rule: Ecossistema não suportado e repositório upstream-fork devem falhar sem alterar o repo."""
    repo_dir = tmp_path / "demo-actions"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    runner = FakeDepsRunner()

    unsupported = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="actions/checkout",
        ecosystem="github_actions",
        patched_version="4.2.0",
        alert_number=3,
        runner=runner,
    )
    assert unsupported.status == "unsupported_ecosystem"
    assert unsupported.exit_code == 2
    assert runner.commands == []

    hub_dir = tmp_path / "hub"
    hub_dir.mkdir()
    (hub_dir / "manifest.yaml").write_text(
        """version: "1.0"
project: demo
ecosystem: demo
repositories:
  - name: forked-lib
    repo: eduardosan/forked-lib
    role: library
    language: python
    ownership: upstream-fork
    modification_policy: upstream-only
""",
        encoding="utf-8",
    )
    restricted = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="urllib3",
        ecosystem="pip",
        patched_version="2.3.1",
        alert_number=4,
        spec_hub_dir=hub_dir,
        repo_slug="eduardosan/forked-lib",
        runner=runner,
    )
    assert restricted.status == "restricted_repo"
    assert restricted.exit_code == 2
    assert runner.commands == []


@pytest.mark.spec("REQ-BL-03")
def test_cli_deps_fix_alert_json_and_exit_code(tmp_path: Path) -> None:
    """Business Rule: CLI `harness deps fix-alert` deve emitir JSON estruturado e exit code 2 quando não abrir PR."""
    repo_dir = tmp_path / "demo-cli"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    cli_runner = CliRunner()

    result = cli_runner.invoke(
        deps_group,
        [
            "fix-alert",
            "--repo-dir",
            str(repo_dir),
            "--package",
            "actions/setup-python",
            "--ecosystem",
            "github_actions",
            "--patched-version",
            "5.0.0",
            "--alert-number",
            "7",
        ],
    )

    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["status"] == "unsupported_ecosystem"
    assert payload["exit_code"] == 2


def simulate_uv_prerelease_cmd(
    cmd: list[str], cwd: Path, recorded: list[list[str]]
) -> subprocess.CompletedProcess[str] | None:
    """Simula `uv lock` resolvendo uma versão pre-release abaixo da correção final."""
    _ = recorded
    if cmd[:3] == ["uv", "lock", "--upgrade-package"]:
        (cwd / "uv.lock").write_text(
            'version = 1\n\n[[package]]\nname = "urllib3"\nversion = "2.3.1rc1"\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    return None


@pytest.mark.spec("REQ-BL-03")
def test_deps_fix_alert_rejects_prerelease_version_as_upgrade_blocked(
    tmp_path: Path,
) -> None:
    """Business Rule: Versão pre-release (ex.: 2.3.1rc1) não deve satisfazer correção final 2.3.1."""
    repo_dir = tmp_path / "demo-rc"
    init_uv_repo(repo_dir)
    runner = FakeDepsRunner()
    runner.on_command = CommandHandlerCallback(runner, simulate_uv_prerelease_cmd)
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package="urllib3",
        ecosystem="uv",
        patched_version="2.3.1",
        alert_number=55,
        runner=runner,
    )
    assert result.status == "upgrade_blocked"
    assert result.exit_code == 2
