"""Testes unitários e de subprocesso real para validação do ambiente Python/pytest (`REQ-AR-02`)."""

import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from harness_state.models import SubTask
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.roles import AgentRole
from harness_state.sensors import fail_first


def write_script(path: Path, content: str, mode: int = 0o755) -> Path:
    """Cria arquivo de script em `path` com permissões POSIX explícitas.

    Args:
        path: Caminho completo do arquivo de script.
        content: Conteúdo textual do script.
        mode: Bits de permissão aplicados via `chmod`.

    Returns:
        O caminho `path` após gravação e aplicação de permissão.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def write_sample_change(base_dir: Path) -> Path:
    """Grava Change Proposal mínimo para testes de pipeline do coder.

    Args:
        base_dir: Diretório onde o arquivo Markdown será criado.

    Returns:
        Caminho do arquivo de mudança gerado.
    """
    change_path = base_dir / "CHG-ENV-001.md"
    change_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-ENV-001\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: quality-gates\n"
        "affected_capabilities:\n"
        "- capability: quality-gates\n"
        "  role: upstream-contract\n"
        "  requirements:\n"
        "  - REQ-AR-02\n"
        "---\n\n# Env validation\n",
        encoding="utf-8",
    )
    return change_path


def always_fail_probe(cmd: list[str], cwd: Path) -> tuple[bool, str]:
    """Probe determinístico que sempre reprova o candidato com motivo `boom`.

    Args:
        cmd: Comando pytest candidato sob verificação.
        cwd: Diretório do repositório spoke.

    Returns:
        Tupla `(False, "boom")` simulando falha em todos os candidatos.
    """
    del cmd, cwd
    return (False, "boom")


def assert_working_pytest_command(cmd_with_extra: list[str], extra_count: int) -> None:
    """Executa `--version` no comando resolvido para comprovar fallback funcional.

    Args:
        cmd_with_extra: Lista completa retornada por `resolve_pytest_command`.
        extra_count: Quantidade de argumentos extras ao final de `cmd_with_extra`.
    """
    prefix = cmd_with_extra[:-extra_count] if extra_count else cmd_with_extra
    proc = subprocess.run(
        [*prefix, "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    combined = f"{proc.stdout}\n{proc.stderr}".lower()
    assert proc.returncode == 0, combined
    assert "pytest" in combined


class RecordingRoleStub:
    """Stub determinístico que registra todos os papéis acionados no pipeline."""

    def __init__(self) -> None:
        """Inicializa lista vazia de papéis observados."""
        self.roles_seen: list[AgentRole] = []

    def __call__(self, role: AgentRole, _brief: str, _dir: Path) -> str:
        """Registra o papel chamado e retorna confirmação sintética.

        Args:
            role: Papel de agente invocado pelo pipeline.
            _brief: Brief gerado para o papel.
            _dir: Diretório do repositório spoke.

        Returns:
            Texto simples indicando conclusão do papel.
        """
        self.roles_seen.append(role)
        return f"done:{role.value}"


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_rejects_broken_venv_pytest_shebang(tmp_path: Path) -> None:
    """Business Rule: `.venv/bin/pytest` com shebang quebrado deve ser rejeitado com fallback funcional."""
    venv_pytest = write_script(
        tmp_path / ".venv" / "bin" / "pytest",
        "#!/nonexistent/python3.99\nexit 0\n",
        mode=0o755,
    )

    resolved = fail_first.resolve_pytest_command(tmp_path, ["-q"])

    assert resolved[0] != str(venv_pytest)
    assert_working_pytest_command(resolved, extra_count=1)


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_rejects_non_executable_venv_pytest(tmp_path: Path) -> None:
    """Business Rule: `.venv/bin/pytest` sem permissão de execução deve ser rejeitado com fallback funcional."""
    venv_pytest = write_script(
        tmp_path / ".venv" / "bin" / "pytest",
        "#!/bin/sh\nexit 0\n",
        mode=0o644,
    )

    resolved = fail_first.resolve_pytest_command(tmp_path, ["-q"])

    assert resolved[0] != str(venv_pytest)
    assert_working_pytest_command(resolved, extra_count=1)


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_rejects_broken_venv_python_symlink(tmp_path: Path) -> None:
    """Business Rule: `.venv/bin/python` com symlink quebrado deve ser rejeitado com fallback funcional."""
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.symlink_to("/nonexistent/python3")

    assert venv_python.is_symlink()
    assert not venv_python.exists()

    resolved = fail_first.resolve_pytest_command(tmp_path, ["-q"])

    assert resolved[0] != str(venv_python)
    assert_working_pytest_command(resolved, extra_count=1)


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_rejects_venv_pytest_failing_version_probe(
    tmp_path: Path,
) -> None:
    """Business Rule: `.venv/bin/pytest` executável que falha no `--version` com ModuleNotFoundError deve sofrer fallback."""
    venv_pytest = write_script(
        tmp_path / ".venv" / "bin" / "pytest",
        '#!/bin/sh\necho "ModuleNotFoundError: No module named \'pytest\'" >&2\nexit 1\n',
        mode=0o755,
    )

    assert fail_first.has_valid_executable_shebang(venv_pytest) is True

    resolved = fail_first.resolve_pytest_command(tmp_path, ["-q"])

    assert resolved[0] != str(venv_pytest)
    assert_working_pytest_command(resolved, extra_count=1)


@pytest.mark.spec("REQ-AR-02")
def test_resolve_pytest_uses_healthy_venv_python_when_venv_pytest_shebang_is_broken(
    tmp_path: Path,
) -> None:
    """Business Rule: Com `.venv/bin/python` saudável e `.venv/bin/pytest` quebrado, deve selecionar `[venv_python, '-m', 'pytest']`."""
    venv_bin = tmp_path / ".venv" / "bin"
    venv_python = write_script(
        venv_bin / "python",
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        mode=0o755,
    )
    write_script(
        venv_bin / "pytest",
        "#!/nonexistent/python3.99\nexit 0\n",
        mode=0o755,
    )

    resolved = fail_first.resolve_pytest_command(tmp_path, ["-q"])
    validated = fail_first.validate_python_test_environment(tmp_path)

    assert resolved == [str(venv_python), "-m", "pytest", "-q"]
    assert validated == [str(venv_python), "-m", "pytest"]


@pytest.mark.spec("REQ-AR-02")
def test_validate_python_test_environment_lists_all_candidates_on_failure(
    tmp_path: Path,
) -> None:
    """Business Rule: Quando todos os candidatos falham, lança PythonEnvironmentError listando cada candidato e motivo."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    error_cls = fail_first.PythonEnvironmentError

    with pytest.raises(error_cls) as exc_info:
        fail_first.validate_python_test_environment(tmp_path, probe=always_fail_probe)

    message = str(exc_info.value)
    assert "boom" in message
    assert sys.executable in message
    assert "pytest" in message


