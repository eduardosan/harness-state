"""Testes unitários de branch automática e Pull Request por onda (`wave_pr`)."""

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from harness_state.change_orchestrator import (
    approve_change_proposal,
    publish_wave_pr_if_enabled,
    run_change_wave,
)
from harness_state.github_tracking import record_tracking_issue_in_frontmatter
from harness_state.models import (
    AffectedCapability,
    ChangeProposal,
    ExecutionWave,
    SubTask,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.spec.lifecycle import (
    create_change_proposal,
    load_change_proposal,
)
from harness_state.spec.wave_pr import (
    build_wave_commit_message,
    build_wave_pr_body,
    ensure_wave_branch,
    extract_repo_slug_from_issue_url,
    find_open_wave_pr_url,
    is_final_execution_wave,
    is_git_repository,
    normalize_issue_ref,
    publish_wave_pr,
    resolve_new_branch_base_ref,
    resolve_wave_issue_reference,
    run_git_command,
)


def run_git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Executa comando git real em um diretório de teste e falha se retornar erro."""
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def get_current_branch(repo_dir: Path) -> str:
    """Retorna o nome da branch atual do repositório git de teste."""
    return run_git(repo_dir, "branch", "--show-current").stdout.strip()


def init_git_repo_with_main(repo_dir: Path) -> None:
    """Inicializa um repositório git temporário com commit inicial em `main`."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    run_git(repo_dir, "init", "-b", "main")
    run_git(repo_dir, "config", "user.name", "Test User")
    run_git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    run_git(repo_dir, "add", "README.md")
    run_git(repo_dir, "commit", "-m", "chore: initial commit")


def init_git_repo_with_bare_origin(
    tmp_path: Path,
    default_branch: str = "main",
) -> tuple[Path, Path]:
    """Cria um repositório local em `default_branch` conectado a um `origin` bare."""
    origin_dir = tmp_path / "origin.git"
    origin_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", "-b", default_branch, str(origin_dir)],
        capture_output=True,
        text=True,
        check=True,
    )

    repo_dir = tmp_path / "spoke"
    repo_dir.mkdir(parents=True, exist_ok=True)
    run_git(repo_dir, "init", "-b", default_branch)
    run_git(repo_dir, "config", "user.name", "Test User")
    run_git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "README.md").write_text("# Spoke\n", encoding="utf-8")
    run_git(repo_dir, "add", "README.md")
    run_git(repo_dir, "commit", "-m", "chore: initial commit")
    run_git(repo_dir, "remote", "add", "origin", str(origin_dir))
    run_git(repo_dir, "push", "-u", "origin", default_branch)
    return repo_dir, origin_dir


