"""Testes de regressão BUG-001 — lockfile por onda, estado de onda e REQs órfãs.

Contrato esperado (Gate 2 / emissão de lockfile, REQ-LC-02):

1. O lockfile de cada onda vive em `.harness/spec-locks/<change-id>-w<N>.json`
   (autoritativo) e `.harness/spec-lock.json` permanece como espelho read-only
   da última onda emitida (compatibilidade retroativa).
2. O payload carrega `wave_status` (`PENDING`/`BLOCKED`/`FROZEN`) e o digest
   `sha256` acompanha o payload atual via `compute_lockfile_sha256`.
3. `enrich_spec_lockfile` publica `orphan_reqs`: REQ-ID inexistente no catálogo
   do spec-hub ou pertencente a outra capability — sem filtrar `req_ids`.
4. `approve_change_proposal` falha rápido (`ValueError`) quando qualquer onda
   ativa carrega REQ-ID órfão, sem deixar o Change Proposal meio-aprovado.
5. `finish_change_wave(..., workspace_root=...)` atualiza o lockfile da onda
   congelada para `wave_status="FROZEN"` com `sha256` revalidado.
6. A emissão do lockfile no Gate 2 não pode degradar o gate determinístico de
   pre-commit provisionado em todo spoke por `harness init` (lint, complexidade
   em ratchet e fronteiras arquiteturais, fail-closed — REQ-BL-018): o hook
   permanece instalado e executável no spoke que recebeu o lockfile da onda.
"""

import json
from pathlib import Path

import pytest

from harness_state.change_orchestrator import (
    approve_change_proposal,
    continue_change_proposal,
    finish_change_wave,
    write_wave_lockfile,
)
from harness_state.installer import install_module_harness
from harness_state.models import AffectedCapability, ChangeProposal, ExecutionWave
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.roles import AgentRole
from harness_state.spec.lifecycle import (
    compute_lockfile_sha256,
    create_change_proposal,
    enrich_spec_lockfile,
    generate_spec_lockfile,
    load_change_proposal,
)

LOCK_DIR_NAME = "spec-locks"

GATE_HOOK_COMMANDS = (
    "ruff check",
    "isort --check-only",
    "complexipy",
    "lint-imports",
)


def write_capability(hub_dir: Path, capability_id: str, req_wikilink: str) -> None:
    """Cria uma Living Capability mínima declarando um requisito.

    Args:
        hub_dir: Raiz do spec-hub de teste.
        capability_id: Identificador da capability.
        req_wikilink: Wikilink do requisito declarado (ex: `[[REQ-LC-01]]`).
    """
    cap_dir = hub_dir / "capabilities" / capability_id
    cap_dir.mkdir(parents=True, exist_ok=True)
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
        f"  - '{req_wikilink}'\n"
        "---\n\n"
        f"# {capability_id}\n",
        encoding="utf-8",
    )


