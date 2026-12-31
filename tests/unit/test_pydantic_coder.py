"""Testes unitários para o executor Pydantic AI Coder no harness-state."""

import asyncio
import subprocess
from pathlib import Path

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from harness_state.mcp_server import create_mcp_server
from harness_state.models import SubTask
from harness_state.runtimes.llm_tiers import run_agent_sync_safe
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderConfig,
    PydanticCoderRunner,
    resolve_pydantic_coder_settings,
)


def test_pydantic_coder_config_resolucao_ambiente() -> None:
    """Business Rule: PydanticCoderConfig deve ler variáveis de ambiente canônicas sem fallback para localhost."""
    custom_env = {
        "OPENAI_API_BASE": "http://runner.infra:11434/v1",
        "OPENAI_API_KEY": "secret-test-key",
        "LLM_DEFAULT_MODEL": "ollama:agentic-qwen:7b",
    }
    settings = resolve_pydantic_coder_settings(environ=custom_env)
    assert settings.base_url == "http://runner.infra:11434/v1"
    assert settings.api_key == "secret-test-key"
    assert settings.model_name == "ollama:agentic-qwen:7b"


@pytest.mark.asyncio
async def test_pydantic_coder_runner_executa_tarefa_mock(tmp_path: Path) -> None:
    """Business Rule: PydanticCoderRunner deve orquestrar a tarefa no spoke e retornar tupla (exit_code, output)."""
    cfg = PydanticCoderConfig(
        model_name="ollama:test",
        base_url="http://mock:11434/v1",
        api_key="mock",
        local_workspace_root=tmp_path,
    )
    runner = PydanticCoderRunner(config=cfg)
    task = SubTask(id="task-1", repo="repo", wave=1, branch="agent/task-1")
    spec_path = tmp_path / "SPEC-010.md"
    spec_path.write_text("# Spec", encoding="utf-8")

    exit_code, output = await runner.run_task(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        feedback="",
    )
    assert isinstance(exit_code, int)
    assert isinstance(output, str)
    assert exit_code == 0


def test_pydantic_coder_prompts_construcao() -> None:
    """Business Rule: PydanticCoderRunner deve construir os prompts do coder e do subagente RCA."""
    runner = PydanticCoderRunner()
    system_prompt = runner.build_system_prompt(feedback="Erro de TDD anterior")
    assert "You are an autonomous senior software engineer" in system_prompt
    assert "Erro de TDD anterior" in system_prompt

    rca_prompt = runner.build_rca_prompt(diagnostic_context="AssertionError: Expected 200 got 500")
    assert "Root Cause Analysis (RCA)" in rca_prompt
    assert "AssertionError: Expected 200 got 500" in rca_prompt


