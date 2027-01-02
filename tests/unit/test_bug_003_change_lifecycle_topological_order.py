"""Testes de regressão BUG-003 — ordem topológica no despacho e fechamento multi-onda.

Complementam `tests/unit/test_bug_003_change_lifecycle_provenance.py` fechando
duas brechas residuais da ordem topológica do DAG composto no ciclo de vida de
Change Proposal:

1. `run_change_wave` executa a onda selecionada explicitamente (`wave_number`)
   ainda que ela esteja `BLOCKED` ou que seus predecessores (`depends_on`) não
   estejam `FROZEN`, violando a ordem topológica do DAG composto.
2. `finish_bug_proposal` sem `wave_number` em um BUG multi-onda congela todas as
   ondas de uma vez (`persist_bug_rca_and_freeze_waves`) e consolida o Change
   Proposal mesmo com predecessores ainda `PENDING`.

Todos os testes são herméticos (tmp_path, sem rede e sem GitHub CLI).
"""

from pathlib import Path

import pytest

from harness_state.bug import create_bug_proposal, finish_bug_proposal
from harness_state.change_orchestrator import approve_change_proposal, run_change_wave
from harness_state.models import (
    AffectedCapability,
    BugClassification,
    EscapeStage,
    ExecutionWave,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.spec.lifecycle import create_change_proposal, load_change_proposal

SPOKE_NAME = "demo-spoke"
REPO_SLUG = "org/demo-spoke"
HUB_REPO_SLUG = "org/demo-spec-hub"
HUB_SHA = "deadbeef"
CHANGE_ID = "BUG-003"


def write_capability(
    hub_dir: Path,
    capability_id: str,
    req_wikilinks: list[str],
) -> None:
    """Cria uma Living Capability mínima declarando requisitos.

    Args:
        hub_dir: Raiz do spec-hub de teste.
        capability_id: Identificador da capability.
        req_wikilinks: Wikilinks dos requisitos declarados (ex: `["[[REQ-LC-02]]"]`).
    """
    cap_dir = hub_dir / "capabilities" / capability_id
    cap_dir.mkdir(parents=True, exist_ok=True)
    reqs_block = "".join(f"  - '{link}'\n" for link in req_wikilinks)
    (cap_dir / f"{capability_id}.md").write_text(
        "---\n"
        "type: capability\n"
        f"capability_id: {capability_id}\n"
        "product: harness\n"
        "status: active\n"
        "phase: 2\n"
        'version: "0.1.0"\n'
        "depends_on_capabilities: []\n"
        "contracts: []\n"
        "requirements:\n"
        f"{reqs_block}"
        "---\n\n"
        f"# {capability_id}\n",
        encoding="utf-8",
    )


def write_requirement(hub_dir: Path, capability_id: str, req_id: str) -> None:
    """Cria o arquivo `REQ-*.md` do requisito na capability informada.

    Args:
        hub_dir: Raiz do spec-hub de teste.
        capability_id: Capability dona do requisito.
        req_id: Identificador do requisito.
    """
    cap_dir = hub_dir / "capabilities" / capability_id
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / f"{req_id}.md").write_text(
        "---\n"
        "type: requirement\n"
        f"req_id: {req_id}\n"
        f"capability: '[[{capability_id}]]'\n"
        "phase: 2\n"
        "status: active\n"
        "contracts: []\n"
        "test_refs: []\n"
        "---\n\n"
        f"# {req_id}\n",
        encoding="utf-8",
    )


def build_lock_hub(tmp_path: Path) -> Path:
    """Cria spec-hub com `spec-lifecycle` declarando e materializando `REQ-LC-02`.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Raiz do spec-hub criado.
    """
    hub_dir = tmp_path / "demo-spec-hub"
    write_capability(hub_dir, "spec-lifecycle", ["[[REQ-LC-02]]"])
    write_requirement(hub_dir, "spec-lifecycle", "REQ-LC-02")
    return hub_dir