def write_requirement(hub_dir: Path, capability_id: str, req_id: str) -> None:
    """Cria o arquivo de requisito (`REQ-*.md`) dono de `req_id`.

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


def build_bug001_hub(tmp_path: Path) -> Path:
    """Cria spec-hub com `spec-lifecycle` (REQ-LC-01) e `bug-lifecycle` (REQ-BL-01).

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Raiz do spec-hub criado.
    """
    hub_dir = tmp_path / "demo-spec-hub"
    write_capability(hub_dir, "spec-lifecycle", "[[REQ-LC-01]]")
    write_requirement(hub_dir, "spec-lifecycle", "REQ-LC-01")
    write_capability(hub_dir, "bug-lifecycle", "[[REQ-BL-01]]")
    write_requirement(hub_dir, "bug-lifecycle", "REQ-BL-01")
    return hub_dir


def build_spoke(tmp_path: Path, name: str = "demo-spoke") -> Path:
    """Cria o diretório local do repositório spoke.

    Args:
        tmp_path: Diretório temporário do teste.
        name: Nome curto do repositório.

    Returns:
        Caminho do diretório do spoke.
    """
    spoke_dir = tmp_path / name
    spoke_dir.mkdir(parents=True, exist_ok=True)
    return spoke_dir


def provision_deterministic_gate_spoke(tmp_path: Path) -> Path:
    """Provisiona o spoke com o gate determinístico de pre-commit via `harness init`.

    Args:
        tmp_path: Diretório temporário do teste.

    Returns:
        Raiz do spoke com `.harness/hooks/pre-commit` instalado e executável.
    """
    spoke_dir = build_spoke(tmp_path)
    (spoke_dir / "pyproject.toml").write_text(
        "[project]\nname = 'demo-spoke'\n", encoding="utf-8"
    )
    (spoke_dir / ".git" / "hooks").mkdir(parents=True, exist_ok=True)
    install_module_harness(spoke_dir, force=True)
    return spoke_dir


def build_change_with_two_waves(
    hub_dir: Path,
    requirements: list[str],
    change_id: str = "BUG-001",
) -> Path:
    """Cria Change Proposal com duas ondas no mesmo spoke (onda 2 `BLOCKED`).

    Args:
        hub_dir: Raiz do spec-hub de teste.
        requirements: REQ-IDs declarados nas ondas.
        change_id: Identificador explícito do Change Proposal.

    Returns:
        Caminho do arquivo do Change Proposal em `changes/active/`.
    """
    return create_change_proposal(
        title="Lockfile por onda e estado de onda",
        primary_capability="spec-lifecycle",
        spec_hub_dir=hub_dir,
        change_type="bug",
        affected_capabilities=[
            AffectedCapability(
                capability="spec-lifecycle",
                role="upstream-contract",
                requirements=list(requirements),
            )
        ],
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=list(requirements),
                depends_on=[],
                status="PENDING",
            ),
            ExecutionWave(
                wave=2,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=list(requirements),
                depends_on=[1],
                status="BLOCKED",
            ),
        ],
        change_id=change_id,
    )


def list_lockfiles(lock_dir: Path) -> list[str]:
    """Lista nomes de lockfiles por onda em ordem determinística.

    Args:
        lock_dir: Diretório `.harness/spec-locks`.

    Returns:
        Nomes em minúsculas ordenados (lista vazia se o diretório não existir).
    """
    if not lock_dir.is_dir():
        return []
    return sorted(path.name.lower() for path in lock_dir.glob("*.json"))


class RecordingRoleExecutor:
    """Executor de papéis determinístico para execução de onda em teste."""

    def __init__(self) -> None:
        """Inicializa o registro de papéis chamados."""
        self.called_roles: list[AgentRole] = []

    def __call__(self, role: AgentRole, brief: str, _dir: Path) -> str:
        """Registra o papel chamado e devolve um output sintético.

        Args:
            role: Papel acionado pelo runtime.
            brief: Brief entregue ao papel.
            _dir: Diretório de trabalho do spoke.

        Returns:
            String sintética de confirmação.
        """
        self.called_roles.append(role)
        return f"ok:{role.value}:{len(brief)}"


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_generate_spec_lockfile_embeds_wave_state() -> None:
    """Business Rule: o lockfile da onda deve declarar `wave_status` refletindo o estado corrente da ExecutionWave (PENDING/BLOCKED) e manter o digest coerente."""
    change = ChangeProposal(
        change_id="BUG-001",
        change_type="bug",
        status="APPROVED",
        primary_capability="spec-lifecycle",
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=["REQ-LC-01"],
                depends_on=[],
                status="PENDING",
            ),
            ExecutionWave(
                wave=2,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=["REQ-LC-01"],
                depends_on=[1],
                status="BLOCKED",
            ),
        ],
    )

    first = generate_spec_lockfile(change, change.execution_waves[0], "sha-abc")
    second = generate_spec_lockfile(change, change.execution_waves[1], "sha-abc")

    assert first["wave_status"] == "PENDING"
    assert second["wave_status"] == "BLOCKED"
    assert first["sha256"] == compute_lockfile_sha256(first)
    assert second["sha256"] == compute_lockfile_sha256(second)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_write_wave_lockfile_persists_one_file_per_wave_without_clobbering(
    tmp_path: Path,
) -> None:
    """Business Rule: cada onda emitida deve ter seu próprio arquivo em `.harness/spec-locks/<change-id>-w<N>.json`, preservando as ondas anteriores e mantendo `.harness/spec-lock.json` como espelho da última emissão."""
    hub_dir = build_bug001_hub(tmp_path)
    build_spoke(tmp_path)
    change_path = build_change_with_two_waves(hub_dir, ["REQ-LC-01"])
    proposal = load_change_proposal(change_path)

    wave1_path = write_wave_lockfile(
        proposal,
        proposal.execution_waves[0],
        hub_dir,
        tmp_path,
        spec_hub_repo="org/demo-spec-hub",
        spec_hub_sha="sha-gate2",
    )
    wave2_path = write_wave_lockfile(
        proposal,
        proposal.execution_waves[1],
        hub_dir,
        tmp_path,
        spec_hub_repo="org/demo-spec-hub",
        spec_hub_sha="sha-gate2",
    )

    assert wave1_path is not None
    assert wave2_path is not None
    assert wave1_path != wave2_path
    assert wave1_path.parent.name == LOCK_DIR_NAME
    assert wave1_path.name.lower() == "bug-001-w1.json"
    assert wave2_path.name.lower() == "bug-001-w2.json"

    first = json.loads(wave1_path.read_text(encoding="utf-8"))
    second = json.loads(wave2_path.read_text(encoding="utf-8"))
    assert first["wave"] == 1
    assert first["wave_status"] == "PENDING"
    assert second["wave"] == 2
    assert second["wave_status"] == "BLOCKED"
    assert first["sha256"] == compute_lockfile_sha256(first)
    assert second["sha256"] == compute_lockfile_sha256(second)

    mirror = tmp_path / "demo-spoke" / ".harness" / "spec-lock.json"
    assert mirror.is_file()
    assert json.loads(mirror.read_text(encoding="utf-8"))["wave"] == 2


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_approve_change_proposal_emits_per_wave_lockfile_and_reports_no_orphans(
    tmp_path: Path,
) -> None:
    """Business Rule: no Gate 2 cada onda ativa recebe seu lockfile em `.harness/spec-locks/`, o resultado expõe os caminhos por onda e `orphan_reqs` fica vazio quando os REQ-IDs pertencem à capability da onda."""
    hub_dir = build_bug001_hub(tmp_path)
    build_spoke(tmp_path)
    change_path = build_change_with_two_waves(hub_dir, ["REQ-LC-01"])

    result = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_repo="org/demo-spec-hub",
        spec_hub_sha="sha-gate2",
    )

    lock_dir = tmp_path / "demo-spoke" / ".harness" / LOCK_DIR_NAME
    written_names = [Path(item).name.lower() for item in result["lockfiles_written"]]
    assert result["status"] == "APPROVED"
    assert result["active_waves"] == [1]
    assert result["orphan_reqs"] == {}
    assert list_lockfiles(lock_dir) == ["bug-001-w1.json"]
    assert "bug-001-w1.json" in written_names

    payload = json.loads((lock_dir / "bug-001-w1.json").read_text(encoding="utf-8"))
    assert payload["wave"] == 1
    assert payload["wave_status"] == "PENDING"
    assert payload["spec_hub_sha"] == "sha-gate2"
    assert payload["req_ids"] == ["REQ-LC-01"]
    assert payload["orphan_reqs"] == []
    assert payload["sha256"] == compute_lockfile_sha256(payload)
    assert (tmp_path / "demo-spoke" / ".harness" / "spec-lock.json").is_file()


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_enrich_spec_lockfile_flags_orphan_requirements_without_filtering(
    tmp_path: Path,
) -> None:
    """Business Rule: REQ-ID inexistente no catálogo (`REQ-BL-018`) ou pertencente a outra capability (`REQ-BL-01` em onda de `spec-lifecycle`) deve ser reportado em `orphan_reqs`, sem filtrar silenciosamente `req_ids`."""
    hub_dir = build_bug001_hub(tmp_path)
    change = ChangeProposal(
        change_id="BUG-001",
        change_type="bug",
        status="APPROVED",
        primary_capability="spec-lifecycle",
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=["REQ-LC-01", "REQ-BL-018", "REQ-BL-01"],
                depends_on=[],
                status="PENDING",
            )
        ],
    )
    base_lock = generate_spec_lockfile(change, change.execution_waves[0], "sha-abc")

    enriched = enrich_spec_lockfile(
        base_lock,
        spec_hub_dir=hub_dir,
        spec_hub_repo="org/demo-spec-hub",
    )

    assert sorted(enriched["orphan_reqs"]) == ["REQ-BL-01", "REQ-BL-018"]
    assert enriched["req_ids"] == ["REQ-LC-01", "REQ-BL-018", "REQ-BL-01"]
    assert enriched["requirements"] == ["REQ-LC-01", "REQ-BL-018", "REQ-BL-01"]
    assert enriched["sha256"] == compute_lockfile_sha256(enriched)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_enrich_spec_lockfile_orphan_reqs_is_empty_for_healthy_or_hubless_lockfile(
    tmp_path: Path,
) -> None:
    """Business Rule: `orphan_reqs` deve existir sempre — vazio quando todos os REQ-IDs pertencem à capability da onda ou quando não há spec-hub para validar."""
    hub_dir = build_bug001_hub(tmp_path)
    healthy_change = ChangeProposal(
        change_id="BUG-001",
        change_type="bug",
        status="APPROVED",
        primary_capability="spec-lifecycle",
        execution_waves=[
            ExecutionWave(
                wave=1,
                capability="spec-lifecycle",
                repo="org/demo-spoke",
                requirements=["REQ-LC-01"],
                depends_on=[],
                status="PENDING",
            )
        ],
    )

    healthy_lock = generate_spec_lockfile(
        healthy_change, healthy_change.execution_waves[0], "sha-abc"
    )
    healthy = enrich_spec_lockfile(healthy_lock, spec_hub_dir=hub_dir)
    assert healthy["orphan_reqs"] == []
    assert healthy["sha256"] == compute_lockfile_sha256(healthy)

    hubless = enrich_spec_lockfile(healthy_lock)
    assert hubless["orphan_reqs"] == []
    assert hubless["sha256"] == compute_lockfile_sha256(hubless)


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_approve_change_proposal_fails_fast_on_orphan_requirements(
    tmp_path: Path,
) -> None:
    """Business Rule: o Gate 2 deve recusar Change Proposal cuja onda carrega REQ-ID órfão (inexistente ou de outra capability), preservando o status DRAFT e sem emitir lockfile."""
    hub_dir = build_bug001_hub(tmp_path)
    build_spoke(tmp_path)
    unknown_req_path = build_change_with_two_waves(
        hub_dir, ["REQ-LC-01", "REQ-BL-018"], change_id="BUG-001"
    )
    foreign_req_path = build_change_with_two_waves(
        hub_dir, ["REQ-LC-01", "REQ-BL-01"], change_id="BUG-002"
    )
    lock_dir = tmp_path / "demo-spoke" / ".harness" / LOCK_DIR_NAME

    with pytest.raises(ValueError) as unknown_exc:
        approve_change_proposal(
            change_path=unknown_req_path,
            spec_hub_dir=hub_dir,
            workspace_root=tmp_path,
            spec_hub_sha="sha-gate2",
        )
    unknown_message = str(unknown_exc.value)
    assert "REQ-BL-018" in unknown_message
    assert "órfã" in unknown_message or "orphan" in unknown_message

    with pytest.raises(ValueError) as foreign_exc:
        approve_change_proposal(
            change_path=foreign_req_path,
            spec_hub_dir=hub_dir,
            workspace_root=tmp_path,
            spec_hub_sha="sha-gate2",
        )
    assert "REQ-BL-01" in str(foreign_exc.value)

    assert load_change_proposal(unknown_req_path).status == "DRAFT"
    assert load_change_proposal(foreign_req_path).status == "DRAFT"
    assert list_lockfiles(lock_dir) == []


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_finish_change_wave_refreshes_lockfile_wave_state_to_frozen(
    tmp_path: Path,
) -> None:
    """Business Rule: ao congelar a onda (`WAVE_MERGED` → `FROZEN`) o lockfile daquela onda no spoke deve refletir `wave_status=FROZEN` com `sha256` recalculado."""
    hub_dir = build_bug001_hub(tmp_path)
    build_spoke(tmp_path)
    change_path = build_change_with_two_waves(hub_dir, ["REQ-LC-01"])
    approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_sha="sha-gate2",
    )
    lock_path = tmp_path / "demo-spoke" / ".harness" / LOCK_DIR_NAME / "bug-001-w1.json"
    before = json.loads(lock_path.read_text(encoding="utf-8"))
    assert before["wave_status"] == "PENDING"

    outcome = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=1,
        workspace_root=tmp_path,
    )

    assert outcome["wave_status"] == "FROZEN"
    assert outcome["consolidated"] is False
    after = json.loads(lock_path.read_text(encoding="utf-8"))
    assert after["wave_status"] == "FROZEN"
    assert after["sha256"] == compute_lockfile_sha256(after)
    assert after["sha256"] != before["sha256"]


@pytest.mark.spec("REQ-LC-02")
@pytest.mark.bug("BUG-001")
def test_second_wave_emission_preserves_frozen_first_wave_lockfile(
    tmp_path: Path,
) -> None:
    """Business Rule: emitir o lockfile da onda 2 não pode sobrescrever o lockfile já congelado da onda 1, e o espelho `.harness/spec-lock.json` deve apontar para a onda mais recente."""
    hub_dir = build_bug001_hub(tmp_path)
    build_spoke(tmp_path)
    change_path = build_change_with_two_waves(hub_dir, ["REQ-LC-01"])
    approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_sha="sha-gate2",
    )
    finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=1,
        workspace_root=tmp_path,
    )

    runner = PydanticCoderRunner(
        role_executor=RecordingRoleExecutor(),
        include_test_engineer=False,
        enforce_fail_first=False,
    )
    resumed = continue_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        enforce_fail_first=False,
        runner=runner,
    )
    assert resumed["wave"] == 2
    assert resumed["blocked"] is False

    lock_dir = tmp_path / "demo-spoke" / ".harness" / LOCK_DIR_NAME
    assert list_lockfiles(lock_dir) == ["bug-001-w1.json", "bug-001-w2.json"]

    frozen = json.loads((lock_dir / "bug-001-w1.json").read_text(encoding="utf-8"))
    second = json.loads((lock_dir / "bug-001-w2.json").read_text(encoding="utf-8"))
    assert frozen["wave"] == 1
    assert frozen["wave_status"] == "FROZEN"
    assert second["wave"] == 2
    assert second["wave_status"] == "PENDING"
    assert second["sha256"] == compute_lockfile_sha256(second)

    mirror = tmp_path / "demo-spoke" / ".harness" / "spec-lock.json"
    assert json.loads(mirror.read_text(encoding="utf-8"))["wave"] == 2


@pytest.mark.spec("REQ-BL-018")
@pytest.mark.bug("BUG-001")
def test_gate_2_lockfile_emission_preserves_deterministic_pre_commit_gate(
    tmp_path: Path,
) -> None:
    """Business Rule: o gate determinístico de pre-commit provisionado por `harness init` em todo spoke (lint, complexidade em ratchet e fronteiras arquiteturais, fail-closed) deve permanecer instalado e executável após a emissão do lockfile da onda no Gate 2, que precisa gravar o artefato read-only em `.harness/spec-locks/<change-id>-w<N>.json` com `wave_status` e `sha256` coerente."""
    hub_dir = build_bug001_hub(tmp_path)
    spoke_dir = provision_deterministic_gate_spoke(tmp_path)
    change_path = build_change_with_two_waves(hub_dir, ["REQ-LC-01"])

    result = approve_change_proposal(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        workspace_root=tmp_path,
        spec_hub_sha="sha-gate2",
    )

    hook_path = spoke_dir / ".harness" / "hooks" / "pre-commit"
    assert hook_path.is_file()
    assert hook_path.stat().st_mode & 0o111
    hook_source = hook_path.read_text(encoding="utf-8")
    assert "set -eo pipefail" in hook_source
    for gate_command in GATE_HOOK_COMMANDS:
        assert gate_command in hook_source
    boundary_contract = (
        spoke_dir / ".harness" / "sensors" / "rules" / "importlinter.ini"
    )
    assert boundary_contract.is_file()

    lock_path = spoke_dir / ".harness" / LOCK_DIR_NAME / "bug-001-w1.json"
    assert lock_path.is_file()
    payload = json.loads(lock_path.read_text(encoding="utf-8"))
    assert payload["read_only"] is True
    assert payload["wave_status"] == "PENDING"
    assert payload["sha256"] == compute_lockfile_sha256(payload)
    written_names = [Path(item).name.lower() for item in result["lockfiles_written"]]
    assert "bug-001-w1.json" in written_names