class RecordingRoleExecutor:
    """Stub determinístico que registra sequência de papéis executados."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, role: object, brief: str, spoke_dir: Path) -> str:
        role_value = getattr(role, "value", str(role))
        self.calls.append((role_value, brief))
        return f"ok:{role_value}"


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.asyncio
async def test_pydantic_coder_executes_role_pipeline(tmp_path: Path) -> None:
    """Business Rule: PydanticCoderRunner deve executar papéis isolados com RCA sob feedback e Idiom Reviewer condicional."""
    task = SubTask(id="task-1", repo="repo", wave=1, branch="agent/task-1")
    spec_path = tmp_path / "CHG-001.md"
    spec_path.write_text("# CHG-001", encoding="utf-8")

    # Sem sinais A-E no diff e com feedback -> RCA -> CODER -> VERIFIER (sem IDIOM_REVIEWER)
    recorder_plain = RecordingRoleExecutor()
    runner_plain = PydanticCoderRunner(role_executor=recorder_plain)
    code_plain, _ = await runner_plain.run_task(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        feedback="Falha no teste unitário",
        diff="+def add(a: int, b: int) -> int:\n+    return a + b\n",
    )
    assert code_plain == 0
    assert [name for name, _ in recorder_plain.calls] == [
        "rca_investigator",
        "coder",
        "verifier",
    ]
    assert "rca_guidelines.md" in recorder_plain.calls[0][1]
    assert "rca_guidelines.md" not in recorder_plain.calls[1][1]

    # Com sinal async (PY-12) -> CODER -> IDIOM_REVIEWER (read-only) -> VERIFIER
    recorder_async = RecordingRoleExecutor()
    runner_async = PydanticCoderRunner(role_executor=recorder_async)
    code_async, output_async = await runner_async.run_task(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        feedback="",
        diff="+async def load() -> str:\n+    return 'ok'\n",
    )
    assert code_async == 0
    assert [name for name, _ in recorder_async.calls] == [
        "coder",
        "idiom_reviewer",
        "verifier",
    ]
    assert "SPEC-PY-12" in recorder_async.calls[1][1]
    assert "Permission: read_only" in recorder_async.calls[1][1]
    assert "idiom_reviewer" in output_async


@pytest.mark.spec("REQ-AR-04")
@pytest.mark.asyncio
async def test_pydantic_coder_attaches_mcp_server_for_in_process_tools(
    tmp_path: Path,
) -> None:
    """Business Rule: PydanticCoderRunner expõe tools MCP no brief e usa run_sensors."""

    hub_dir = tmp_path / "demo-spec-hub"
    (hub_dir / "capabilities").mkdir(parents=True)
    spoke_dir = tmp_path / "demo-spoke"
    (spoke_dir / "src").mkdir(parents=True)
    (spoke_dir / "src" / "ok.py").write_text("def ok() -> int:\n    return 1\n")
    spec_path = tmp_path / "CHG-003.md"
    spec_path.write_text("# CHG-003", encoding="utf-8")
    task = SubTask(id="t1", repo="demo-spoke", wave=1, branch="agent/t1")

    server = create_mcp_server(hub_dir, tmp_path)
    recorder = RecordingRoleExecutor()
    runner = PydanticCoderRunner(role_executor=recorder)
    runner.attach_mcp_server(server)

    code, _ = await runner.run_task(task=task, spec_path=spec_path, spoke_dir=spoke_dir)
    assert code == 0
    assert any("Available MCP Tools (harness-mcp)" in b for _, b in recorder.calls)
    assert any("run_sensors" in b and "validate_diff" in b for _, b in recorder.calls)

    # Sem role_executor injetado: VERIFIER executa run_sensors via MCP in-process
    direct_runner = PydanticCoderRunner()
    direct_runner.attach_mcp_server(server)
    steps = direct_runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=spoke_dir,
    )
    verifier_step = next(step for step in steps if step.role.value == "verifier")
    assert verifier_step.output == "[VERIFIER:MCP passed=True]"


class RecordingFunctionModelResponder:
    """Stub determinístico para FunctionModel sem funções aninhadas."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, messages: list[object], _info: object) -> object:

        last_msg = messages[-1]
        parts = getattr(last_msg, "parts", [])
        self.calls.append(str(getattr(parts[0], "content", "")) if parts else "")
        return ModelResponse(parts=[TextPart(content="real-agent-ok")])


class MustFindingRoleExecutor:
    """Stub que sempre retorna finding `must` no papel `idiom_reviewer`."""

    def __init__(self) -> None:
        self.recorded_roles: list[str] = []

    def __call__(self, role: object, _brief: str, _spoke_dir: Path) -> str:
        role_val = getattr(role, "value", str(role))
        self.recorded_roles.append(role_val)
        if role_val == "idiom_reviewer":
            return '{"severity": "must", "message": "Use Protocol"}'
        return f"done:{role_val}"


@pytest.mark.spec("REQ-AR-02")
def test_pydantic_coder_runs_real_pydantic_ai_model_override(tmp_path: Path) -> None:
    """Business Rule: Com model_override/live_execution, PydanticCoderRunner executa pydantic_ai.Agent real sem stub."""

    responder = RecordingFunctionModelResponder()
    spec_path = tmp_path / "CHG-005.md"
    spec_path.write_text("# CHG-005", encoding="utf-8")
    task = SubTask(id="t1", repo="demo-spoke", wave=1, branch="agent/t1")
    runner = PydanticCoderRunner(
        model_override=FunctionModel(responder),  # type: ignore[arg-type]
        live_execution=True,
        include_test_engineer=True,
    )

    steps = runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff="",
    )
    roles = [step.role.value for step in steps]
    assert roles == ["test_engineer", "coder", "verifier"]
    assert all(step.output == "real-agent-ok" for step in steps)
    assert len(responder.calls) == 3