def advance_bare_origin(
    tmp_path: Path,
    origin_dir: Path,
    default_branch: str = "main",
    filename: str = "merged_wave0.py",
    content: str = "MERGED = True\n",
) -> str:
    """Adiciona novo commit no `origin` bare via clone paralelo e retorna o SHA."""
    other_dir = tmp_path / "other-clone"
    subprocess.run(
        ["git", "clone", "-b", default_branch, str(origin_dir), str(other_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    run_git(other_dir, "config", "user.name", "Remote Merger")
    run_git(other_dir, "config", "user.email", "merger@example.com")
    (other_dir / filename).write_text(content, encoding="utf-8")
    run_git(other_dir, "add", filename)
    run_git(other_dir, "commit", "-m", "feat: merged wave 0")
    run_git(other_dir, "push", "origin", default_branch)
    return run_git(other_dir, "rev-parse", "HEAD").stdout.strip()


def make_dirty_working_tree(repo_dir: Path, dirty_kind: str) -> tuple[Path, str]:
    """Suja a working tree modificando arquivo rastreado ou criando untracked."""
    if dirty_kind == "modified":
        dirty_path = repo_dir / "README.md"
        dirty_content = "# Spoke\nlocal modification\n"
    else:
        dirty_path = repo_dir / "local_wip.txt"
        dirty_content = "untracked work in progress\n"
    dirty_path.write_text(dirty_content, encoding="utf-8")
    return dirty_path, dirty_content


def make_sample_proposal(
    change_id: str = "CHG-018",
    change_type: str = "feature",
    issue_ref: str | None = "120",
    capability: str = "spec-lifecycle",
    repo: str = "org/demo-spoke",
    wave_number: int = 0,
    requirements: list[str] | None = None,
) -> tuple[ChangeProposal, ExecutionWave]:
    """Constrói um par `(ChangeProposal, ExecutionWave)` mínimo para os testes."""
    req_list = requirements if requirements is not None else ["REQ-LC-01", "REQ-LC-02"]
    wave = ExecutionWave(
        wave=wave_number,
        capability=capability,
        repo=repo,
        requirements=req_list,
        depends_on=[],
        status="PENDING",
    )
    proposal = ChangeProposal(
        change_id=change_id,
        change_type=change_type,
        status="APPROVED",
        primary_capability=capability,
        affected_capabilities=[
            AffectedCapability(
                capability=capability,
                role="upstream-contract",
                requirements=req_list,
            )
        ],
        execution_waves=[wave],
        issue_ref=issue_ref,
    )
    return proposal, wave


def make_multi_wave_proposal(
    wave_statuses: Sequence[str],
    change_id: str = "CHG-018",
    change_type: str = "feature",
    issue_ref: str | None = None,
    capability: str = "spec-lifecycle",
    repo: str = "org/demo-spoke",
) -> ChangeProposal:
    """Constrói uma `ChangeProposal` com múltiplas ondas e status definidos."""
    waves = [
        ExecutionWave(
            wave=index,
            capability=capability,
            repo=repo,
            requirements=["REQ-LC-01"],
            depends_on=[] if index == 0 else [index - 1],
            status=status,
        )
        for index, status in enumerate(wave_statuses)
    ]
    return ChangeProposal(
        change_id=change_id,
        change_type=change_type,
        status="APPROVED",
        primary_capability=capability,
        affected_capabilities=[
            AffectedCapability(
                capability=capability,
                role="upstream-contract",
                requirements=["REQ-LC-01"],
            )
        ],
        execution_waves=waves,
        issue_ref=issue_ref,
    )


def setup_approved_hub_and_spoke(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Cria spec-hub aprovado e spoke local mínimos para testar `run_change_wave`."""
    hub_dir = tmp_path / "demo-spec-hub"
    cap_dir = hub_dir / "capabilities" / "core"
    cap_dir.mkdir(parents=True)
    (cap_dir / "core.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: core\n"
        "status: active\n"
        "code_owners:\n"
        "- repo: org/demo-spoke\n"
        "  path: src/pkg/app.py\n"
        "  symbols:\n"
        "  - greet\n"
        "contracts:\n"
        "- symbol: demo-spoke:src/pkg/app.py::greet\n"
        "  signature: '(name: str) -> str'\n"
        "requirements:\n"
        "- '[[REQ-CORE-01]]'\n"
        "---\n\n# Core\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-CORE-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-CORE-01\n"
        "capability: core\n"
        "status: active\n"
        "---\n\n# REQ-CORE-01\n",
        encoding="utf-8",
    )

    spoke_dir = tmp_path / "demo-spoke"
    (spoke_dir / "src" / "pkg").mkdir(parents=True)
    (spoke_dir / "src" / "pkg" / "app.py").write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    (spoke_dir / "tests").mkdir(parents=True)
    (spoke_dir / "tests" / "test_app.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.spec('REQ-CORE-01')\n"
        "def test_greet() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )

    change_path = create_change_proposal(
        title="Automação de branch e PR por onda",
        primary_capability="core",
        spec_hub_dir=hub_dir,
        affected_capabilities=[
            AffectedCapability(
                capability="core",
                role="upstream-contract",
                requirements=["REQ-CORE-01"],
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="core",
                repo="org/demo-spoke",
                requirements=["REQ-CORE-01"],
                depends_on=[],
                status="PENDING",
            ),
        ],
        change_id="CHG-018",
    )
    approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
    )
    return hub_dir, spoke_dir, change_path


class RecordingGhRunner:
    """Runner que mocka `gh` e delega comandos `git` reais ao `subprocess`."""

    def __init__(
        self,
        pr_list_stdout: str = "[]",
        pr_list_stderr: str = "",
        pr_list_returncode: int = 0,
        pr_list_exception: OSError | subprocess.TimeoutExpired | None = None,
        pr_create_stdout: str = "https://github.com/org/repo/pull/99\n",
        pr_create_stderr: str = "",
        pr_create_returncode: int = 0,
    ) -> None:
        """Configura respostas mockadas para `gh pr list` e `gh pr create`.

        Args:
            pr_list_stdout: Saída padrão simulada de `gh pr list`.
            pr_list_stderr: Saída de erro simulada de `gh pr list`.
            pr_list_returncode: Código de retorno simulado de `gh pr list`.
            pr_list_exception: Exceção opcional lançada ao executar `gh pr list`.
            pr_create_stdout: Saída padrão simulada de `gh pr create`.
            pr_create_stderr: Saída de erro simulada de `gh pr create`.
            pr_create_returncode: Código de retorno simulado de `gh pr create`.
        """
        self.pr_list_stdout = pr_list_stdout
        self.pr_list_stderr = pr_list_stderr
        self.pr_list_returncode = pr_list_returncode
        self.pr_list_exception = pr_list_exception
        self.pr_create_stdout = pr_create_stdout
        self.pr_create_stderr = pr_create_stderr
        self.pr_create_returncode = pr_create_returncode
        self.gh_calls: list[list[str]] = []
        self.git_calls: list[list[str]] = []

    def __call__(
        self,
        args: Sequence[str],
        *pos_args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        """Despacha comandos `gh` para mocks e `git` para execução real."""
        cmd = [str(part) for part in args]
        if cmd and cmd[0] == "gh":
            self.gh_calls.append(cmd)
            if len(cmd) >= 3 and cmd[1] == "pr" and cmd[2] == "list":
                if self.pr_list_exception is not None:
                    raise self.pr_list_exception
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=self.pr_list_returncode,
                    stdout=self.pr_list_stdout,
                    stderr=self.pr_list_stderr,
                )
            if len(cmd) >= 3 and cmd[1] == "pr" and cmd[2] == "create":
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=self.pr_create_returncode,
                    stdout=self.pr_create_stdout,
                    stderr=self.pr_create_stderr,
                )
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=1,
                stdout="",
                stderr=f"Comando gh inesperado: {cmd}",
            )
        self.git_calls.append(cmd)
        check = bool(kwargs.pop("check", False))
        return subprocess.run(cmd, *pos_args, check=check, **kwargs)


class FakeWaveRunner(PydanticCoderRunner):
    """Runner assíncrono mínimo para testar hooks de branch e PR."""

    def __init__(self, exit_code: int = 0, output: str = "wave executed") -> None:
        """Inicializa o runner simulado com código de saída e texto fixos.

        Args:
            exit_code: Código de saída retornado por `run_task`.
            output: Texto de saída retornado por `run_task`.
        """
        super().__init__(
            include_test_engineer=False,
            enforce_fail_first=False,
            mcp_server=object(),
        )
        self.exit_code = exit_code
        self.output = output
        self.called = False
        self.last_task: SubTask | None = None

    async def run_task(
        self,
        task: SubTask,
        spec_path: Path,
        spoke_dir: Path,
        feedback: str = "",
        diff: str = "",
    ) -> tuple[int, str]:
        """Registra execução da tarefa e retorna `(exit_code, output)`."""
        self.called = True
        self.last_task = task
        assert spec_path is not None
        assert spoke_dir is not None
        assert isinstance(feedback, str)
        assert isinstance(diff, str)
        return self.exit_code, self.output


class RecordingBranchPreparer:
    """Callback gravador para `branch_preparer` em `run_change_wave`."""

    def __init__(self, result: tuple[bool, str] = (True, "")) -> None:
        """Inicializa o callback com o resultado de preparação configurado.

        Args:
            result: Tupla `(ok, error)` retornada a cada chamada.
        """
        self.result = result
        self.calls: list[tuple[Path, str]] = []

    def __call__(self, spoke_dir: Path, branch: str) -> tuple[bool, str]:
        """Registra os argumentos recebidos e retorna o resultado configurado."""
        self.calls.append((spoke_dir, branch))
        return self.result


class RecordingPrPublisher:
    """Callback gravador para `pr_publisher` em `run_change_wave`."""

    def __init__(
        self,
        result: tuple[str, str] = ("https://github.com/org/demo-spoke/pull/77", ""),
    ) -> None:
        """Inicializa o callback com o resultado de publicação configurado.

        Args:
            result: Tupla `(pr_url, pr_error)` retornada a cada chamada.
        """
        self.result = result
        self.calls: list[tuple[Path, ChangeProposal, ExecutionWave, str]] = []

    def __call__(
        self,
        spoke_dir: Path,
        proposal: ChangeProposal,
        wave: ExecutionWave,
        branch: str,
    ) -> tuple[str, str]:
        """Registra os argumentos recebidos e retorna `(pr_url, pr_error)`."""
        self.calls.append((spoke_dir, proposal, wave, branch))
        return self.result


class RecordingPublishWavePr:
    """Stub gravador para validar repasse de tracking issue a `publish_wave_pr`."""

    def __init__(
        self,
        result: tuple[str, str] = ("https://github.com/org/demo-spoke/pull/88", ""),
    ) -> None:
        """Inicializa o stub com o retorno simulado de `publish_wave_pr`.

        Args:
            result: Tupla ``(pr_url, pr_error)`` retornada pelo stub.
        """
        self.result = result
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        """Registra argumentos posicionais e nomeados recebidos."""
        self.calls.append((args, kwargs))
        return self.result


@pytest.mark.spec("REQ-LC-02")
def test_is_git_repository_distinguishes_git_and_non_git_dirs(tmp_path: Path) -> None:
    """Business Rule: `is_git_repository` retorna True apenas para repos git."""
    git_dir = tmp_path / "repo"
    init_git_repo_with_main(git_dir)
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    missing_dir = tmp_path / "missing"

    assert is_git_repository(git_dir) is True
    assert is_git_repository(plain_dir) is False
    assert is_git_repository(missing_dir) is False


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_creates_and_switches_from_main(tmp_path: Path) -> None:
    """Business Rule: Em `main`, `ensure_wave_branch` cria e troca para a branch."""
    repo_dir = tmp_path / "spoke"
    init_git_repo_with_main(repo_dir)

    ok, error = ensure_wave_branch(repo_dir, "change/chg-018-w0")

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == "change/chg-018-w0"


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_checks_out_existing_branch_without_losing_commits(
    tmp_path: Path,
) -> None:
    """Business Rule: Branch existente sofre checkout preservando seus commits."""
    repo_dir = tmp_path / "spoke"
    init_git_repo_with_main(repo_dir)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    marker_file = repo_dir / "wave_marker.txt"
    marker_file.write_text("existing work\n", encoding="utf-8")
    run_git(repo_dir, "add", "wave_marker.txt")
    run_git(repo_dir, "commit", "-m", "feat: existing wave commit")
    expected_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    run_git(repo_dir, "checkout", "main")

    ok, error = ensure_wave_branch(repo_dir, branch)

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == branch
    assert run_git(repo_dir, "rev-parse", "HEAD").stdout.strip() == expected_sha
    assert marker_file.read_text(encoding="utf-8") == "existing work\n"


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_noop_when_already_on_branch(tmp_path: Path) -> None:
    """Business Rule: Se HEAD já estiver na branch, retorna sucesso imediato."""
    repo_dir = tmp_path / "spoke"
    init_git_repo_with_main(repo_dir)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)

    ok, error = ensure_wave_branch(repo_dir, branch)

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == branch


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_fails_when_dir_is_not_git_repo(tmp_path: Path) -> None:
    """Business Rule: Diretório não-git retorna falha explícita ao preparar branch."""
    plain_dir = tmp_path / "not-a-repo"
    plain_dir.mkdir()

    ok, error = ensure_wave_branch(plain_dir, "change/chg-018-w0")

    assert ok is False
    assert error.strip() != ""


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize(
    ("raw_ref", "expected"),
    [
        (None, ""),
        ("", ""),
        ("   ", ""),
        ("120", "#120"),
        ("#120", "#120"),
        ("eduardosan/repo#120", "eduardosan/repo#120"),
    ],
)
def test_normalize_issue_ref_formats_supported_inputs(
    raw_ref: str | None,
    expected: str,
) -> None:
    """Business Rule: Normaliza `issue_ref` preservando formato qualificado."""
    assert normalize_issue_ref(raw_ref) == expected


@pytest.mark.spec("REQ-LC-02")
def test_build_wave_commit_message_uses_feat_and_fix_prefixes() -> None:
    """Business Rule: Commit usa `feat(...)` para feature e `fix(...)` para bug."""
    feat_proposal, feat_wave = make_sample_proposal(
        change_id="CHG-018",
        change_type="feature",
        capability="spec-lifecycle",
        wave_number=0,
    )
    bug_proposal, bug_wave = make_sample_proposal(
        change_id="BUG-042",
        change_type="bug",
        capability="drift-sensor",
        wave_number=2,
    )

    assert build_wave_commit_message(feat_proposal, feat_wave) == (
        "feat(spec-lifecycle): implement CHG-018 wave 0"
    )
    assert build_wave_commit_message(bug_proposal, bug_wave) == (
        "fix(drift-sensor): implement BUG-042 wave 2"
    )


@pytest.mark.spec("REQ-LC-02")
def test_build_wave_pr_body_includes_metadata_requirements_and_issue_ref() -> None:
    """Business Rule: Corpo do PR inclui metadados, requisitos e `Refs #120`."""
    proposal, wave = make_sample_proposal(
        change_id="CHG-018",
        issue_ref="120",
        capability="spec-lifecycle",
        repo="org/demo-spoke",
        wave_number=1,
        requirements=["REQ-LC-01", "REQ-LC-02"],
    )

    body = build_wave_pr_body(proposal, wave, "change/chg-018-w1")

    assert "CHG-018" in body
    assert "1" in body
    assert "spec-lifecycle" in body
    assert "org/demo-spoke" in body
    assert "change/chg-018-w1" in body
    assert "REQ-LC-01" in body
    assert "REQ-LC-02" in body
    assert "Refs #120" in body


@pytest.mark.spec("REQ-LC-02")
def test_find_open_wave_pr_url_returns_url_and_empty_error_for_open_and_empty(
    tmp_path: Path,
) -> None:
    """Business Rule: `find_open_wave_pr_url` retorna `(url, "")` ou `("", "")`."""
    repo_dir = tmp_path / "spoke"
    repo_dir.mkdir()
    found_runner = RecordingGhRunner(
        pr_list_stdout=json.dumps([{"url": "https://github.com/org/repo/pull/42"}])
    )
    empty_runner = RecordingGhRunner(pr_list_stdout="[]")

    assert find_open_wave_pr_url(
        repo_dir,
        "change/chg-018-w0",
        cmd_runner=found_runner,
    ) == ("https://github.com/org/repo/pull/42", "")
    assert find_open_wave_pr_url(
        repo_dir,
        "change/chg-018-w0",
        cmd_runner=empty_runner,
    ) == ("", "")


@pytest.mark.spec("REQ-LC-02")
def test_find_open_wave_pr_url_reports_errors_without_masking(tmp_path: Path) -> None:
    """Business Rule: Falhas de `gh pr list` retornam `("", erro)` explícito."""
    repo_dir = tmp_path / "spoke"
    repo_dir.mkdir()
    failed_runner = RecordingGhRunner(
        pr_list_stdout="",
        pr_list_stderr="gh auth required",
        pr_list_returncode=1,
    )
    invalid_json_runner = RecordingGhRunner(pr_list_stdout="not-valid-json")
    oserror_runner = RecordingGhRunner(pr_list_exception=OSError("gh not found"))
    timeout_runner = RecordingGhRunner(
        pr_list_exception=subprocess.TimeoutExpired(cmd=["gh"], timeout=30)
    )

    for runner in (failed_runner, invalid_json_runner, oserror_runner, timeout_runner):
        pr_url, error = find_open_wave_pr_url(
            repo_dir,
            "change/chg-018-w0",
            cmd_runner=runner,
        )
        assert pr_url == ""
        assert error.strip() != ""

    assert "gh auth required" in find_open_wave_pr_url(
        repo_dir,
        "change/chg-018-w0",
        cmd_runner=failed_runner,
    )[1]


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize("protected_branch", ["main", "master"])
def test_publish_wave_pr_refuses_protected_branches(
    tmp_path: Path,
    protected_branch: str,
) -> None:
    """Business Rule: Recusa commitar, dar push ou abrir PR em `main`/`master`."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(
        tmp_path,
        default_branch=protected_branch,
    )
    (repo_dir / "change.py").write_text("VALUE = 1\n", encoding="utf-8")
    initial_sha = run_git(origin_dir, "rev-parse", protected_branch).stdout.strip()
    proposal, wave = make_sample_proposal()
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        protected_branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []
    assert run_git(origin_dir, "rev-parse", protected_branch).stdout.strip() == (
        initial_sha
    )
    assert "change.py" in run_git(repo_dir, "status", "--porcelain").stdout


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize("protected_branch", ["main", "master"])
def test_publish_wave_pr_refuses_protected_target_even_from_wave_head(
    tmp_path: Path,
    protected_branch: str,
) -> None:
    """Business Rule: Recusa `branch='main'/'master'` mesmo com HEAD em wave branch."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    wave_branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", wave_branch)
    (repo_dir / "change.py").write_text("VALUE = 1\n", encoding="utf-8")
    origin_refs_before = run_git(origin_dir, "show-ref").stdout
    proposal, wave = make_sample_proposal()
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        protected_branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []
    assert run_git(origin_dir, "show-ref").stdout == origin_refs_before


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_refuses_mismatched_current_branch(tmp_path: Path) -> None:
    """Business Rule: Recusa publicar quando `branch` diverge da branch atual."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    run_git(repo_dir, "checkout", "-b", "change/other-branch")
    (repo_dir / "change.py").write_text("VALUE = 1\n", encoding="utf-8")
    origin_refs_before = run_git(origin_dir, "show-ref").stdout
    proposal, wave = make_sample_proposal()
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        "change/chg-018-w0",
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []
    assert run_git(origin_dir, "show-ref").stdout == origin_refs_before
    assert "change.py" in run_git(repo_dir, "status", "--porcelain").stdout


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_fails_when_dir_is_not_git_repo(tmp_path: Path) -> None:
    """Business Rule: Diretório não-git retorna `("", erro)` sem chamar `gh`."""
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    proposal, wave = make_sample_proposal()
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        plain_dir,
        proposal,
        wave,
        "change/chg-018-w0",
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_commits_pushes_and_creates_pr_for_dirty_wave_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: Branch dirty commita, faz push ao `origin` e cria PR via `gh`."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text(
        "def run() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/99\n",
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == "https://github.com/org/repo/pull/99"
    assert error == ""
    assert run_git(repo_dir, "status", "--porcelain").stdout.strip() == ""
    head_msg = run_git(repo_dir, "log", "-1", "--pretty=%s").stdout.strip()
    assert head_msg == "feat(spec-lifecycle): implement CHG-018 wave 0"
    origin_sha = run_git(origin_dir, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    local_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    assert origin_sha == local_sha

    list_calls = [cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "list"]]
    create_calls = [
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    ]
    assert len(list_calls) == 1
    assert len(create_calls) == 1
    create_cmd = create_calls[0]
    assert "--head" in create_cmd
    assert create_cmd[create_cmd.index("--head") + 1] == branch
    assert "--title" in create_cmd
    assert "--body" in create_cmd


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_reuses_existing_open_pr_without_creating_duplicate(
    tmp_path: Path,
) -> None:
    """Business Rule: PR aberto existente é reutilizado sem chamar `gh pr create`."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout=json.dumps([{"url": "https://github.com/org/repo/pull/42"}]),
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == "https://github.com/org/repo/pull/42"
    assert error == ""
    create_calls = [
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    ]
    assert create_calls == []


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_returns_pending_message_when_clean_and_not_ahead(
    tmp_path: Path,
) -> None:
    """Business Rule: Árvore limpa sem commits além de `origin/main` não abre PR."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_surfaces_git_push_error_without_creating_pr(
    tmp_path: Path,
) -> None:
    """Business Rule: Falha no `git push` retorna erro e não chama `gh pr create`."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 4\n", encoding="utf-8")
    run_git(
        repo_dir,
        "remote",
        "set-url",
        "origin",
        str(tmp_path / "missing-origin.git"),
    )
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner()

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""
    assert cmd_runner.gh_calls == []


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_surfaces_gh_pr_list_failure_without_creating_pr(
    tmp_path: Path,
) -> None:
    """Business Rule: Falha em `gh pr list` retorna erro e não chama `gh pr create`."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 5\n", encoding="utf-8")
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="",
        pr_list_stderr="gh api rate limit exceeded",
        pr_list_returncode=1,
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert "gh api rate limit exceeded" in error
    create_calls = [
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    ]
    assert create_calls == []


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_surfaces_gh_pr_create_stderr_without_masking(
    tmp_path: Path,
) -> None:
    """Business Rule: Falha de `gh pr create` expõe `stderr` sem mascarar."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 3\n", encoding="utf-8")
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="",
        pr_create_stderr="HTTP 403: resource not accessible by token",
        pr_create_returncode=1,
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert "HTTP 403: resource not accessible by token" in error


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_fails_when_gh_pr_create_stdout_lacks_url(
    tmp_path: Path,
) -> None:
    """Business Rule: `gh pr create` com exit 0 mas sem URL retorna erro explícito."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 6\n", encoding="utf-8")
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="PR criado sem link\n",
        pr_create_returncode=0,
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == ""
    assert error.strip() != ""


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_pushes_existing_local_commit_when_tree_is_clean(
    tmp_path: Path,
) -> None:
    """Business Rule: Commit ahead com árvore limpa faz push e cria PR."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "already_committed.py").write_text("DONE = True\n", encoding="utf-8")
    run_git(repo_dir, "add", "already_committed.py")
    run_git(repo_dir, "commit", "-m", "feat: local wave work")
    local_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/99\n",
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == "https://github.com/org/repo/pull/99"
    assert error == ""
    assert run_git(repo_dir, "rev-parse", "HEAD").stdout.strip() == local_sha
    origin_sha = run_git(origin_dir, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    assert origin_sha == local_sha
    create_calls = [
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    ]
    assert len(create_calls) == 1


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_supports_master_base_branch_without_main(
    tmp_path: Path,
) -> None:
    """Business Rule: Repo com base `master` (sem `main`) publica commit ahead."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(
        tmp_path,
        default_branch="master",
    )
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "master_wave.py").write_text("OK = True\n", encoding="utf-8")
    run_git(repo_dir, "add", "master_wave.py")
    run_git(repo_dir, "commit", "-m", "feat: master base wave")
    local_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    proposal, wave = make_sample_proposal(wave_number=0)
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/99\n",
    )

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
    )

    assert pr_url == "https://github.com/org/repo/pull/99"
    assert error == ""
    origin_sha = run_git(origin_dir, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    assert origin_sha == local_sha
    create_calls = [
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    ]
    assert len(create_calls) == 1


@pytest.mark.spec("REQ-LC-02")
def test_run_change_wave_dry_run_skips_git_and_gh_callbacks(tmp_path: Path) -> None:
    """Business Rule: Em dry-run sem callbacks, retorna campos de PR vazios."""
    hub_dir, _spoke_dir, change_path = setup_approved_hub_and_spoke(tmp_path)
    runner = FakeWaveRunner(exit_code=0)

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        live_execution=False,
        enforce_fail_first=False,
        runner=runner,
        sync_workspace=False,
    )

    assert result["blocked"] is False
    assert result["branch"] == "change/chg-018-w1"
    assert result["pr_url"] == ""
    assert result["pr_error"] == ""
    assert runner.called is True


