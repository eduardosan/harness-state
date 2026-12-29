"""Testes unitários da interface de linha de comando (CLI) e suas operações."""

import ast
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state import (
    bug,
    bug_classification,
    bug_parser,
    bug_topology,
    cli,
    cli_bug,
    cli_ops,
    cli_spec_hub,
)
from harness_state.cli import (
    main,
    parse_spec_markdown,
    run_init,
    run_plan,
    run_resume,
    run_status,
    run_update,
)
from harness_state.client import InMemoryStateStore
from harness_state.models import SpecRun, SubTask, TaskState


@pytest.mark.asyncio
async def test_run_init_creates_spec() -> None:
    """Business Rule: A operação de inicialização deve criar uma nova spec persistida."""
    store = InMemoryStateStore()
    await run_init("SPEC-010", "Feature 10", "author-1", store=store)

    saved = await store.get_spec("SPEC-010")
    assert saved is not None
    assert saved.title == "Feature 10"
    assert saved.author == "author-1"
    assert saved.status == TaskState.IN_PROGRESS


@pytest.mark.asyncio
async def test_run_status_displays_spec_info(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: A exibição de status deve renderizar os detalhes da especificação e suas tarefas."""
    store = InMemoryStateStore()
    spec = SpecRun(spec_id="SPEC-020", title="Feature 20", author="author-2")
    spec.add_task(
        SubTask(
            id="task-1", repo="repo-a", branch="feat/a", status=TaskState.IN_PROGRESS
        )
    )
    await store.save_spec(spec)

    await run_status("SPEC-020", store=store)
    captured = capsys.readouterr().out
    assert "SPEC-020" in captured
    assert "Feature 20" in captured
    assert "task-1" in captured


@pytest.mark.asyncio
async def test_run_update_changes_task_status() -> None:
    """Business Rule: A atualização via CLI deve modificar o estado da tarefa e registrar o worker."""
    store = InMemoryStateStore()
    spec = SpecRun(spec_id="SPEC-030", title="Feature 30", author="author-3")
    spec.add_task(SubTask(id="task-1", repo="repo-a", branch="feat/a"))
    await store.save_spec(spec)

    await run_update(
        "SPEC-030", "task-1", "READY", worker="worker-99", pr=55, store=store
    )

    updated = await store.get_spec("SPEC-030")
    assert updated is not None
    assert updated["task-1"].status == TaskState.READY
    assert updated["task-1"].last_worker == "worker-99"
    assert updated["task-1"].pr_number == 55


@pytest.mark.asyncio
async def test_run_plan_from_file(tmp_path: Path) -> None:
    """Business Rule: O comando plan deve conseguir carregar dados e subtarefas a partir de um arquivo de spec."""
    spec_content = (
        "# Feature 40: Implement Distributed Flow\n\n"
        "### Checklist de Execução\n"
        "- [ ] **Implementação do Core** (`paralax-ia/paralax-evo-crm`): Adiciona o client.\n"
        "- [x] **Agente de Teste** (`paralax-ia/customer-support-vehicles`): Valida rota.\n"
    )
    spec_file = tmp_path / "SPEC-040.md"
    spec_file.write_text(spec_content, encoding="utf-8")

    store = InMemoryStateStore()
    await run_plan(
        spec_file=str(spec_file),
        spec_id=None,
        title=None,
        author="planner-agent",
        store=store,
    )

    saved = await store.get_spec("SPEC-040")
    assert saved is not None
    assert "Feature 40" in saved.title
    assert len(saved.tasks) == 2
    assert saved.tasks["task-1"].repo == "paralax-ia/paralax-evo-crm"
    assert saved.tasks["task-1"].status == TaskState.PENDING
    assert saved.tasks["task-2"].repo == "paralax-ia/customer-support-vehicles"
    assert saved.tasks["task-2"].status == TaskState.APPROVED


@pytest.mark.asyncio
async def test_run_resume_identifies_pending_task(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: O comando resume deve apontar a próxima tarefa pendente para o operador."""
    store = InMemoryStateStore()
    spec = SpecRun(spec_id="SPEC-050", title="Feature 50", author="author-5")
    spec.add_task(
        SubTask(
            id="task-1", repo="repo-a", branch="feat/spec-50", status=TaskState.PENDING
        )
    )
    await store.save_spec(spec)

    await run_resume("SPEC-050", store=store)
    captured = capsys.readouterr().out
    assert "task-1" in captured
    assert "feat/spec-50" in captured


def test_click_cli_help() -> None:
    """Business Rule: A CLI principal deve listar todos os comandos disponíveis na ajuda."""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "init" in result.output
    assert "status" in result.output
    assert "update" in result.output
    assert "plan" in result.output
    assert "resume" in result.output


def test_click_plan_help_shows_manifest_option() -> None:
    """Business Rule: O comando plan deve documentar a opção --manifest na ajuda interativa."""
    runner = CliRunner()
    result = runner.invoke(main, ["plan", "--help"])
    assert result.exit_code == 0
    assert "--manifest" in result.output


@pytest.mark.asyncio
async def test_run_plan_with_manifest_topological_waves(tmp_path: Path) -> None:
    """Business Rule: O comando plan deve calcular as ondas de execução topológicas com base no manifesto."""
    manifest_content = (
        "repositories:\n"
        "  - name: paralax-evo-crm\n"
        "    repo: paralax-ia/paralax-evo-crm\n"
        "    depends_on: []\n"
        "  - name: customer-support-vehicles\n"
        "    repo: paralax-ia/customer-support-vehicles\n"
        "    depends_on:\n"
        "      - paralax-evo-crm\n"
    )
    manifest_file = tmp_path / "manifest.yaml"
    manifest_file.write_text(manifest_content, encoding="utf-8")

    spec_content = (
        "# Feature 60: Topologically Ordered Flow\n\n"
        "### Checklist de Execução\n"
        "- [ ] **Agente Veículos** (`paralax-ia/customer-support-vehicles`): Atualiza dependência.\n"
        "- [ ] **SDK Core** (`paralax-ia/paralax-evo-crm`): Implementa novo recurso.\n"
    )
    spec_file = tmp_path / "SPEC-060.md"
    spec_file.write_text(spec_content, encoding="utf-8")

    store = InMemoryStateStore()
    await run_plan(
        spec_file=str(spec_file),
        manifest_file=str(manifest_file),
        spec_id=None,
        title=None,
        author="planner-agent",
        store=store,
    )

    saved = await store.get_spec("SPEC-060")
    assert saved is not None
    assert len(saved.tasks) == 2

    crm_task = next(t for t in saved.tasks.values() if "paralax-evo-crm" in t.repo)
    vehicles_task = next(
        t for t in saved.tasks.values() if "customer-support-vehicles" in t.repo
    )

    assert crm_task.wave == 1
    assert vehicles_task.wave == 2
    assert crm_task.id in vehicles_task.depends_on


def test_parse_spec_markdown_namespaced_branch(tmp_path: Path) -> None:
    """Business Rule: `harness plan` gera branch namespaced `agent/{eco}-{spec}-{repo}`."""
    spec = tmp_path / "SPEC-004.md"
    spec.write_text(
        "# Titulo\n- [ ] **Sub-tarefa 1 (`agentic-flywheel`):** x\n",
        encoding="utf-8",
    )
    _, _, tasks = parse_spec_markdown(spec, ecosystem="harness")
    assert tasks["task-1"].branch == "agent/harness-spec-004-agentic-flywheel"


def test_cli_install_command(tmp_path: Path) -> None:
    """Business Rule: `harness install` configura os templates de harness no projeto."""
    runner = CliRunner()
    target_repo = tmp_path / "spoke_repo"
    target_repo.mkdir()
    (target_repo / "pyproject.toml").write_text(
        "[project]\nname = 'test'\n", encoding="utf-8"
    )

    result = runner.invoke(main, ["install", "--path", str(target_repo)])
    assert result.exit_code == 0
    assert "Harness instalado com sucesso" in result.output
    assert (target_repo / "AGENTS.md").is_file()


def test_cli_release_command(tmp_path: Path) -> None:
    """Business Rule: `harness release` calcula a próxima versão semântica."""
    runner = CliRunner()
    repo_dir = tmp_path / "release_repo"
    repo_dir.mkdir()
    (repo_dir / "pyproject.toml").write_text(
        "[project]\nname = 'test'\nversion = '1.2.3'\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        main, ["release", "--repo-dir", str(repo_dir), "--strategy", "minor"]
    )
    assert result.exit_code == 0
    assert "1.3.0" in result.output


def test_cli_audit_command_passes_when_clean(tmp_path: Path) -> None:
    """Business Rule: `harness audit` valida mask-sensitive-data e aprova repositório limpo."""
    runner = CliRunner()
    clean_repo = tmp_path / "clean_repo"
    clean_repo.mkdir()
    (clean_repo / "README.md").write_text(
        "# Doc limpa sem dados sensiveis\n", encoding="utf-8"
    )

    result = runner.invoke(main, ["audit", "--path", str(clean_repo)])
    assert result.exit_code == 0
    assert "mask-sensitive-data: Nenhuma violação detectada" in result.output


@pytest.mark.spec("REQ-AR-05")
def test_bug_facade_preserves_reexports_and_contract_definitions() -> None:
    """Business Rule: Fachada harness_state.bug preserva re-exports dos módulos extraídos e mantém definições AST dos contratos."""
    for source_mod in (bug_parser, bug_topology):
        for name in source_mod.__all__:
            assert getattr(bug, name) is getattr(source_mod, name)

    for name in bug_classification.__all__:
        if name == "classify_bug_against_capability":
            continue
        assert getattr(bug, name) is getattr(bug_classification, name)

    bug_path = Path(bug.__file__ or "")
    tree = ast.parse(bug_path.read_text(encoding="utf-8"))
    defined_names = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    assert {"classify_bug_against_capability", "finish_bug_proposal"}.issubset(
        defined_names
    )


@pytest.mark.spec("REQ-AR-05")
def test_cli_facade_registers_all_extracted_groups_and_commands() -> None:
    """Business Rule: Composição raiz cli.main registra todos os grupos e comandos extraídos e preserva re-exports públicos."""
    expected_commands = {
        "cap",
        "sync",
        "mcp",
        "learn",
        "change",
        "hub",
        "bug",
        "flywheel",
        "install",
        "map-all",
        "judge",
        "setup",
        "config",
        "release",
        "audit",
        "verify",
    }
    assert expected_commands.issubset(set(main.commands))

    for source_mod in (cli_spec_hub, cli_bug, cli_ops):
        for name in source_mod.__all__:
            assert getattr(cli, name) is getattr(source_mod, name)