@pytest.mark.spec("REQ-AR-02")
def test_idiom_reviewer_loop_caps_at_max_two_rounds(tmp_path: Path) -> None:
    """Business Rule: Findings `must` do IDIOM_REVIEWER reexecutam CODER no máximo 2 voltas."""
    spec_path = tmp_path / "CHG-005.md"
    spec_path.write_text("# CHG-005", encoding="utf-8")
    task = SubTask(id="t1", repo="demo-spoke", wave=1, branch="agent/t1")
    executor = MustFindingRoleExecutor()
    idiomatic_diff = (
        "diff --git a/src/service.py b/src/service.py\n"
        "+++ b/src/service.py\n"
        "+class Repo(Protocol):\n"
        "+    pass\n"
    )
    runner = PydanticCoderRunner(role_executor=executor)
    steps = runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff=idiomatic_diff,
    )
    roles = [step.role.value for step in steps]
    assert roles.count("idiom_reviewer") == 2
    assert roles.count("coder") == 2
    assert roles[-1] == "verifier"


@pytest.mark.spec("REQ-AR-02")
def test_pydantic_coder_run_task_live_succeeds_inside_running_event_loop(
    tmp_path: Path,
) -> None:
    """Business Rule: `run_task` em modo live não falha com event loop já ativo."""
    responder = RecordingFunctionModelResponder()
    spec_path = tmp_path / "CHG-018.md"
    spec_path.write_text("# CHG-018", encoding="utf-8")
    task = SubTask(id="t1", repo="demo-spoke", wave=1, branch="agent/t1")
    runner = PydanticCoderRunner(
        model_override=FunctionModel(responder),  # type: ignore[arg-type]
        live_execution=True,
        include_test_engineer=True,
    )

    exit_code, output = asyncio.run(
        runner.run_task(task=task, spec_path=spec_path, spoke_dir=tmp_path)
    )

    assert exit_code == 0
    assert "t1" in output
    assert len(responder.calls) == 3


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.asyncio
async def test_run_agent_sync_safe_handles_active_event_loop() -> None:
    """Business Rule: `run_agent_sync_safe` funciona dentro de event loop ativo."""
    responder = RecordingFunctionModelResponder()
    agent: Agent[None, str] = Agent(
        model=FunctionModel(responder),  # type: ignore[arg-type]
        output_type=str,
    )
    output = str(run_agent_sync_safe(agent, "ping").output)
    assert output == "real-agent-ok"