def build_spoke(tmp_path: Path) -> Path:
    """Cria o diretório local do repositório spoke.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Caminho do diretório do spoke.
    """
    spoke_dir = tmp_path / SPOKE_NAME
    spoke_dir.mkdir(parents=True, exist_ok=True)
    return spoke_dir


def build_bug_spoke(tmp_path: Path) -> tuple[Path, Path]:
    """Cria spec-hub com contrato AST válido e spoke com teste `@pytest.mark.spec`.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Tupla `(raiz do spec-hub, raiz do spoke)`.
    """
    hub_dir = tmp_path / "demo-spec-hub"
    cap_dir = hub_dir / "capabilities" / "spec-lifecycle"
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "spec-lifecycle.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: spec-lifecycle\n"
        "product: harness\n"
        "status: active\n"
        "phase: 2\n"
        "depends_on_capabilities: []\n"
        "code_owners:\n"
        f"  - repo: {REPO_SLUG}\n"
        "    path: src/pkg/app.py\n"
        "    symbols:\n"
        "      - greet\n"
        "contracts:\n"
        '  - symbol: "demo-spoke:src/pkg/app.py::greet"\n'
        '    signature: "(name: str) -> str"\n'
        "requirements:\n"
        '  - "[[REQ-LC-02]]"\n'
        "---\n\n"
        "# spec-lifecycle\n",
        encoding="utf-8",
    )
    write_requirement(hub_dir, "spec-lifecycle", "REQ-LC-02")

    spoke_dir = tmp_path / SPOKE_NAME
    (spoke_dir / "src" / "pkg").mkdir(parents=True, exist_ok=True)
    (spoke_dir / "src" / "pkg" / "app.py").write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    (spoke_dir / "tests").mkdir(parents=True, exist_ok=True)
    (spoke_dir / "tests" / "test_app.py").write_text(
        "import pytest\n\n"
        '@pytest.mark.spec("REQ-LC-02")\n'
        '@pytest.mark.bug("ISSUE-903")\n'
        "def test_greet_contract() -> None:\n"
        '    """Business Rule: greet retorna saudação formatada."""\n'
        "    assert len('hi') == 2\n",
        encoding="utf-8",
    )
    return hub_dir, spoke_dir


def build_wave(
    number: int,
    depends_on: list[int] | None = None,
    status: str = "PENDING",
) -> ExecutionWave:
    """Constrói uma `ExecutionWave` do spoke `org/demo-spoke` para `REQ-LC-02`.

    Args:
        number: Número da onda.
        depends_on: Ondas predecessoras (default: nenhuma).
        status: Estado inicial da onda.

    Returns:
        Instância de `ExecutionWave` pronta para o Change Proposal.
    """
    return ExecutionWave(
        wave=number,
        capability="spec-lifecycle",
        repo=REPO_SLUG,
        requirements=["REQ-LC-02"],
        depends_on=list(depends_on or []),
        status=status,
    )


def build_change(
    hub_dir: Path,
    waves: list[ExecutionWave],
    requirements: list[str] | None = None,
    change_id: str = CHANGE_ID,
) -> Path:
    """Cria um Change Proposal com as ondas explícitas informadas.

    Args:
        hub_dir: Raiz do spec-hub de teste.
        waves: Ondas que compõem o Change Proposal.
        requirements: REQ-IDs declarados na capability afetada.
        change_id: Identificador explícito do Change Proposal.

    Returns:
        Caminho do arquivo do Change Proposal em `changes/active/`.
    """
    return create_change_proposal(
        title="Ordem topológica no despacho e fechamento multi-onda",
        primary_capability="spec-lifecycle",
        spec_hub_dir=hub_dir,
        change_type="bug",
        affected_capabilities=[
            AffectedCapability(
                capability="spec-lifecycle",
                role="upstream-contract",
                requirements=list(requirements or ["REQ-LC-02"]),
            )
        ],
        execution_waves=waves,
        change_id=change_id,
    )


