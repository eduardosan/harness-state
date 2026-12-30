"""Testes de conformidade E2E para fechamento dos gaps SDD v2 (Code ↔ Spec, Coder, Orchestrator, Bug CLI)."""

import asyncio
from pathlib import Path

import pytest
from click.testing import CliRunner

from harness_state.capabilities import load_all_capability_nodes
from harness_state.change_orchestrator import (
    approve_change_proposal,
    finish_change_wave,
    run_change_wave,
)
from harness_state.cli import main as cli_main
from harness_state.client import (
    InMemoryStateStore,
    derive_hub_ecosystem,
    redis_bug_key,
    redis_change_key,
    redis_spec_key,
    resolve_hub_ecosystem,
)
from harness_state.contracts import verify_contracts_against_ast
from harness_state.models import ExecutionWave, SubTask
from harness_state.runtimes.pydantic_coder import (
    PydanticCoderRunner,
    WorkspaceToolAdapter,
)
from harness_state.runtimes.roles import AgentRole, RolePermission
from harness_state.spec.code_to_spec import sync_code_to_spec
from harness_state.spec.lifecycle import (
    create_change_proposal,
    load_change_proposal,
    record_wave_completion,
)


def always_red_pytest(_cmd: list[str], cwd: Path) -> tuple[int, str]:
    """Simula pytest sempre falhando em modo Red."""
    return 1, f"1 failed in {cwd.name}"


def static_role_exec(role: AgentRole, _brief: str, _dir: Path) -> str:
    """Executor fake determinístico para testes do PydanticCoderRunner."""
    return f"ran:{role.value}"


class RecordingPromptPromoter:
    """Promotor fake que registra listas de prompts promovidos."""

    def __init__(self) -> None:
        """Inicializa histórico de chamadas."""
        self.calls: list[list[str]] = []

    def __call__(self, prompts: list[str]) -> tuple[bool, list[str]]:
        """Registra e aprova promoção dos prompts."""
        self.calls.append(list(prompts))
        return True, list(prompts)


class RecordingEventFetcher:
    """Fetcher fake que registra ordem de busca de prompts Langfuse."""

    def __init__(self, events: list[str]) -> None:
        """Recebe lista compartilhada de eventos."""
        self.events = events

    def __call__(self, prompt_name: str) -> tuple[str, int]:
        """Registra fetch e retorna snapshot v7."""
        self.events.append(f"fetch:{prompt_name}")
        return "You are the billing assistant (v7 from Langfuse).", 7


class RecordingRoleExecutor:
    """Executor fake que registra ordem de execução de papéis."""

    def __init__(self, events: list[str]) -> None:
        """Recebe lista compartilhada de eventos."""
        self.events = events

    def __call__(self, role: AgentRole, _brief: str, _dir: Path) -> str:
        """Registra execução do papel e retorna ok."""
        self.events.append(f"role:{role.value}")
        return "ok"