@pytest.mark.spec("REQ-AR-02")
def test_fail_first_red_and_green_e2e_survive_broken_venv_pytest(
    tmp_path: Path,
) -> None:
    """Business Rule: Fluxo real Red->Green conclui com fallback mesmo com `.venv/bin/pytest` quebrado."""
    spoke_dir = tmp_path / "spoke"
    venv_pytest = write_script(
        spoke_dir / ".venv" / "bin" / "pytest",
        "#!/nonexistent/python3.99\nexit 0\n",
        mode=0o755,
    )
    test_file = spoke_dir / "tests" / "test_sample.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-E2E-1")\n'
        "def test_sample() -> None:\n"
        "    assert False\n",
        encoding="utf-8",
    )

    exit_code, output, exec_cmd = fail_first.run_targeted_spec_pytest(
        spoke_dir, ["REQ-E2E-1"]
    )
    assert exit_code == 1
    assert exec_cmd[0] != str(venv_pytest)
    assert "test_sample" in output

    red_ok, red_code, _red_out = fail_first.verify_fail_first_red(
        spoke_dir, ["REQ-E2E-1"]
    )
    assert red_ok is True
    assert red_code == 1

    test_file.write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-E2E-1")\n'
        "def test_sample() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )

    green_ok, green_code, _green_out = fail_first.verify_fail_first_green(
        spoke_dir, ["REQ-E2E-1"]
    )
    assert green_ok is True
    assert green_code == 0