@pytest.mark.spec("REQ-LC-02")
def test_run_change_wave_blocks_when_branch_preparer_fails(tmp_path: Path) -> None:
    """Business Rule: Falha no `branch_preparer` bloqueia antes de rodar o runner."""
    hub_dir, spoke_dir, change_path = setup_approved_hub_and_spoke(tmp_path)
    runner = FakeWaveRunner(exit_code=0)
    preparer = RecordingBranchPreparer(result=(False, "erro ao preparar branch"))
    publisher = RecordingPrPublisher()

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
        sync_workspace=False,
        branch_preparer=preparer,
        pr_publisher=publisher,
    )

    assert result["blocked"] is True
    assert result["branch"] == "change/chg-018-w1"
    assert "erro ao preparar branch" in result["gate_waiting"]
    assert preparer.calls == [(spoke_dir, "change/chg-018-w1")]
    assert runner.called is False
    assert publisher.calls == []


@pytest.mark.spec("REQ-LC-02")
def test_run_change_wave_publishes_pr_when_branch_ok_and_runner_succeeds(
    tmp_path: Path,
) -> None:
    """Business Rule: Branch OK e `exit_code == 0` chamam `pr_publisher`."""
    hub_dir, spoke_dir, change_path = setup_approved_hub_and_spoke(tmp_path)
    runner = FakeWaveRunner(exit_code=0)
    preparer = RecordingBranchPreparer(result=(True, ""))
    publisher = RecordingPrPublisher(
        result=("https://github.com/org/demo-spoke/pull/77", "")
    )

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
        sync_workspace=False,
        branch_preparer=preparer,
        pr_publisher=publisher,
    )

    assert result["blocked"] is False
    assert result["branch"] == "change/chg-018-w1"
    assert result["pr_url"] == "https://github.com/org/demo-spoke/pull/77"
    assert result["pr_error"] == ""
    assert preparer.calls == [(spoke_dir, "change/chg-018-w1")]
    assert runner.called is True
    assert len(publisher.calls) == 1
    assert publisher.calls[0][0] == spoke_dir
    assert publisher.calls[0][3] == "change/chg-018-w1"