def stub_agent_executor(**_kwargs: object) -> str:
    """Executor determinístico de agente usado no despacho de onda em teste.

    Args:
        **_kwargs: Argumentos de execução do runner (ignorados).

    Returns:
        Confirmação sintética de execução.
    """
    return "ok:stub"


def approve_gate2(
    change_path: Path,
    hub_dir: Path,
    workspace_root: Path,
    spec_hub_repo: str = HUB_REPO_SLUG,
) -> dict:
    """Aprova o Change Proposal no Gate 2 com proveniência pinada do spec-hub.

    Args:
        change_path: Caminho do Change Proposal.
        hub_dir: Raiz do spec-hub.
        workspace_root: Raiz do workspace com os spokes locais.
        spec_hub_repo: Slug `owner/repo` do spec-hub.

    Returns:
        Payload retornado por `approve_change_proposal`.
    """
    return approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=workspace_root,
        spec_hub_repo=spec_hub_repo,
        spec_hub_sha=HUB_SHA,
    )


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-003")
def test_run_change_wave_refuses_blocked_wave_with_unfrozen_predecessors(
    tmp_path: Path,
) -> None:
    """Business Rule: o despacho de onda (`run_change_wave`) não pode executar uma onda cujo predecessor (`depends_on`) ainda não está `FROZEN` — a onda `BLOCKED` deve ser recusada (`blocked=True`, sem executar o runner) para preservar a ordem topológica do DAG composto."""
    hub_dir = build_lock_hub(tmp_path)
    build_spoke(tmp_path)
    change_path = build_change(
        hub_dir,
        waves=[build_wave(1), build_wave(2, depends_on=[1], status="BLOCKED")],
    )
    approve_gate2(change_path, hub_dir, tmp_path)

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        wave_number=2,
        enforce_fail_first=False,
        sync_workspace=False,
        runner=PydanticCoderRunner(agent_executor=stub_agent_executor),
    )

    assert result["blocked"] is True
    assert "exit_code" not in result
    statuses = [
        wave.status for wave in load_change_proposal(change_path).execution_waves
    ]
    assert statuses == ["PENDING", "BLOCKED"]


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-003")
def test_finish_bug_proposal_without_wave_refuses_out_of_order_multiwave(
    tmp_path: Path,
) -> None:
    """Business Rule: fechar um BUG multi-onda (`finish_bug_proposal`) sem informar a onda concluída não pode congelar todas as ondas e consolidar de uma vez — enquanto `Wave 2` depende de `Wave 1` ainda `PENDING`, o fechamento deve ser recusado com erro explícito, preservando o Change Proposal e a ordem topológica do DAG composto."""
    hub_dir, spoke_dir = build_bug_spoke(tmp_path)
    bug_path = create_bug_proposal(
        title="Fechamento multi-onda fora de ordem topológica sem onda explícita",
        primary_capability="spec-lifecycle",
        classification=BugClassification.TYPE_A_VIOLATION,
        spec_hub_dir=hub_dir,
        req_ids=["REQ-LC-02"],
        execution_waves=[
            build_wave(1),
            build_wave(2, depends_on=[1], status="BLOCKED"),
        ],
    )
    approve_gate2(bug_path, hub_dir, tmp_path)

    with pytest.raises(ValueError):
        finish_bug_proposal(
            bug_path=bug_path,
            spec_hub_dir=hub_dir,
            repo_dir=spoke_dir,
            escape_stage=EscapeStage.TEST_GAP,
            ishikawa_axis="Medição/Testes",
            root_cause_category="wave_order_not_enforced",
            proposed_prevention="Recusar fechamento multi-onda sem onda explícita.",
            wave_number=None,
            promote_prompts=False,
            emit_es_telemetry=False,
        )

    assert bug_path.is_file()
    statuses = [
        wave.status for wave in load_change_proposal(bug_path).execution_waves
    ]
    assert statuses == ["PENDING", "BLOCKED"]
