"""Testes TDD Fail-First do caminho efetivo de instalação do hook (CHG-018).

O gate determinístico de pre-commit (REQ-BL-018-02, REQ-BL-018-03 e
REQ-BL-018-04) só é exigível se o hook for instalado no diretório que o Git
realmente consulta ao criar um commit. Hoje o `harness init` copia o hook para
`.git/hooks/pre-commit` — e somente quando `.git/hooks` já existe como
diretório — assumindo que `.git` é um diretório e que `core.hooksPath` não está
configurado.

Em três layouts legítimos essa premissa é falsa e o gate fica inerte (o hook
nunca é executado, embora o spoke se declare inicializado):

* worktrees e submódulos, onde `.git` é um arquivo (`gitdir: ...`) e o
  diretório de hooks vive no common dir do repositório principal;
* repositórios com `core.hooksPath` configurado (ex: `.githooks`), onde o Git
  ignora `.git/hooks`;
* repositórios inicializados sem template de hooks, onde `.git/hooks` ainda não
  existe e o instalador desiste de provisionar o hook.

Os testes deste módulo são os Fail-First (RED) desta onda: um gate que não é
instalado onde o Git o procura é indistinguível de um gate inexistente, e
torna lint, complexidade e fronteiras arquiteturais inertes no spoke.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness_state.installer import install_module_harness

GATE_COMMANDS = ("ruff check", "isort --check-only", "lint-imports", "ast_sensor.py")

CUSTOM_HOOKS_PATH = ".githooks"


def create_spoke_scaffold(spoke_dir: Path, project_name: str = "mock-spoke") -> None:
    """Cria o esqueleto mínimo de um spoke Python em `spoke_dir`.

    Args:
        spoke_dir: Diretório raiz do spoke a ser criado.
        project_name: Nome do projeto declarado em `pyproject.toml`.
    """
    spoke_dir.mkdir(parents=True, exist_ok=True)
    (spoke_dir / "pyproject.toml").write_text(
        f"[project]\nname = '{project_name}'\n", encoding="utf-8"
    )


def provision_worktree_spoke(tmp_path: Path) -> tuple[Path, Path]:
    """Provisiona um spoke que é worktree Git, com `.git` em arquivo.

    Reproduz o layout real de um worktree: o `.git` do worktree é um arquivo
    `gitdir: <admin>`; o diretório administrativo guarda um arquivo `commondir`
    apontando para o `.git` do repositório principal, onde vivem os hooks.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Tupla `(raiz do worktree, diretório .git do repositório principal)`.
    """
    main_git_dir = tmp_path / "main-repo" / ".git"
    (main_git_dir / "hooks").mkdir(parents=True)
    worktree_admin_dir = main_git_dir / "worktrees" / "spoke"
    worktree_admin_dir.mkdir(parents=True)
    (worktree_admin_dir / "commondir").write_text("../..\n", encoding="utf-8")

    spoke_dir = tmp_path / "worktree-spoke"
    create_spoke_scaffold(spoke_dir)
    (spoke_dir / ".git").write_text(
        f"gitdir: {worktree_admin_dir}\n", encoding="utf-8"
    )
    return spoke_dir, main_git_dir


def provision_spoke_with_custom_hooks_path(tmp_path: Path) -> tuple[Path, Path]:
    """Provisiona um spoke cujo `.git/config` define `core.hooksPath`.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Tupla `(raiz do spoke, diretório efetivo de hooks declarado)`.
    """
    spoke_dir = tmp_path / "mock-spoke"
    create_spoke_scaffold(spoke_dir)
    git_dir = spoke_dir / ".git"
    (git_dir / "hooks").mkdir(parents=True)
    (git_dir / "config").write_text(
        "[core]\n"
        "\trepositoryformatversion = 0\n"
        "\tbare = false\n"
        f"\thooksPath = {CUSTOM_HOOKS_PATH}\n",
        encoding="utf-8",
    )
    return spoke_dir, spoke_dir / CUSTOM_HOOKS_PATH


def provision_spoke_without_hooks_template(tmp_path: Path) -> Path:
    """Provisiona um spoke cujo `.git` ainda não possui o diretório `hooks`.

    Reproduz o repositório inicializado sem template de hooks
    (`git init --template=`), no qual `.git/hooks` não existe — o Git executa o
    hook assim que o arquivo é criado.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Raiz do spoke provisionado.
    """
    spoke_dir = tmp_path / "mock-spoke"
    create_spoke_scaffold(spoke_dir)
    (spoke_dir / ".git").mkdir(parents=True)
    return spoke_dir


def assert_gate_hook_installed(hook_path: Path, layout: str) -> None:
    """Garante que o hook do gate determinístico está instalado e executável.

    Args:
        hook_path: Caminho absoluto do hook que o Git consulta nesse layout.
        layout: Descrição do layout Git que define o diretório de hooks.
    """
    assert hook_path.is_file(), (
        f"Hook do gate determinístico não instalado em '{hook_path}' "
        f"({layout}): o Git não executa pre-commit nesse caminho, portanto "
        "lint, complexidade e fronteiras ficam inertes no spoke."
    )
    assert hook_path.stat().st_mode & 0o111, (
        f"Hook instalado sem permissão de execução em '{hook_path}' ({layout}): "
        "o Git o ignora silenciosamente."
    )
    installed_source = hook_path.read_text(encoding="utf-8")
    for command in GATE_COMMANDS:
        assert command in installed_source, (
            f"Gate '{command}' ausente no hook instalado em '{hook_path}' ({layout})."
        )


@pytest.mark.spec("REQ-BL-018-02")
@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-04")
def test_installer_installs_gate_in_common_hooks_dir_of_git_worktree(
    tmp_path: Path,
) -> None:
    """Business Rule: em um worktree Git (onde `.git` é um arquivo `gitdir:` e os hooks vivem no common dir do repositório principal), `harness init` deve instalar o hook de pre-commit no diretório de hooks efetivo — caso contrário os gates de lint, complexidade e fronteiras nunca são executados nesse spoke."""
    spoke_dir, main_git_dir = provision_worktree_spoke(tmp_path)

    install_module_harness(spoke_dir, force=True)

    assert_gate_hook_installed(
        main_git_dir / "hooks" / "pre-commit",
        "worktree git com .git em arquivo",
    )


@pytest.mark.spec("REQ-BL-018-02")
@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-04")
def test_installer_installs_gate_into_configured_core_hooks_path(
    tmp_path: Path,
) -> None:
    """Business Rule: quando o spoke configura `core.hooksPath` no `.git/config`, o Git ignora `.git/hooks`; `harness init` deve instalar o hook de pre-commit no diretório efetivamente consultado, sob pena de o gate determinístico nunca rodar."""
    spoke_dir, effective_hooks_dir = provision_spoke_with_custom_hooks_path(tmp_path)

    install_module_harness(spoke_dir, force=True)

    assert_gate_hook_installed(
        effective_hooks_dir / "pre-commit",
        "core.hooksPath apontando para diretório relativo à raiz do worktree",
    )


@pytest.mark.spec("REQ-BL-018-02")
@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-04")
def test_installer_creates_hooks_directory_when_absent(tmp_path: Path) -> None:
    """Business Rule: em repositório cujo `.git/hooks` ainda não existe (inicializado sem template de hooks), `harness init` deve criar o diretório e provisionar o hook de pre-commit — omiti-lo porque o diretório falta deixa o gate determinístico inerte no spoke."""
    spoke_dir = provision_spoke_without_hooks_template(tmp_path)

    install_module_harness(spoke_dir, force=True)

    assert_gate_hook_installed(
        spoke_dir / ".git" / "hooks" / "pre-commit",
        ".git sem diretório hooks previamente criado",
    )