@pytest.mark.spec("REQ-LC-02")
def test_run_change_wave_skips_pr_publisher_when_runner_fails(tmp_path: Path) -> None:
    """Business Rule: Com `exit_code != 0`, `run_change_wave` omite `pr_publisher`."""
    hub_dir, _spoke_dir, change_path = setup_approved_hub_and_spoke(tmp_path)
    runner = FakeWaveRunner(exit_code=1, output="gate failed")
    preparer = RecordingBranchPreparer(result=(True, ""))
    publisher = RecordingPrPublisher()

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
        sync_workspace=False,
        branch_preparer=preparer,
        pr_publisher=publisher,
    )

    assert result["blocked"] is False
    assert result["exit_code"] == 1
    assert result["branch"] == "change/chg-018-w1"
    assert result["pr_url"] == ""
    assert result["pr_error"] == ""
    assert runner.called is True
    assert publisher.calls == []


@pytest.mark.spec("REQ-LC-02")
def test_is_final_execution_wave_single_wave_returns_true() -> None:
    """Business Rule: Proposta com onda única é tratada como onda final."""
    proposal = make_multi_wave_proposal(["PENDING"])
    assert is_final_execution_wave(proposal, proposal.execution_waves[0]) is True


@pytest.mark.spec("REQ-LC-02")
def test_is_final_execution_wave_intermediate_wave_returns_false() -> None:
    """Business Rule: Onda não é final quando existe outra onda `PENDING`."""
    proposal = make_multi_wave_proposal(["PENDING", "PENDING"])
    assert is_final_execution_wave(proposal, proposal.execution_waves[0]) is False