def create_mini_hub_and_spoke(tmp_path: Path) -> tuple[Path, Path]:
    """Cria um spec-hub e um spoke Python mínimos para testes de conformidade."""
    hub = tmp_path / "mini-spec-hub"
    cap_dir = hub / "capabilities" / "billing"
    cap_dir.mkdir(parents=True)
    (hub / "manifest.yaml").write_text(
        "version: '1.0'\nproject: mini\nrepositories:\n"
        "  - name: app-billing\n    repo: org/app-billing\n    role: service\n    language: python\n    depends_on: []\n",
        encoding="utf-8",
    )
    (cap_dir / "billing.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: billing\n"
        "product: mini\n"
        "status: active\n"
        "version: 0.1.0\n"
        "code_owners:\n"
        "  - repo: org/app-billing\n"
        "    path: src/billing/service.py\n"
        "    symbols:\n"
        "      - charge\n"
        "contracts:\n"
        "  - symbol: app-billing:src/billing/service.py::charge\n"
        "    signature: '(amount: int) -> bool'\n"
        "requirements:\n"
        "  - '[[REQ-BIL-01]]'\n"
        "---\n\n# Billing\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-BIL-01.md").write_text(
        "---\ntype: requirement\nreq_id: REQ-BIL-01\ncapability: '[[billing]]'\nstatus: active\n---\n\n# REQ-BIL-01\n",
        encoding="utf-8",
    )

    spoke = tmp_path / "app-billing"
    (spoke / "src" / "billing").mkdir(parents=True)
    (spoke / "src" / "billing" / "service.py").write_text(
        "def charge(amount: int, currency: str = 'BRL') -> bool:\n"
        "    return amount > 0 and bool(currency)\n\n"
        "def refund(tx_id: str) -> bool:\n"
        "    return bool(tx_id)\n",
        encoding="utf-8",
    )
    (spoke / "tests" / "unit").mkdir(parents=True)
    (spoke / "tests" / "unit" / "test_billing.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.spec('REQ-BIL-01')\n"
        "def test_charge() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )
    return hub, spoke


@pytest.mark.spec("REQ-QG-02")
def test_consolidate_applies_code_to_spec_ast_amendments(tmp_path: Path) -> None:
    """Business Rule: Consolidar um Change Proposal com Emenda AST deve atualizar contracts e code_owners na Living Capability."""
    hub, spoke = create_mini_hub_and_spoke(tmp_path)
    result = sync_code_to_spec(
        repo_dir=spoke,
        spec_hub_dir=hub,
        capability_id="billing",
        summary="Atualizar contrato charge e registrar refund",
    )
    change_path = Path(result["change_path"])
    record_wave_completion(change_path, 1, hub)

    caps = [cap for cap, _ in load_all_capability_nodes(hub)]
    billing_cap = next(c for c in caps if c.capability_id == "billing")
    ast_check = verify_contracts_against_ast(billing_cap.contracts, spoke)
    assert ast_check.valid is True
    assert len(billing_cap.contracts) == 2
    owner_symbols = {
        sym for owner in billing_cap.code_owners for sym in owner.symbols
    }
    assert "refund" in owner_symbols


@pytest.mark.spec("REQ-AR-02")
@pytest.mark.spec("REQ-QG-01")
def test_pydantic_coder_fail_first_nonzero_and_workspace_tool_permissions(
    tmp_path: Path,
) -> None:
    """Business Rule: PydanticCoderRunner deve retornar exit_code=1 se Fail-First falhar após retry e respeitar escopo de escrita por papel."""
    hub, spoke = create_mini_hub_and_spoke(tmp_path)
    change_path = create_change_proposal(
        title="Nova regra de cobrança",
        primary_capability="billing",
        spec_hub_dir=hub,
        target_req_ids=["REQ-BIL-01"],
    )

    runner = PydanticCoderRunner(
        role_executor=static_role_exec,
        include_test_engineer=True,
        enforce_fail_first=True,
        pytest_runner=always_red_pytest,
    )

    exit_code, _summary = asyncio.run(
        runner.run_task(
            task=SubTask(id="CHG-001-W1", repo="org/app-billing", wave=1, branch="b1"),
            spec_path=change_path,
            spoke_dir=spoke,
        )
    )
    assert exit_code == 1

    adapter = WorkspaceToolAdapter(spoke, RolePermission.WRITE_CODE)
    assert adapter.write_workspace_file("tests/evil.py", "x = 1").startswith("ERRO:")
    assert adapter.write_workspace_file("src/billing/ok.py", "x = 1").startswith("OK:")


@pytest.mark.spec("REQ-LC-02")
def test_change_orchestrator_redis_release_gate_and_langfuse_promotion(
    tmp_path: Path,
) -> None:
    """Business Rule: change_orchestrator deve sincronizar change:<id> no StateStore, bloquear release_gate não satisfeito e promover prompts no Gate 5."""
    hub, _spoke = create_mini_hub_and_spoke(tmp_path)
    change_path = create_change_proposal(
        title="Onda com release gate",
        primary_capability="billing",
        spec_hub_dir=hub,
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="billing",
                repo="org/app-billing",
                requirements=["REQ-BIL-01"],
                depends_on=[],
                release_gate=True,
                required_release="harness-state>=2.0.0",
                status="PENDING",
            )
        ],
    )
    store = InMemoryStateStore()
    approved = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub,
        workspace_root=tmp_path,
        state_store=store,
    )
    assert approved["redis_synced"] is True

    blocked = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        state_store=store,
        latest_release_resolver=lambda _pkg: "v1.2.47",
    )
    assert blocked["blocked"] is True
    assert "Release Gate bloqueado" in blocked["gate_waiting"]

    # Injeta prompt governado e valida promoção atômica no Gate 5
    raw = change_path.read_text(encoding="utf-8")
    change_path.write_text(
        raw.replace("status: APPROVED", "status: APPROVED\nprompts:\n  - billing/agent_prompt"),
        encoding="utf-8",
    )
    fake_promoter = RecordingPromptPromoter()

    finished = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub,
        wave_number=1,
        state_store=store,
        prompt_promoter=fake_promoter,
    )
    assert finished["consolidated"] is True
    assert finished["promoted_prompts"] == ["billing/agent_prompt"]
    assert fake_promoter.calls == [["billing/agent_prompt"]]