@pytest.mark.spec("REQ-AR-02")
def test_execute_role_pipeline_preflight_aborts_before_invoking_roles(
    tmp_path: Path,
) -> None:
    """Business Rule: execute_role_pipeline valida ambiente Python antes de chamar qualquer papel e aborta com PythonEnvironmentError."""
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir()
    (spoke_dir / "pyproject.toml").write_text(
        "[project]\nname = 'broken'\n", encoding="utf-8"
    )
    change_path = write_sample_change(tmp_path)
    role_stub = RecordingRoleStub()
    runner = PydanticCoderRunner(
        role_executor=role_stub,
        enforce_fail_first=True,
        pytest_runner=None,
    )
    task = SubTask(id="CHG-ENV-001-W1", repo="org/spoke", wave=1, branch="fix/env")
    error_cls = fail_first.PythonEnvironmentError

    with (
        patch(
            "harness_state.runtimes.pydantic_coder.validate_python_test_environment",
            side_effect=error_cls("No working pytest found"),
        ),
        pytest.raises(error_cls, match="No working pytest found"),
    ):
        runner.execute_role_pipeline(task, change_path, spoke_dir)

    assert role_stub.roles_seen == []


@pytest.mark.spec("REQ-AR-02")
def test_has_valid_executable_shebang_covers_all_cases(tmp_path: Path) -> None:
    """Business Rule: has_valid_executable_shebang aprova somente arquivo existente, executável e com interpretador resolvível."""
    valid_script = write_script(
        tmp_path / "valid.sh", "#!/bin/sh\nexit 0\n", mode=0o755
    )
    missing_script = tmp_path / "missing.sh"
    non_exec_script = write_script(
        tmp_path / "non_exec.sh", "#!/bin/sh\nexit 0\n", mode=0o644
    )
    broken_abs = write_script(
        tmp_path / "broken_abs.sh", "#!/nonexistent/python3.99\nexit 0\n", mode=0o755
    )
    broken_env = write_script(
        tmp_path / "broken_env.sh",
        "#!/usr/bin/env nonexistent_bin_xyz\nexit 0\n",
        mode=0o755,
    )

    assert fail_first.has_valid_executable_shebang(valid_script) is True
    assert fail_first.has_valid_executable_shebang(missing_script) is False
    assert fail_first.has_valid_executable_shebang(non_exec_script) is False
    assert fail_first.has_valid_executable_shebang(broken_abs) is False
    assert fail_first.has_valid_executable_shebang(broken_env) is False


@pytest.mark.spec("REQ-AR-02")
def test_is_python_repository_detects_pyproject_and_tests(tmp_path: Path) -> None:
    """Business Rule: is_python_repository retorna False para diretório vazio e True para pyproject.toml ou tests/*.py."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert fail_first.is_python_repository(empty_dir) is False

    pyproject_dir = tmp_path / "with_pyproject"
    pyproject_dir.mkdir()
    (pyproject_dir / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n", encoding="utf-8"
    )
    assert fail_first.is_python_repository(pyproject_dir) is True

    tests_only_dir = tmp_path / "with_tests"
    test_file = tests_only_dir / "tests" / "test_x.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_x() -> None:\n    assert True\n", encoding="utf-8")
    assert fail_first.is_python_repository(tests_only_dir) is True