@pytest.mark.spec("REQ-LC-02")
def test_is_final_execution_wave_last_wave_when_others_frozen_returns_true() -> None:
    """Business Rule: Onda é final quando todas as demais estão em estado concluído."""
    proposal = make_multi_wave_proposal(["FROZEN", "PENDING"])
    assert is_final_execution_wave(proposal, proposal.execution_waves[1]) is True


@pytest.mark.spec("REQ-LC-02")
def test_is_final_execution_wave_empty_waves_returns_false() -> None:
    """Business Rule: Proposta sem ondas nunca trata onda externa como final."""
    proposal = make_multi_wave_proposal([])
    orphan_wave = ExecutionWave(
        wave=0,
        capability="spec-lifecycle",
        repo="org/demo-spoke",
        requirements=["REQ-LC-01"],
        depends_on=[],
        status="PENDING",
    )
    assert is_final_execution_wave(proposal, orphan_wave) is False


@pytest.mark.spec("REQ-LC-02")
def test_is_final_execution_wave_missing_wave_returns_false() -> None:
    """Business Rule: Onda ausente de `execution_waves` retorna False mesmo com FROZEN."""
    proposal = make_multi_wave_proposal(["FROZEN"])
    missing_wave = ExecutionWave(
        wave=99,
        capability="spec-lifecycle",
        repo="org/demo-spoke",
        requirements=["REQ-LC-01"],
        depends_on=[],
        status="PENDING",
    )
    assert is_final_execution_wave(proposal, missing_wave) is False


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize(
    ("issue_url", "expected"),
    [
        (
            "https://github.com/eduardosan/harness-spec-hub/issues/120",
            "eduardosan/harness-spec-hub",
        ),
        (
            "https://github.com/eduardosan/harness-spec-hub.git/issues/120",
            "eduardosan/harness-spec-hub",
        ),
        (
            "https://github.com/eduardosan/harness-spec-hub/issues/120?foo=bar",
            "eduardosan/harness-spec-hub",
        ),
        (
            "https://github.com/eduardosan/harness-spec-hub/issues/120#issuecomment-1",
            "eduardosan/harness-spec-hub",
        ),
        ("https://evil.example/github.com/owner/repo/issues/120", ""),
        ("https://fakegithub.com/owner/repo/issues/120", ""),
        ("https://github.com/owner/repo/issues/120abc", ""),
        ("", ""),
        ("   ", ""),
        ("https://example.com/not-a-github-issue", ""),
        ("not-a-url", ""),
    ],
)
def test_extract_repo_slug_from_issue_url_parses_valid_and_invalid_urls(
    issue_url: str,
    expected: str,
) -> None:
    """Business Rule: Extrai `owner/repo` de URL de issue GitHub ou string vazia."""
    assert extract_repo_slug_from_issue_url(issue_url) == expected


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize(
    ("issue_ref", "tracking_issue", "tracking_issue_url", "hub_repo", "expected"),
    [
        (
            "120",
            None,
            "",
            "eduardosan/harness-spec-hub",
            "eduardosan/harness-spec-hub#120",
        ),
        (
            "eduardosan/outro#55",
            None,
            "",
            "eduardosan/harness-spec-hub",
            "eduardosan/outro#55",
        ),
        (
            None,
            120,
            "https://github.com/eduardosan/harness-spec-hub/issues/120",
            None,
            "eduardosan/harness-spec-hub#120",
        ),
        (
            None,
            120,
            "",
            "eduardosan/harness-spec-hub",
            "eduardosan/harness-spec-hub#120",
        ),
        (None, 120, "", None, "#120"),
        (
            None,
            120,
            "",
            "eduardosan/harness-spec-hub.git/",
            "eduardosan/harness-spec-hub#120",
        ),
        ("GH-120", None, "", "eduardosan/harness-spec-hub", "GH-120"),
        (None, 0, "", None, ""),
        (
            None,
            0,
            "https://github.com/eduardosan/harness-spec-hub/issues/0",
            "eduardosan/harness-spec-hub",
            "",
        ),
        (None, -1, "", None, ""),
        (
            None,
            -1,
            "https://github.com/eduardosan/harness-spec-hub/issues/120",
            "eduardosan/harness-spec-hub",
            "",
        ),
        (None, None, "", None, ""),
    ],
)
def test_resolve_wave_issue_reference_resolves_cross_repo_precedence(
    issue_ref: str | None,
    tracking_issue: int | None,
    tracking_issue_url: str,
    hub_repo: str | None,
    expected: str,
) -> None:
    """Business Rule: Resolve referência cross-repo preservando slug explícito."""
    proposal, _wave = make_sample_proposal(issue_ref=issue_ref)
    resolved = resolve_wave_issue_reference(
        proposal,
        tracking_issue=tracking_issue,
        tracking_issue_url=tracking_issue_url,
        hub_repo=hub_repo,
    )
    assert resolved == expected


