"""Testes de regressão BUG-002 — defeitos residuais do ciclo de vida de Change Proposal.

Complementam `tests/unit/test_bug_001_change_lifecycle_lockfile_per_wave.py`
(lockfile por onda, `wave_status`, REQs órfãs) fechando as lacunas que
remanesceram após o BUG-001:

1. O despacho da onda (`run_change_wave`) reemite o lockfile e precisa
   preservar a proveniência pinada no Gate 2 (`spec_hub_repo` não vazio e
   `spec_hub_sha` do commit imutável) — hoje o artefato é persistido com
   `spec_hub_repo: ""` e `spec_hub_sha: "local"`, sem qualquer falha.
2. Congelar a onda pelo Control Plane MCP (`advance_gate`) ou pelo fluxo de
   bug (`finish_bug_proposal`) precisa refletir `wave_status: FROZEN` no
   lockfile autoritativo do spoke, em paridade com `finish_change_wave`.
3. O espelho `.harness/spec-lock.json` precisa continuar apontando para a onda
   mais recentemente emitida; congelar uma onda anterior não pode regredi-lo.
4. `consolidate_change_proposal` precisa materializar o arquivo `REQ-*.md` de
   requisitos adicionados (`ADD_REQ`) em vez de deixar wikilink órfão na
   capability consolidada.
5. O fechamento de um BUG de onda única (`finish_bug_proposal` no caminho de
   consolidação final) precisa congelar o lockfile autoritativo da onda no
   spoke — hoje o artefato permanece `wave_status: PENDING` após consolidar.

Todos os testes são herméticos (tmp_path, sem rede e sem GitHub CLI).
"""

import json
from pathlib import Path

import pytest

