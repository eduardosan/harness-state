"""Sensor determinístico de Fail-First Proof (`Red → Green`) para features e bugs."""

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.sensors.drift_sensor import check_traceability

PYTHON_MARKER_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "pytest.ini",
    "setup.py",
    "setup.cfg",
    "tox.ini",
)


class PythonEnvironmentError(RuntimeError):
    """Erro levantado quando nenhum runtime pytest funcional está disponível."""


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


def is_executable_file(path: Path) -> bool:
    """Verifica se `path` é um arquivo regular com permissão de execução."""
    return path.is_file() and os.access(path, os.X_OK)


def resolve_env_shebang_target(tokens: list[str]) -> bool:
    """Valida o binário alvo de um shebang iniciado por `env`."""
    target = ""
    for token in tokens[1:]:
        if token.startswith("-"):
            continue
        target = token
        break
    if not target:
        return False
    target_path = Path(target)
    if target_path.is_absolute():
        return is_executable_file(target_path)
    return shutil.which(target) is not None


def has_resolvable_shebang_line(first_line: bytes) -> bool:
    """Interpreta uma linha `#!` e verifica se o interpretador pode ser executado."""
    shebang = first_line[2:].decode("utf-8", errors="replace").strip()
    try:
        parts = shlex.split(shebang)
    except ValueError:
        return False
    if not parts:
        return False
    interp = Path(parts[0])
    if interp.name == "env":
        return resolve_env_shebang_target(parts)
    return is_executable_file(interp)


def has_valid_executable_shebang(path: Path) -> bool:
    """Verifica se `path` existe, é executável e possui interpretador de shebang válido.

    Args:
        path: Caminho do executável ou script a validar.

    Returns:
        True quando o arquivo é executável e seu interpretador (se houver shebang)
        existe e é executável; False caso contrário.
    """
    if not is_executable_file(path):
        return False
    try:
        with path.open("rb") as handle:
            first_line = handle.readline()
    except OSError:
        return False
    if not first_line.startswith(b"#!"):
        return True
    return has_resolvable_shebang_line(first_line)


def is_python_repository(repo_dir: Path) -> bool:
    """Indica se `repo_dir` possui marcadores Python ou arquivos `.py` em `tests/`.

    Args:
        repo_dir: Diretório raiz candidato a repositório Python.

    Returns:
        True se houver arquivo marcador Python ou teste `.py` em `tests/`.
    """
    if not repo_dir.is_dir():
        return False
    if any((repo_dir / marker).is_file() for marker in PYTHON_MARKER_FILES):
        return True
    tests_dir = repo_dir / "tests"
    return tests_dir.is_dir() and any(tests_dir.rglob("*.py"))


def iter_pytest_candidates(repo_dir: Path) -> list[list[str]]:
    """Lista prefixos de comando pytest em ordem de preferência para `repo_dir`.

    Args:
        repo_dir: Diretório raiz do repositório spoke.

    Returns:
        Lista ordenada de prefixos de comando candidatos.
    """
    candidates: list[list[str]] = []
    venv_python = repo_dir / ".venv" / "bin" / "python"
    if is_executable_file(venv_python):
        candidates.append([str(venv_python), "-m", "pytest"])
    venv_pytest = repo_dir / ".venv" / "bin" / "pytest"
    if has_valid_executable_shebang(venv_pytest):
        candidates.append([str(venv_pytest)])
    if (repo_dir / "pyproject.toml").is_file() and shutil.which("uv"):
        candidates.append(["uv", "run", "pytest"])
    if shutil.which("pytest"):
        candidates.append(["pytest"])
    candidates.append([sys.executable, "-m", "pytest"])
    return candidates


def probe_pytest_command(
    cmd_prefix: list[str],
    repo_dir: Path,
    env: Mapping[str, str],
    timeout: float = 20.0,
) -> tuple[bool, str]:
    """Executa `<cmd_prefix> --version` para validar um runtime pytest candidato.

    Args:
        cmd_prefix: Prefixo de comando pytest a testar.
        repo_dir: Diretório de trabalho da execução.
        env: Variáveis de ambiente repassadas ao subprocesso.
        timeout: Tempo limite em segundos para o probe.

    Returns:
        Tupla `(True, output)` em caso de sucesso ou `(False, reason)` em caso de falha.
    """
    try:
        proc = subprocess.run(
            [*cmd_prefix, "--version"],
            cwd=repo_dir,
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    code, combined = normalize_runner_output(proc)
    if code == 0:
        return True, combined
    return False, f"exit={code}: {combined[:200]}"


def validate_python_test_environment(
    repo_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    probe: Callable[..., tuple[bool, str]] | None = None,
) -> list[str]:
    """Seleciona e valida o primeiro runtime pytest funcional para `repo_dir`.

    Args:
        repo_dir: Diretório raiz do repositório spoke.
        env: Mapeamento de ambiente opcional; usa `build_pytest_subprocess_env()` por padrão.
        probe: Função plugável opcional para testes (`probe(cmd, cwd=repo_dir)`).

    Returns:
        Prefixo de comando pytest validado.

    Raises:
        PythonEnvironmentError: Quando nenhum candidato existe ou todos falham no probe.
    """
    env_map = env if env is not None else build_pytest_subprocess_env()
    candidates = iter_pytest_candidates(repo_dir)
    if not candidates:
        raise PythonEnvironmentError(
            f"Nenhum candidato de pytest encontrado para '{repo_dir}'."
        )
    failures: list[str] = []
    for candidate in candidates:
        ok, detail = (
            probe(candidate, cwd=repo_dir)
            if probe is not None
            else probe_pytest_command(candidate, repo_dir, env_map)
        )
        if ok:
            return candidate
        failures.append(f"{' '.join(candidate)} -> {detail}")
    joined = "; ".join(failures)
    raise PythonEnvironmentError(
        f"Nenhum ambiente Python/pytest funcional encontrado em '{repo_dir}'. "
        f"Candidatos testados: {joined}"
    )


def resolve_pytest_command(
    repo_dir: Path, extra_args: list[str], *, validate: bool = True
) -> list[str]:
    """Resolve o comando pytest ideal para `repo_dir` (venv, `uv run`, PATH ou módulo).

    Args:
        repo_dir: Diretório raiz do repositório spoke.
        extra_args: Argumentos extras repassados ao `pytest`.
        validate: Quando True, executa probe `--version` para garantir runtime funcional.

    Returns:
        Lista de argumentos pronta para execução via `subprocess.run`.
    """
    if validate:
        prefix = validate_python_test_environment(repo_dir)
    else:
        candidates = iter_pytest_candidates(repo_dir)
        prefix = candidates[0] if candidates else [sys.executable, "-m", "pytest"]
    return [*prefix, *extra_args]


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
    exec_cmd = resolve_pytest_command(repo_dir, extra_args, validate=True)
    try:
        proc = subprocess.run(
            exec_cmd,
            cwd=repo_dir,
            env=build_pytest_subprocess_env(),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise PythonEnvironmentError(
            f"Falha ao executar pytest ({exec_cmd}): {exc}"
        ) from exc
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