@pytest.mark.spec("REQ-LC-02")
def test_build_wave_pr_body_intermediate_wave_uses_refs_without_closing_keywords(
) -> None:
    """Business Rule: Onda intermediária usa `Refs` sem `Closes` nem `Fixes`."""
    proposal, wave = make_sample_proposal(change_type="feature", issue_ref=None)

    body = build_wave_pr_body(
        proposal,
        wave,
        "change/chg-018-w0",
        is_final_wave=False,
        issue_ref_override="eduardosan/harness-spec-hub#120",
    )

    assert "Refs eduardosan/harness-spec-hub#120" in body
    assert "Closes " not in body
    assert "Fixes " not in body


@pytest.mark.spec("REQ-LC-02")
def test_build_wave_pr_body_final_feature_wave_uses_closes_keyword() -> None:
    """Business Rule: Última onda de feature usa `Closes <slug>#<num>`."""
    proposal, wave = make_sample_proposal(change_type="feature", issue_ref=None)

    body = build_wave_pr_body(
        proposal,
        wave,
        "change/chg-018-w0",
        is_final_wave=True,
        issue_ref_override="eduardosan/harness-spec-hub#120",
    )

    assert "Closes eduardosan/harness-spec-hub#120" in body
    assert "Refs " not in body
    assert "Fixes " not in body


