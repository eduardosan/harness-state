"""Sensor determinístico de Fail-First Proof (`Red → Green`) para features e bugs."""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.sensors.drift_sensor import check_traceability


@dataclass(slots=True)
class FailFirstProofResult:
    """Resultado completo da verificação Fail-First (`Red → Green`)."""

    req_ids: list[str]
    red_verified: bool
    green_verified: bool
    red_exit_code: int
    green_exit_code: int
    command: list[str] = field(default_factory=list)
    red_output: str = ""
    green_output: str = ""

    @property
    def passed(self) -> bool:
        """Retorna True somente quando `Red` falhou e `Green` passou."""
        return self.red_verified and self.green_verified


def find_spec_test_files(repo_dir: Path, req_ids: list[str]) -> list[Path]:
    """Localiza arquivos de teste únicos anotados com `@pytest.mark.spec` para `req_ids`."""
    if not req_ids:
        return []
    report = check_traceability(req_ids, repo_dir)
    unique_rel: set[str] = set()
    for refs in report.covered_reqs.values():
        for ref in refs:
            rel_path = ref.split("::", 1)[0].strip()
            if rel_path:
                unique_rel.add(rel_path)
    return sorted(repo_dir / rel for rel in unique_rel)


def normalize_runner_output(result: Any) -> tuple[int, str]:
    """Normaliza retorno de `subprocess.CompletedProcess` ou tupla `(code, output)`."""
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0]), str(result[1])
    stdout = getattr(result, "stdout", "") or ""
    stderr = getattr(result, "stderr", "") or ""
    combined = f"{stdout}\n{stderr}".strip()
    return int(getattr(result, "returncode", 1)), combined


def resolve_pytest_command(repo_dir: Path, extra_args: list[str]) -> list[str]:
    """Resolve o comando pytest ideal para `repo_dir` (venv, `uv run`, PATH ou módulo).

    Args:
        repo_dir: Diretório raiz do repositório spoke.
        extra_args: Argumentos extras repassados ao `pytest`.

    Returns:
        Lista de argumentos pronta para execução via `subprocess.run`.
    """
    venv_pytest = repo_dir / ".venv" / "bin" / "pytest"
    if venv_pytest.is_file():
        return [str(venv_pytest), *extra_args]
    if (repo_dir / "pyproject.toml").is_file() and shutil.which("uv"):
        return ["uv", "run", "pytest", *extra_args]
    if shutil.which("pytest"):
        return ["pytest", *extra_args]
    return [sys.executable, "-m", "pytest", *extra_args]


def build_pytest_subprocess_env() -> dict[str, str]:
    """Retorna cópia do ambiente sem `VIRTUAL_ENV` para evitar conflito no `uv run`."""
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    return env


def run_targeted_spec_pytest(
    repo_dir: Path,
    req_ids: list[str],
    runner: Callable[..., Any] | None = None,
) -> tuple[int, str, list[str]]:
    """Executa `pytest -q -m spec` restrito aos arquivos dos `req_ids`."""
    test_files = find_spec_test_files(repo_dir, req_ids)
    rel_files = [
        path.relative_to(repo_dir).as_posix()
        for path in test_files
        if path.is_relative_to(repo_dir)
    ]
    extra_args = ["-q", "-m", "spec", *rel_files]
    cmd = ["pytest", *extra_args]
    if runner is not None:
        code, output = normalize_runner_output(runner(cmd, cwd=repo_dir))
        return code, output, cmd
    exec_cmd = resolve_pytest_command(repo_dir, extra_args)
    proc = subprocess.run(
        exec_cmd,
        cwd=repo_dir,
        env=build_pytest_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    code, output = normalize_runner_output(proc)
    return code, output, exec_cmd


def verify_fail_first_red(
    repo_dir: Path,
    req_ids: list[str],
    runner: Callable[..., Any] | None = None,
) -> tuple[bool, int, str]:
    """Comprova que os testes `@pytest.mark.spec` existem e falham (`Red`, exit 1)."""
    report = check_traceability(req_ids, repo_dir)
    if report.missing_reqs:
        return (
            False,
            5,
            f"Requisitos sem teste @pytest.mark.spec: {report.missing_reqs}",
        )
    exit_code, output, _cmd = run_targeted_spec_pytest(
        repo_dir, req_ids, runner=runner
    )
    return exit_code == 1, exit_code, output


def verify_fail_first_green(
    repo_dir: Path,
    req_ids: list[str],
    runner: Callable[..., Any] | None = None,
) -> tuple[bool, int, str]:
    """Comprova que os testes `@pytest.mark.spec` passam (`Green`, exit 0)."""
    exit_code, output, _cmd = run_targeted_spec_pytest(
        repo_dir, req_ids, runner=runner
    )
    return exit_code == 0, exit_code, output