from harness_state.bug import create_bug_proposal, finish_bug_proposal
from harness_state.change_orchestrator import (
    approve_change_proposal,
    finish_change_wave,
    run_change_wave,
)
from harness_state.mcp_server import create_mcp_server
from harness_state.models import (
    AffectedCapability,
    BugClassification,
    EscapeStage,
    ExecutionWave,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.spec.lifecycle import (
    LOCKFILES_DIR_NAME,
    compute_lockfile_sha256,
    consolidate_change_proposal,
    create_change_proposal,
    extract_yaml_frontmatter,
    load_change_proposal,
)

HARNESS_DIR_NAME = ".harness"
MIRROR_LOCK_NAME = "spec-lock.json"
SPOKE_NAME = "demo-spoke"
REPO_SLUG = "org/demo-spoke"
HUB_REPO_SLUG = "org/demo-spec-hub"
HUB_SHA = "deadbeef"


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
        '@pytest.mark.bug("ISSUE-901")\n'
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
    change_id: str = "BUG-002",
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
        title="Defeitos residuais do ciclo de vida de Change Proposal",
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


def wave_lock_path(spoke_dir: Path, change_id: str, wave_number: int) -> Path:
    """Resolve o caminho do lockfile autoritativo de uma onda no spoke.

    Args:
        spoke_dir: Raiz local do spoke.
        change_id: Identificador do Change Proposal.
        wave_number: Número da onda.

    Returns:
        Caminho `.harness/spec-locks/<change-id>-w<N>.json`.
    """
    file_name = f"{change_id.strip().lower()}-w{wave_number}.json"
    return spoke_dir / HARNESS_DIR_NAME / LOCKFILES_DIR_NAME / file_name


def mirror_lock_path(spoke_dir: Path) -> Path:
    """Resolve o caminho do espelho read-only `.harness/spec-lock.json`.

    Args:
        spoke_dir: Raiz local do spoke.

    Returns:
        Caminho do espelho de lockfile do spoke.
    """
    return spoke_dir / HARNESS_DIR_NAME / MIRROR_LOCK_NAME


def read_lock(path: Path) -> dict:
    """Lê um lockfile JSON do spoke garantindo payload dicionário.

    Args:
        path: Caminho do lockfile.

    Returns:
        Payload JSON decodificado.
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def stub_agent_executor(**_kwargs: object) -> str:
    """Executor determinístico de agente usado no despacho de onda em teste.

    Args:
        **_kwargs: Argumentos de execução do runner (ignorados).

    Returns:
        Confirmação sintética de execução.
    """
    return "ok:stub"


def approve_gate2(change_path: Path, hub_dir: Path, workspace_root: Path) -> dict:
    """Aprova o Change Proposal no Gate 2 com proveniência pinada do spec-hub.

    Args:
        change_path: Caminho do Change Proposal.
        hub_dir: Raiz do spec-hub.
        workspace_root: Raiz do workspace com os spokes locais.

    Returns:
        Payload retornado por `approve_change_proposal`.
    """
    return approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=workspace_root,
        spec_hub_repo=HUB_REPO_SLUG,
        spec_hub_sha=HUB_SHA,
    )


def finish_bug_at_wave(
    bug_path: Path,
    hub_dir: Path,
    spoke_dir: Path,
    wave_number: int,
) -> dict:
    """Finaliza o BUG informado na onda indicada com RCA preenchida.

    Args:
        bug_path: Caminho do `BUG-*.md` em `changes/active/`.
        hub_dir: Raiz do spec-hub.
        spoke_dir: Raiz local do spoke onde o fix foi implementado.
        wave_number: Onda concluída pelo fechamento do bug.

    Returns:
        Payload retornado por `finish_bug_proposal`.
    """
    return finish_bug_proposal(
        bug_path=bug_path,
        spec_hub_dir=hub_dir,
        repo_dir=spoke_dir,
        escape_stage=EscapeStage.TEST_GAP,
        ishikawa_axis="Medição/Testes",
        root_cause_category="wave_state_not_propagated",
        proposed_prevention="Propagar wave_status FROZEN ao lockfile no ciclo de bug.",
        wave_number=wave_number,
        promote_prompts=False,
        emit_es_telemetry=False,
    )


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-002")
def test_run_change_wave_preserves_gate2_lockfile_provenance(tmp_path: Path) -> None:
    """Business Rule: o despacho da onda (`run_change_wave`) reemite o lockfile e deve preservar a proveniência pinada no Gate 2 (`spec_hub_repo` não vazio e `spec_hub_sha` do commit imutável do spec-hub), nunca persistindo `spec_hub_repo: ""` nem `spec_hub_sha: "local"` sem falha."""
    hub_dir = build_lock_hub(tmp_path)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(
        hub_dir,
        waves=[
            build_wave(1),
            build_wave(2, depends_on=[1], status="BLOCKED"),
        ],
    )
    approve_gate2(change_path, hub_dir, tmp_path)
    lock_path = wave_lock_path(spoke_dir, "BUG-002", 1)
    assert read_lock(lock_path)["spec_hub_repo"] == HUB_REPO_SLUG

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        sync_workspace=False,
        runner=PydanticCoderRunner(agent_executor=stub_agent_executor),
    )

    assert result["blocked"] is False
    payload = read_lock(lock_path)
    assert payload["spec_hub_repo"] == HUB_REPO_SLUG
    assert payload["spec_hub_sha"] == HUB_SHA
    assert payload["sha256"] == compute_lockfile_sha256(payload)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-002")
def test_mcp_advance_gate_refreshes_spoke_wave_lockfile_to_frozen(
    tmp_path: Path,
) -> None:
    """Business Rule: avançar o gate via `harness-mcp` (`advance_gate`) deve refletir `wave_status: FROZEN` no lockfile autoritativo da onda no spoke, com `sha256` revalidado — paridade com `finish_change_wave`."""
    hub_dir = build_lock_hub(tmp_path)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(
        hub_dir,
        waves=[
            build_wave(1),
            build_wave(2, depends_on=[1], status="BLOCKED"),
        ],
    )
    approve_gate2(change_path, hub_dir, tmp_path)
    lock_path = wave_lock_path(spoke_dir, "BUG-002", 1)
    before = read_lock(lock_path)
    assert before["wave_status"] == "PENDING"

    server = create_mcp_server(hub_dir, tmp_path)
    outcome = server.call_tool(
        "advance_gate",
        {"change_path": str(change_path), "wave_number": 1},
    )

    assert outcome["wave_status"] == "FROZEN"
    after = read_lock(lock_path)
    assert after["wave_status"] == "FROZEN"
    assert after["sha256"] == compute_lockfile_sha256(after)
    assert after["sha256"] != before["sha256"]


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-002")
def test_finish_bug_proposal_refreshes_frozen_wave_lockfile(tmp_path: Path) -> None:
    """Business Rule: congelar uma onda intermediária pelo ciclo de bug (`finish_bug_proposal`) deve atualizar o lockfile autoritativo daquela onda no spoke para `wave_status: FROZEN` com `sha256` revalidado, sem deixar o artefato em `PENDING`."""
    hub_dir, spoke_dir = build_bug_spoke(tmp_path)
    bug_path = create_bug_proposal(
        title="Lockfile da onda permanece PENDING após congelamento do bug",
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
    change_id = load_change_proposal(bug_path).change_id
    lock_path = wave_lock_path(spoke_dir, change_id, 1)
    before = read_lock(lock_path)
    assert before["wave_status"] == "PENDING"

    outcome = finish_bug_at_wave(bug_path, hub_dir, spoke_dir, 1)

    assert outcome["wave_status"] == "FROZEN"
    assert outcome["consolidated"] is False
    after = read_lock(lock_path)
    assert after["wave_status"] == "FROZEN"
    assert after["sha256"] == compute_lockfile_sha256(after)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-002")
def test_consolidate_change_proposal_materializes_added_requirement_file(
    tmp_path: Path,
) -> None:
    """Business Rule: ao consolidar um Change Proposal que adiciona um REQ-ID ainda sem arquivo próprio (`ADD_REQ`), o fechamento deve materializar `capabilities/<cap>/REQ-*.md` em vez de deixar um wikilink órfão na capability consolidada."""
    hub_dir = tmp_path / "demo-spec-hub"
    write_capability(hub_dir, "spec-lifecycle", ["[[REQ-LC-02]]"])
    write_requirement(hub_dir, "spec-lifecycle", "REQ-LC-02")
    change_path = build_change(
        hub_dir,
        waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo=REPO_SLUG,
                requirements=["REQ-LC-02", "REQ-LC-99"],
                depends_on=[],
                status="FROZEN",
            )
        ],
        requirements=["REQ-LC-02", "REQ-LC-99"],
    )

    consolidate_change_proposal(change_path, hub_dir)

    cap_dir = hub_dir / "capabilities" / "spec-lifecycle"
    new_req_path = cap_dir / "REQ-LC-99.md"
    assert new_req_path.is_file()
    new_req_fm, _ = extract_yaml_frontmatter(
        new_req_path.read_text(encoding="utf-8")
    )
    assert new_req_fm["req_id"] == "REQ-LC-99"
    assert "spec-lifecycle" in str(new_req_fm["capability"])
    assert new_req_fm["status"] in {"planned", "active"}

    cap_text = (cap_dir / "spec-lifecycle.md").read_text(encoding="utf-8")
    assert "[[REQ-LC-99]]" in cap_text


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-002")
def test_freezing_earlier_wave_does_not_regress_spec_lock_mirror(
    tmp_path: Path,
) -> None:
    """Business Rule: congelar uma onda anterior não pode regredir o espelho `.harness/spec-lock.json`, que deve continuar apontando para a onda mais recentemente emitida no Gate 2, mantendo `sha256` coerente."""
    hub_dir = build_lock_hub(tmp_path)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(hub_dir, waves=[build_wave(1), build_wave(2)])
    approve_gate2(change_path, hub_dir, tmp_path)
    mirror_path = mirror_lock_path(spoke_dir)
    assert read_lock(mirror_path)["wave"] == 2

    finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=1,
        workspace_root=tmp_path,
    )

    frozen = read_lock(wave_lock_path(spoke_dir, "BUG-002", 1))
    assert frozen["wave_status"] == "FROZEN"
    assert frozen["sha256"] == compute_lockfile_sha256(frozen)

    mirror = read_lock(mirror_path)
    assert mirror["wave"] == 2
    assert mirror["wave_status"] == "PENDING"
    assert mirror["sha256"] == compute_lockfile_sha256(mirror)


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-002")
def test_finish_single_wave_bug_proposal_freezes_lockfile_on_consolidation(
    tmp_path: Path,
) -> None:
    """Business Rule: o fechamento de um BUG de onda única (`finish_bug_proposal` no caminho de consolidação final) deve congelar o lockfile autoritativo da onda no spoke com `wave_status: FROZEN` e `sha256` revalidado, em paridade com `finish_change_wave` — o artefato não pode permanecer `PENDING` após a consolidação."""
    hub_dir, spoke_dir = build_bug_spoke(tmp_path)
    bug_path = create_bug_proposal(
        title="Lockfile da onda única permanece PENDING após consolidar o bug",
        primary_capability="spec-lifecycle",
        classification=BugClassification.TYPE_A_VIOLATION,
        spec_hub_dir=hub_dir,
        req_ids=["REQ-LC-02"],
        execution_waves=[build_wave(1)],
    )
    approve_gate2(bug_path, hub_dir, tmp_path)
    change_id = load_change_proposal(bug_path).change_id
    lock_path = wave_lock_path(spoke_dir, change_id, 1)
    before = read_lock(lock_path)
    assert before["wave_status"] == "PENDING"

    outcome = finish_bug_at_wave(bug_path, hub_dir, spoke_dir, 1)

    assert outcome["consolidated"] is True
    after = read_lock(lock_path)
    assert after["wave_status"] == "FROZEN"
    assert after["sha256"] == compute_lockfile_sha256(after)
    assert after["sha256"] != before["sha256"]

    mirror = read_lock(mirror_lock_path(spoke_dir))
    assert mirror["wave"] == 1
    assert mirror["wave_status"] == "FROZEN"
    assert mirror["sha256"] == compute_lockfile_sha256(mirror)