@pytest.mark.spec("REQ-AR-02")
def test_pydantic_coder_live_execution_emits_stderr_progress_lines(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Business Rule: Modo live emite progresso em stderr mantendo stdout limpo."""
    responder = RecordingFunctionModelResponder()
    spec_path = tmp_path / "CHG-018.md"
    spec_path.write_text("# CHG-018", encoding="utf-8")
    task = SubTask(id="t1", repo="demo-spoke", wave=1, branch="agent/t1")
    runner = PydanticCoderRunner(
        model_override=FunctionModel(responder),  # type: ignore[arg-type]
        live_execution=True,
        include_test_engineer=True,
    )

    exit_code, _output = asyncio.run(
        runner.run_task(task=task, spec_path=spec_path, spoke_dir=tmp_path)
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""
    for role_name in ("test_engineer", "coder", "verifier"):
        assert f"🤖 Papel {role_name}" in captured.err
        assert f"✓ Orquestrador: papel {role_name}" in captured.err



def _init_git_spoke(spoke_dir: Path) -> None:
    """Inicializa um spoke git mínimo com um commit inicial limpo."""
    subprocess.run(["git", "init", "-q", str(spoke_dir)], check=True)
    subprocess.run(
        ["git", "-C", str(spoke_dir), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(spoke_dir), "config", "user.name", "Test Runner"],
        check=True,
    )
    (spoke_dir / "README.md").write_text("# spoke\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(spoke_dir), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(spoke_dir), "commit", "-q", "-m", "init"], check=True
    )


def _write_change_with_requirement(spec_path: Path, req_id: str = "REQ-QG-01") -> None:
    """Grava um Change Proposal real (`type: change`) com um `REQ-ID` declarado."""
    spec_path.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-006\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: quality-gates\n"
        "affected_capabilities:\n"
        "- capability: quality-gates\n"
        "  role: upstream-contract\n"
        "  requirements:\n"
        f"  - {req_id}\n"
        "---\n\n# Feature\n",
        encoding="utf-8",
    )


class FileWritingRoleExecutor:
    """Stub determinístico que só escreve arquivo no papel indicado."""

    def __init__(self, writing_role: str = "coder") -> None:
        self.writing_role = writing_role

    def __call__(self, role: object, brief: str, spoke_dir: Path) -> str:
        if getattr(role, "value", str(role)) == self.writing_role:
            target = spoke_dir / "src" / "feature.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "def feature() -> int:\n    return 1\n", encoding="utf-8"
            )
        return "ok"


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.asyncio
async def test_pydantic_coder_fails_when_change_wave_produces_no_artifact(
    tmp_path: Path,
) -> None:
    """Business Rule: Onda com requisitos exige artefato rastreável no spoke git para reportar exit_code=0."""
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir()
    _init_git_spoke(spoke_dir)
    change_path = tmp_path / "CHG-006.md"
    _write_change_with_requirement(change_path)
    task = SubTask(id="CHG-006-W1", repo="org/spoke", wave=1, branch="change/chg-006")

    noop_runner = PydanticCoderRunner(role_executor=RecordingRoleExecutor())
    exit_code, output = await noop_runner.run_task(
        task=task, spec_path=change_path, spoke_dir=spoke_dir
    )
    assert exit_code == 1
    assert "deliverable" in output

    writing_runner = PydanticCoderRunner(role_executor=FileWritingRoleExecutor())
    ok_code, ok_output = await writing_runner.run_task(
        task=task, spec_path=change_path, spoke_dir=spoke_dir
    )
    assert ok_code == 0
    assert "gates reprovados" not in ok_output


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.asyncio
async def test_pydantic_coder_fails_when_spoke_is_not_git_auditable(
    tmp_path: Path,
) -> None:
    """Business Rule: Spoke não auditável não pode reportar sucesso quando exige artefato rastreável."""
    spoke_dir = tmp_path / "plain"
    spoke_dir.mkdir()
    change_path = tmp_path / "CHG-006.md"
    _write_change_with_requirement(change_path)
    task = SubTask(id="CHG-006-W1", repo="org/spoke", wave=1, branch="change/chg-006")

    runner = PydanticCoderRunner(role_executor=RecordingRoleExecutor())
    exit_code, output = await runner.run_task(
        task=task, spec_path=change_path, spoke_dir=spoke_dir
    )
    assert exit_code == 1
    assert "deliverable" in output


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.asyncio
async def test_pydantic_coder_deliverable_gate_skips_spec_without_requirements(
    tmp_path: Path,
) -> None:
    """Business Rule: Specs sem requisitos não disparam o gate de deliverable (não-regressão)."""
    spoke_dir = tmp_path / "spoke"
    spoke_dir.mkdir()
    _init_git_spoke(spoke_dir)
    spec_path = tmp_path / "CHG-012.md"
    spec_path.write_text("# CHG-012", encoding="utf-8")
    task = SubTask(id="t1", repo="org/spoke", wave=1, branch="agent/t1")

    runner = PydanticCoderRunner(role_executor=RecordingRoleExecutor())
    exit_code, _output = await runner.run_task(
        task=task, spec_path=spec_path, spoke_dir=spoke_dir
    )
    assert exit_code == 0
