"""Testes de regressão BUG-003 — proveniência, espelho e ordem topológica no ciclo de vida.

Complementam `tests/unit/test_bug_001_change_lifecycle_lockfile_per_wave.py` e
`tests/unit/test_bug_002_change_lifecycle_residuals.py`, fechando defeitos que
sobreviveram às duas rodadas anteriores do ciclo de vida de Change Proposal:

1. A reemissão do lockfile de uma onda anterior (`run_change_wave`) grava o
   espelho `.harness/spec-lock.json` incondicionalmente, regredindo o espelho
   para a onda antiga mesmo quando ele já apontava para a última onda emitida
   no Gate 2.
2. `advance_gate` (`harness-mcp`) e `finish_bug_proposal` congelam ondas cujos
   predecessores (`depends_on`) ainda não estão `FROZEN`, violando a ordem
   topológica do DAG composto.
3. O Gate 2 persiste `spec_hub_repo: ""` no lockfile read-only quando o slug do
   spec-hub não é passado explicitamente, mesmo quando o `origin` do spec-hub
   identifica `owner/repo` — proveniência vazia no artefato autoritativo.

Todos os testes são herméticos (tmp_path, sem rede e sem GitHub CLI).
"""

import json
import subprocess
from pathlib import Path

import pytest

from harness_state.bug import create_bug_proposal, finish_bug_proposal
from harness_state.change_orchestrator import approve_change_proposal, run_change_wave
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
    create_change_proposal,
    extract_yaml_frontmatter,
    load_change_proposal,
)

HARNESS_DIR_NAME = ".harness"
MIRROR_LOCK_NAME = "spec-lock.json"
SPOKE_NAME = "demo-spoke"
REPO_SLUG = "org/demo-spoke"
HUB_REPO_SLUG = "org/demo-spec-hub"
HUB_REMOTE_URL = f"https://github.com/{HUB_REPO_SLUG}.git"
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


def init_hub_git_origin(hub_dir: Path, remote_url: str) -> None:
    """Inicializa o spec-hub como repositório Git com `origin` apontando ao GitHub.

    Args:
        hub_dir: Raiz do spec-hub de teste.
        remote_url: URL do remoto `origin` do spec-hub.
    """
    subprocess.run(
        ["git", "init", "--quiet", str(hub_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(hub_dir), "remote", "add", "origin", remote_url],
        capture_output=True,
        text=True,
        check=True,
    )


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
        title="Proveniência, espelho e ordem topológica do ciclo de vida",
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
def test_wave_redispatch_never_regresses_spec_lock_mirror(tmp_path: Path) -> None:
    """Business Rule: reemitir o lockfile de uma onda anterior (redespacho de `Wave 1` depois de o Gate 2 já ter emitido `Wave 2`) não pode regredir o espelho `.harness/spec-lock.json`, que deve permanecer apontando para a última onda emitida, com `sha256` coerente."""
    hub_dir = build_lock_hub(tmp_path)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(hub_dir, waves=[build_wave(1), build_wave(2)])
    approve_gate2(change_path, hub_dir, tmp_path)
    before = read_lock(mirror_lock_path(spoke_dir))
    assert before["wave"] == 2

    result = run_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        wave_number=1,
        enforce_fail_first=False,
        sync_workspace=False,
        runner=PydanticCoderRunner(agent_executor=stub_agent_executor),
    )

    assert result["blocked"] is False
    after = read_lock(mirror_lock_path(spoke_dir))
    assert after["wave"] == 2
    assert after["change_id"] == CHANGE_ID
    assert after["sha256"] == compute_lockfile_sha256(after)
    assert read_lock(wave_lock_path(spoke_dir, CHANGE_ID, 1))["wave"] == 1


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-003")
def test_advance_gate_rejects_freezing_wave_before_its_predecessors(
    tmp_path: Path,
) -> None:
    """Business Rule: congelar uma onda cujo predecessor (`depends_on`) ainda não está `FROZEN` deve ser recusado com erro explícito, preservando o Change Proposal e os lockfiles no estado anterior — a ordem topológica do DAG composto é invariante do ciclo de vida."""
    hub_dir = build_lock_hub(tmp_path)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(
        hub_dir,
        waves=[build_wave(1), build_wave(2, depends_on=[1], status="BLOCKED")],
    )
    approve_gate2(change_path, hub_dir, tmp_path)
    server = create_mcp_server(hub_dir, tmp_path)

    with pytest.raises(ValueError):
        server.call_tool(
            "advance_gate",
            {"change_path": str(change_path), "wave_number": 2},
        )

    statuses = [
        wave.status for wave in load_change_proposal(change_path).execution_waves
    ]
    assert statuses == ["PENDING", "BLOCKED"]
    first_lock = read_lock(wave_lock_path(spoke_dir, CHANGE_ID, 1))
    assert first_lock["wave_status"] == "PENDING"
    assert first_lock["sha256"] == compute_lockfile_sha256(first_lock)
    assert not wave_lock_path(spoke_dir, CHANGE_ID, 2).exists()


@pytest.mark.spec("REQ-BL-01")
@pytest.mark.bug("BUG-003")
def test_finish_bug_proposal_rejects_out_of_order_wave_closing(
    tmp_path: Path,
) -> None:
    """Business Rule: o ciclo de bug (`finish_bug_proposal`) não pode congelar uma onda fora de ordem topológica — fechar `Wave 2` enquanto `Wave 1`, seu predecessor em `depends_on`, permanece `PENDING` deve falhar com erro explícito sem congelar nenhuma onda."""
    hub_dir, spoke_dir = build_bug_spoke(tmp_path)
    bug_path = create_bug_proposal(
        title="Fechamento de onda fora de ordem topológica no ciclo de bug",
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
            proposed_prevention="Bloquear congelamento fora da ordem topológica.",
            wave_number=2,
            promote_prompts=False,
            emit_es_telemetry=False,
        )

    statuses = [
        wave.status for wave in load_change_proposal(bug_path).execution_waves
    ]
    assert statuses == ["PENDING", "BLOCKED"]


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-003")
def test_gate2_lockfile_resolves_spec_hub_repo_from_hub_origin(
    tmp_path: Path,
) -> None:
    """Business Rule: ao aprovar no Gate 2 o lockfile read-only da onda deve ser emitido com proveniência completa (`spec_hub_repo` preenchido e pinado no Change Proposal); quando o slug não é informado explicitamente, ele deve ser resolvido a partir do `origin` do spec-hub, nunca persistindo `spec_hub_repo: ""`."""
    hub_dir = build_lock_hub(tmp_path)
    init_hub_git_origin(hub_dir, HUB_REMOTE_URL)
    spoke_dir = build_spoke(tmp_path)
    change_path = build_change(hub_dir, waves=[build_wave(1)])

    result = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_sha=HUB_SHA,
    )

    assert result["status"] == "APPROVED"
    lock_path = wave_lock_path(spoke_dir, CHANGE_ID, 1)
    assert lock_path.is_file()
    payload = read_lock(lock_path)
    assert payload["spec_hub_repo"] == HUB_REPO_SLUG
    assert payload["spec_hub_sha"] == HUB_SHA
    assert payload["sha256"] == compute_lockfile_sha256(payload)

    frontmatter, _ = extract_yaml_frontmatter(
        change_path.read_text(encoding="utf-8")
    )
    assert frontmatter.get("spec_hub_repo") == HUB_REPO_SLUG