@pytest.mark.spec("REQ-LC-02")
def test_build_wave_pr_body_final_bug_wave_uses_fixes_keyword() -> None:
    """Business Rule: Última onda de bug usa `Fixes <slug>#<num>`."""
    proposal, wave = make_sample_proposal(
        change_id="BUG-042",
        change_type="bug",
        issue_ref=None,
    )

    body = build_wave_pr_body(
        proposal,
        wave,
        "change/bug-042-w0",
        is_final_wave=True,
        issue_ref_override="eduardosan/harness-spec-hub#120",
    )

    assert "Fixes eduardosan/harness-spec-hub#120" in body
    assert "Refs " not in body
    assert "Closes " not in body


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_closes_tracking_issue_on_final_wave(tmp_path: Path) -> None:
    """Business Rule: Onda única/final fecha `tracking_issue` cross-repo no PR."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 10\n", encoding="utf-8")
    proposal = make_multi_wave_proposal(["PENDING"], issue_ref=None)
    wave = proposal.execution_waves[0]
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/101\n",
    )
    tracking_url = "https://github.com/eduardosan/harness-spec-hub/issues/120"

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
        tracking_issue=120,
        tracking_issue_url=tracking_url,
    )

    assert pr_url == "https://github.com/org/repo/pull/101"
    assert error == ""
    create_cmd = next(
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    )
    body = create_cmd[create_cmd.index("--body") + 1]
    assert "Closes eduardosan/harness-spec-hub#120" in body
    assert "Refs " not in body


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_fixes_tracking_issue_on_final_bug_wave(
    tmp_path: Path,
) -> None:
    """Business Rule: Onda final de bug usa `Fixes <slug>#<num>` no corpo do PR."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/bug-042-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "bugfix.py").write_text("FIXED = True\n", encoding="utf-8")
    proposal = make_multi_wave_proposal(
        ["PENDING"],
        change_id="BUG-042",
        change_type="bug",
        issue_ref=None,
    )
    wave = proposal.execution_waves[0]
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/103\n",
    )
    tracking_url = "https://github.com/eduardosan/harness-spec-hub/issues/120"

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
        tracking_issue=120,
        tracking_issue_url=tracking_url,
    )

    assert pr_url == "https://github.com/org/repo/pull/103"
    assert error == ""
    create_cmd = next(
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    )
    body = create_cmd[create_cmd.index("--body") + 1]
    assert "Fixes eduardosan/harness-spec-hub#120" in body
    assert "Refs " not in body
    assert "Closes " not in body


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_refs_tracking_issue_when_other_wave_pending(
    tmp_path: Path,
) -> None:
    """Business Rule: Com outra onda `PENDING`, PR referencia issue sem fechá-la."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    branch = "change/chg-018-w0"
    run_git(repo_dir, "checkout", "-b", branch)
    (repo_dir / "feature.py").write_text("VALUE = 11\n", encoding="utf-8")
    proposal = make_multi_wave_proposal(["PENDING", "PENDING"], issue_ref=None)
    wave = proposal.execution_waves[0]
    cmd_runner = RecordingGhRunner(
        pr_list_stdout="[]",
        pr_create_stdout="https://github.com/org/repo/pull/102\n",
    )
    tracking_url = "https://github.com/eduardosan/harness-spec-hub/issues/120"

    pr_url, error = publish_wave_pr(
        repo_dir,
        proposal,
        wave,
        branch,
        cmd_runner=cmd_runner,
        tracking_issue=120,
        tracking_issue_url=tracking_url,
    )

    assert pr_url == "https://github.com/org/repo/pull/102"
    assert error == ""
    create_cmd = next(
        cmd for cmd in cmd_runner.gh_calls if cmd[:3] == ["gh", "pr", "create"]
    )
    body = create_cmd[create_cmd.index("--body") + 1]
    assert "Refs eduardosan/harness-spec-hub#120" in body
    assert "Closes " not in body


@pytest.mark.spec("REQ-LC-02")
def test_publish_wave_pr_if_enabled_forwards_tracking_issue_and_hub_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: Repassa `tracking_issue`, URL e `hub_repo` a `publish_wave_pr`."""
    hub_dir, spoke_dir, change_path = setup_approved_hub_and_spoke(tmp_path)
    run_git(hub_dir, "init", "-b", "main")
    run_git(
        hub_dir,
        "remote",
        "add",
        "origin",
        "https://github.com/eduardosan/harness-spec-hub.git",
    )
    tracking_url = "https://github.com/eduardosan/harness-spec-hub/issues/120"
    record_tracking_issue_in_frontmatter(change_path, 120, tracking_url)
    proposal = load_change_proposal(change_path)
    wave = proposal.execution_waves[0]
    recorder = RecordingPublishWavePr()
    monkeypatch.setattr(
        "harness_state.change_orchestrator.publish_wave_pr",
        recorder,
    )

    pr_url, pr_error = publish_wave_pr_if_enabled(
        spoke_dir=spoke_dir,
        proposal=proposal,
        wave=wave,
        branch="change/chg-018-w1",
        exit_code=0,
        live_execution=True,
        pr_publisher=None,
        change_path=change_path,
        spec_hub_dir=hub_dir,
    )

    assert pr_url == "https://github.com/org/demo-spoke/pull/88"
    assert pr_error == ""
    assert len(recorder.calls) == 1
    _args, kwargs = recorder.calls[0]
    assert kwargs["tracking_issue"] == 120
    assert kwargs["tracking_issue_url"] == tracking_url
    assert kwargs["hub_repo"] == "eduardosan/harness-spec-hub"


class TimeoutOnFetchGitRunner:
    """Wrapper de `run_git_command` que dispara timeout apenas em `git fetch`."""

    def __init__(
        self,
        real_runner: Any,
    ) -> None:
        """Configura o executor real usado para comandos diferentes de `fetch`.

        Args:
            real_runner: Implementação real de `run_git_command`.
        """
        self.real_runner = real_runner
        self.fetch_called = False

    def __call__(
        self,
        spoke_dir: Path,
        args: list[str],
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        """Simula `TimeoutExpired` em `['fetch', 'origin']` e delega o restante."""
        if args == ["fetch", "origin"]:
            self.fetch_called = True
            raise subprocess.TimeoutExpired(cmd=["git", *args], timeout=timeout)
        return self.real_runner(spoke_dir, args, timeout=timeout)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize("default_branch", ["main", "master"])
def test_resolve_new_branch_base_ref_fetches_and_returns_origin_default(
    tmp_path: Path,
    default_branch: str,
) -> None:
    """Business Rule: Com `origin` e tree limpa, faz fetch e retorna ref remota."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(
        tmp_path,
        default_branch=default_branch,
    )
    stale_sha = run_git(
        repo_dir,
        "rev-parse",
        f"refs/remotes/origin/{default_branch}",
    ).stdout.strip()
    new_origin_sha = advance_bare_origin(
        tmp_path,
        origin_dir,
        default_branch=default_branch,
    )
    assert new_origin_sha != stale_sha

    base_ref = resolve_new_branch_base_ref(repo_dir)

    assert base_ref == f"origin/{default_branch}"
    fetched_sha = run_git(
        repo_dir,
        "rev-parse",
        f"refs/remotes/origin/{default_branch}",
    ).stdout.strip()
    assert fetched_sha == new_origin_sha
    assert run_git(repo_dir, "rev-parse", base_ref).stdout.strip() == new_origin_sha


@pytest.mark.spec("REQ-LC-02")
def test_resolve_new_branch_base_ref_prefers_origin_head_over_origin_main(
    tmp_path: Path,
) -> None:
    """Business Rule: `origin/HEAD` tem precedência sobre `origin/main`."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(
        tmp_path,
        default_branch="main",
    )
    run_git(repo_dir, "push", "origin", "HEAD:refs/heads/master")
    run_git(repo_dir, "fetch", "origin")
    run_git(repo_dir, "remote", "set-head", "origin", "master")

    base_ref = resolve_new_branch_base_ref(repo_dir)

    assert base_ref == "origin/master"