@pytest.mark.spec("REQ-BL-01")
def test_native_harness_bug_cli_plan_and_finish(tmp_path: Path) -> None:
    """Business Rule: CLI harness bug plan/finish deve operar standalone no harness-state."""
    hub, spoke = create_mini_hub_and_spoke(tmp_path)
    # Ajusta contrato para não haver drift no bug Tipo A
    cap_file = hub / "capabilities" / "billing" / "billing.md"
    cap_file.write_text(
        cap_file.read_text(encoding="utf-8").replace(
            "signature: '(amount: int) -> bool'",
            "signature: \"(amount: int, currency: str = 'BRL') -> bool\"",
        ),
        encoding="utf-8",
    )
    runner = CliRunner()
    plan_res = runner.invoke(
        cli_main,
        [
            "bug",
            "plan",
            "erro em billing charge com valor negativo",
            "--spec-hub-dir",
            str(hub),
            "--spoke",
            "app-billing",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output
    assert "BUG-001" in plan_res.output

    finish_res = runner.invoke(
        cli_main,
        [
            "bug",
            "finish",
            "BUG-001",
            "--spec-hub-dir",
            str(hub),
            "--repo-dir",
            str(spoke),
            "--escape-stage",
            "test_gap",
            "--scenario",
            "Dado valor negativo Quando charge é chamado Então retorna False",
        ],
    )
    assert finish_res.exit_code == 0, finish_res.output
    assert (hub / "changes" / "archive").is_dir()
    archived = list((hub / "changes" / "archive").glob("BUG-001-*.md"))
    assert len(archived) == 1


@pytest.mark.spec("REQ-LC-02")
def test_redis_keys_are_isolated_per_spec_hub_ecosystem(tmp_path: Path) -> None:
    """Business Rule: Chaves Redis de changes e bugs devem ser isoladas por namespace de spec-hub sem colisão."""

    hub_a = tmp_path / "harness-spec-hub"
    hub_b = tmp_path / "paralax-spec-hub"
    hub_a.mkdir()
    hub_b.mkdir()

    eco_a = derive_hub_ecosystem(hub_a)
    eco_b = derive_hub_ecosystem(hub_b)
    assert eco_a == "harness"
    assert eco_b == "paralax"
    assert redis_spec_key(eco_a, "SPEC-001") != redis_spec_key(eco_b, "SPEC-001")
    assert redis_change_key(eco_a, "CHG-001") != redis_change_key(eco_b, "CHG-001")
    assert redis_bug_key(eco_a, "api", 10) == "bug:harness:api:10"
    assert redis_bug_key(eco_b, "api", 10) == "bug:paralax:api:10"


@pytest.mark.spec("REQ-LC-02")
def test_run_change_wave_pulls_latest_langfuse_prompt_first(tmp_path: Path) -> None:
    """Business Rule: Sempre que houver mudança de prompt, o 1º passo obrigatório é baixar a última versão do Langfuse (SSOT)."""
    hub, _spoke = create_mini_hub_and_spoke(tmp_path)
    change_path = create_change_proposal(
        title="Ajuste de prompt de cobrança",
        primary_capability="billing",
        spec_hub_dir=hub,
        target_req_ids=["REQ-BIL-01"],
    )
    raw = change_path.read_text(encoding="utf-8")
    change_path.write_text(
        raw.replace("status: DRAFT", "status: APPROVED\nprompts:\n  - billing/agent_prompt"),
        encoding="utf-8",
    )

    events: list[str] = []
    fake_fetcher = RecordingEventFetcher(events)
    fake_role_exec = RecordingRoleExecutor(events)

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=PydanticCoderRunner(role_executor=fake_role_exec),
        prompt_fetcher=fake_fetcher,
    )
    assert result["blocked"] is False
    assert events[0] == "fetch:billing/agent_prompt"
    assert len(result["langfuse_synced_prompts"]) == 1
    snapshot = Path(result["langfuse_synced_prompts"][0]["path"])
    assert snapshot.is_file()
    assert "v7 from Langfuse" in snapshot.read_text(encoding="utf-8")


@pytest.mark.spec("REQ-LC-02")
def test_resolve_hub_ecosystem_prefers_manifest_over_checkout_dirname(
    tmp_path: Path,
) -> None:
    """Business Rule: Em CI (checkout em spec-hub/), manifest.yaml::ecosystem deve ter precedência sobre o nome da pasta."""

    ci_hub = tmp_path / "spec-hub"
    ci_hub.mkdir()
    (ci_hub / "manifest.yaml").write_text(
        'version: "1.0"\nproject: "paralax-ia"\necosystem: "paralax"\nrepositories: []\n',
        encoding="utf-8",
    )
    assert resolve_hub_ecosystem(ci_hub) == "paralax"

    named_hub = tmp_path / "harness-spec-hub"
    named_hub.mkdir()
    (named_hub / "manifest.yaml").write_text(
        'version: "1.0"\nproject: "harness"\nrepositories: []\n',
        encoding="utf-8",
    )
    assert resolve_hub_ecosystem(named_hub) == "harness"


@pytest.mark.spec("REQ-LC-02")
def test_load_change_proposal_normalizes_dict_prompts(tmp_path: Path) -> None:
    """Business Rule: load_change_proposal deve extrair o campo name quando prompts contém dicts."""

    chg_file = tmp_path / "CHG-010-prompts.md"
    chg_file.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-010\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: billing\n"
        "prompts:\n"
        "  - name: vehicles/pipeline_classifier\n"
        "    file: vehicles/pipeline_rules.py\n"
        "  - billing/plain_prompt\n"
        "---\n\n# Prompts dict\n",
        encoding="utf-8",
    )
    proposal = load_change_proposal(chg_file)
    assert proposal.prompts == ["vehicles/pipeline_classifier", "billing/plain_prompt"]