@pytest.mark.spec("REQ-LC-02")
def test_resolve_new_branch_base_ref_uses_cached_origin_main_when_fetch_fails(
    tmp_path: Path,
) -> None:
    """Business Rule: Fetch offline reutiliza `origin/main` já existente em cache."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    run_git(
        repo_dir,
        "remote",
        "set-url",
        "origin",
        str(tmp_path / "missing-origin.git"),
    )

    base_ref = resolve_new_branch_base_ref(repo_dir)

    assert base_ref == "origin/main"


@pytest.mark.spec("REQ-LC-02")
def test_resolve_new_branch_base_ref_tolerates_fetch_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Business Rule: `TimeoutExpired` no `git fetch` não propaga erro."""
    repo_dir, _origin_dir = init_git_repo_with_bare_origin(tmp_path)
    timeout_runner = TimeoutOnFetchGitRunner(run_git_command)
    monkeypatch.setattr("harness_state.spec.wave_pr.run_git_command", timeout_runner)

    base_ref = resolve_new_branch_base_ref(repo_dir)

    assert timeout_runner.fetch_called is True
    assert base_ref == "origin/main"


@pytest.mark.spec("REQ-LC-02")
def test_resolve_new_branch_base_ref_returns_empty_without_origin_remote(
    tmp_path: Path,
) -> None:
    """Business Rule: Sem remote `origin`, retorna string vazia sem erro."""
    repo_dir = tmp_path / "spoke"
    init_git_repo_with_main(repo_dir)

    assert resolve_new_branch_base_ref(repo_dir) == ""


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize("dirty_kind", ["modified", "untracked"])
def test_resolve_new_branch_base_ref_returns_empty_when_working_tree_is_dirty(
    tmp_path: Path,
    dirty_kind: str,
) -> None:
    """Business Rule: Working tree suja retorna string vazia para fallback em HEAD."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    advance_bare_origin(tmp_path, origin_dir)
    make_dirty_working_tree(repo_dir, dirty_kind)

    assert resolve_new_branch_base_ref(repo_dir) == ""


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_creates_new_wave_from_latest_origin_main(
    tmp_path: Path,
) -> None:
    """Business Rule: Nova branch de onda nasce do `origin/main` após `git fetch`."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    run_git(repo_dir, "checkout", "-b", "change/chg-018-w0")
    (repo_dir / "wave0.py").write_text("WAVE = 0\n", encoding="utf-8")
    run_git(repo_dir, "add", "wave0.py")
    run_git(repo_dir, "commit", "-m", "feat: wave 0 work")
    w0_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    new_origin_sha = advance_bare_origin(tmp_path, origin_dir)

    ok, error = ensure_wave_branch(repo_dir, "change/chg-018-w1")

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == "change/chg-018-w1"
    head_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    fetched_sha = run_git(
        repo_dir,
        "rev-parse",
        "refs/remotes/origin/main",
    ).stdout.strip()
    assert fetched_sha == new_origin_sha
    assert head_sha == new_origin_sha
    assert head_sha != w0_sha
    assert (repo_dir / "merged_wave0.py").exists() is True
    tracking_proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "config",
            "--get",
            "branch.change/chg-018-w1.merge",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracking_proc.returncode != 0
    assert tracking_proc.stdout.strip() == ""


@pytest.mark.spec("REQ-LC-02")
def test_ensure_wave_branch_uses_head_without_origin_remote(tmp_path: Path) -> None:
    """Business Rule: Sem remote `origin`, cria a nova branch a partir de `HEAD`."""
    repo_dir = tmp_path / "spoke"
    init_git_repo_with_main(repo_dir)
    run_git(repo_dir, "checkout", "-b", "change/chg-018-w0")
    (repo_dir / "wave0.py").write_text("WAVE = 0\n", encoding="utf-8")
    run_git(repo_dir, "add", "wave0.py")
    run_git(repo_dir, "commit", "-m", "feat: wave 0 work")
    w0_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    ok, error = ensure_wave_branch(repo_dir, "change/chg-018-w1")

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == "change/chg-018-w1"
    assert run_git(repo_dir, "rev-parse", "HEAD").stdout.strip() == w0_sha


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.parametrize("dirty_kind", ["modified", "untracked"])
def test_ensure_wave_branch_preserves_dirty_tree_and_uses_head(
    tmp_path: Path,
    dirty_kind: str,
) -> None:
    """Business Rule: Com tree suja, cria branch de `HEAD` sem descartar mudanças."""
    repo_dir, origin_dir = init_git_repo_with_bare_origin(tmp_path)
    run_git(repo_dir, "checkout", "-b", "change/chg-018-w0")
    (repo_dir / "wave0.py").write_text("WAVE = 0\n", encoding="utf-8")
    run_git(repo_dir, "add", "wave0.py")
    run_git(repo_dir, "commit", "-m", "feat: wave 0 work")
    w0_sha = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    advance_bare_origin(tmp_path, origin_dir)
    dirty_path, dirty_content = make_dirty_working_tree(repo_dir, dirty_kind)

    ok, error = ensure_wave_branch(repo_dir, "change/chg-018-w1")

    assert ok is True
    assert error == ""
    assert get_current_branch(repo_dir) == "change/chg-018-w1"
    assert run_git(repo_dir, "rev-parse", "HEAD").stdout.strip() == w0_sha
    assert dirty_path.read_text(encoding="utf-8") == dirty_content
