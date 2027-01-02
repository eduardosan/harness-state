"""Fachada pública do ciclo de vida SDD, contratos de mudança e consolidação de specs."""

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_state.capabilities import (
    build_catalog,
    generate_obsidian_base,
    load_all_capability_nodes,
    load_all_requirements,
    strip_wikilink,
)
from harness_state.models import AffectedCapability, ChangeProposal, ExecutionWave
from harness_state.spec.authoring import (
    SPEC_ID_REGEX,
    UBIQUITOUS_TERM_PATTERN,
    SpecRefineOutcome,
    approve_spec,
    build_spec_refine_prompt,
    create_spec_draft,
    ensure_spec_has_prompts,
    extract_ubiquitous_terms_from_markdown,
    find_capability_file,
    get_default_template_path,
    get_frozen_and_pending_tasks,
    get_next_spec_id,
    merge_refined_spec,
    resolve_or_create_capability,
    resolve_spec_file_path,
    resolve_specs_directory,
    sync_capability_map_for_spec,
    update_capability_specs,
    update_capability_terms,
    validate_spec_feasibility,
)
from harness_state.spec.consolidation import (
    AST_AMENDMENT_BLOCK_RE,
    apply_ast_amendments_to_capability,
    apply_consolidation_to_affected_capabilities,
    extract_ast_amendments_from_markdown,
    group_ast_amendments_by_capability,
    materialize_added_requirement_file,
    replace_moved_capability_contract,
    update_capability_file_on_consolidation,
    update_requirement_contracts_for_moved_symbols,
    update_requirement_file_on_consolidation,
    upsert_capability_code_owner,
    upsert_capability_contract,
)
from harness_state.spec.prompt_discovery import (
    discover_prompts_for_single_repo,
    discover_target_repo_prompts,
    enrich_declared_prompts,
    find_matching_suffix_prompt,
    find_relative_prompt_file,
    locate_repo_dir,
    match_canonical_prompt,
    match_repo_prompt_file,
    resolve_canonical_prompt_for_item,
    should_discover_repo_prompts,
)
from harness_state.spec.proposals import (
    BUG_ID_REGEX,
    CHANGE_ID_REGEX,
    COMPLETED_WAVE_STATES,
    auto_compute_change_waves,
    build_change_frontmatter,
    collect_upstream_contracts_sha,
    compute_lockfile_sha256,
    extract_yaml_frontmatter,
    get_next_change_id,
    load_change_proposal,
    normalize_proposal_prompt_names,
    parse_affected_capabilities,
    parse_execution_waves,
    parse_optional_enum_field,
    render_markdown_with_frontmatter,
    slugify,
    write_spec_lockfile,
)

__all__ = [
    "AST_AMENDMENT_BLOCK_RE",
    "BUG_ID_REGEX",
    "CHANGE_ID_REGEX",
    "COMPLETED_WAVE_STATES",
    "LOCKFILES_DIR_NAME",
    "SPEC_ID_REGEX",
    "UBIQUITOUS_TERM_PATTERN",
    "SpecRefineOutcome",
    "WaveCompletionOutcome",
    "apply_ast_amendments_to_capability",
    "apply_consolidation_to_affected_capabilities",
    "approve_spec",
    "auto_compute_change_waves",
    "build_change_frontmatter",
    "build_requirement_owners",
    "build_spec_refine_prompt",
    "collect_orphan_requirements",
    "collect_unsatisfied_wave_dependencies",
    "collect_upstream_contracts_sha",
    "compute_lockfile_sha256",
    "consolidate_change_proposal",
    "create_change_proposal",
    "create_spec_draft",
    "discover_prompts_for_single_repo",
    "discover_target_repo_prompts",
    "enrich_declared_prompts",
    "enrich_spec_lockfile",
    "ensure_spec_has_prompts",
    "extract_ast_amendments_from_markdown",
    "extract_ubiquitous_terms_from_markdown",
    "extract_yaml_frontmatter",
    "find_capability_file",
    "find_matching_suffix_prompt",
    "find_orphan_requirements",
    "find_relative_prompt_file",
    "find_unsatisfied_wave_dependencies",
    "generate_spec_lockfile",
    "get_default_template_path",
    "get_frozen_and_pending_tasks",
    "get_next_change_id",
    "get_next_spec_id",
    "group_ast_amendments_by_capability",
    "load_change_proposal",
    "load_mirror_lockfile",
    "locate_repo_dir",
    "match_canonical_prompt",
    "match_repo_prompt_file",
    "materialize_added_requirement_file",
    "merge_refined_spec",
    "mirror_targets_wave",
    "normalize_proposal_prompt_names",
    "parse_affected_capabilities",
    "parse_execution_waves",
    "parse_optional_enum_field",
    "record_wave_completion",
    "refresh_wave_lockfile_for_sibling_spoke",
    "refresh_wave_lockfile_status",
    "refresh_wave_lockfiles_for_status",
    "render_markdown_with_frontmatter",
    "replace_moved_capability_contract",
    "resolve_canonical_prompt_for_item",
    "resolve_or_create_capability",
    "resolve_spec_file_path",
    "resolve_specs_directory",
    "should_discover_repo_prompts",
    "should_write_spec_lock_mirror",
    "slugify",
    "sync_capability_map_for_spec",
    "unblock_ready_waves",
    "update_capability_file_on_consolidation",
    "update_capability_specs",
    "update_capability_terms",
    "update_requirement_contracts_for_moved_symbols",
    "update_requirement_file_on_consolidation",
    "upsert_capability_code_owner",
    "upsert_capability_contract",
    "validate_spec_feasibility",
    "wave_lockfile_path",
    "write_spec_lockfile",
    "write_wave_spec_lockfile",
]

LOCKFILES_DIR_NAME = "spec-locks"


@dataclass(slots=True)
class WaveCompletionOutcome:
    """Resultado da conclusão de uma onda dentro de um Change Proposal."""

    change_id: str
    wave: int
    wave_status: str
    lifecycle_event: str
    is_final_wave: bool
    consolidated: bool
    should_close_origin_issue: bool
    unblocked_waves: list[int] = field(default_factory=list)
    updated_paths: list[Path] = field(default_factory=list)


def wave_lockfile_path(spoke_dir: Path, change_id: str, wave: int) -> Path:
    """Resolve o caminho autoritativo do lockfile de uma onda no spoke.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        change_id: Identificador do Change Proposal (ex.: `BUG-001`).
        wave: Número da onda.

    Returns:
        Caminho `.harness/spec-locks/<change-id>-w<N>.json`.
    """
    file_name = f"{change_id.strip().lower()}-w{wave}.json"
    return spoke_dir / ".harness" / LOCKFILES_DIR_NAME / file_name


def load_mirror_lockfile(spoke_dir: Path) -> dict[str, Any] | None:
    """Lê o espelho `.harness/spec-lock.json` do spoke quando legível.

    Args:
        spoke_dir: Raiz local do repositório spoke.

    Returns:
        Payload dicionário do espelho ou None quando ausente, ilegível ou com
        formato inesperado.
    """
    mirror_path = spoke_dir / ".harness" / "spec-lock.json"
    if not mirror_path.is_file():
        return None
    try:
        payload = json.loads(mirror_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def should_write_spec_lock_mirror(spoke_dir: Path, payload: dict[str, Any]) -> bool:
    """Indica se o espelho pode ser gravado sem regredir a última onda emitida.

    A reemissão do lockfile de uma onda anterior (redespacho) grava apenas o
    arquivo autoritativo daquela onda; o espelho read-only continua apontando
    para a onda mais recente emitida no Gate 2.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        payload: Lockfile da onda que será emitido.

    Returns:
        True quando o espelho está ausente/ilegível, pertence a outro Change
        Proposal ou aponta para uma onda igual ou anterior; False quando já
        aponta para uma onda posterior do mesmo Change Proposal.
    """
    mirror = load_mirror_lockfile(spoke_dir)
    if mirror is None:
        return True
    if str(mirror.get("change_id") or "") != str(payload.get("change_id") or ""):
        return True
    return int(mirror.get("wave") or 0) <= int(payload.get("wave") or 0)


def write_wave_spec_lockfile(spoke_dir: Path, lockfile_data: dict[str, Any]) -> Path:
    """Persiste o lockfile da onda em `.harness/spec-locks/` e atualiza o espelho.

    O arquivo por onda (<change-id>-w<N>.json) é a fonte autoritativa e nunca
    sobrescreve ondas anteriores; `.harness/spec-lock.json` permanece como espelho
    read-only da última onda emitida (compatibilidade retroativa) e não regride
    quando uma onda anterior é reemitida.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        lockfile_data: Payload enriquecido contendo `change_id` e `wave`.

    Returns:
        Caminho do lockfile por onda gravado.
    """
    wave_path = wave_lockfile_path(
        spoke_dir=spoke_dir,
        change_id=str(lockfile_data.get("change_id") or "change"),
        wave=int(lockfile_data.get("wave") or 0),
    )
    written = write_spec_lockfile(spoke_dir, lockfile_data, target_path=wave_path)
    if should_write_spec_lock_mirror(spoke_dir, lockfile_data):
        write_spec_lockfile(spoke_dir, lockfile_data)
    return written


def mirror_targets_wave(spoke_dir: Path, payload: dict[str, Any]) -> bool:
    """Indica se o espelho `.harness/spec-lock.json` aponta para a onda do payload.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        payload: Lockfile da onda recém-atualizada.

    Returns:
        True quando o espelho está ausente/ilegível ou representa a mesma onda
        (`change_id` e `wave`), evitando regredir o espelho ao congelar ondas antigas.
    """
    mirror = load_mirror_lockfile(spoke_dir)
    if mirror is None:
        return True
    same_change = str(mirror.get("change_id") or "") == str(
        payload.get("change_id") or ""
    )
    same_wave = int(mirror.get("wave") or 0) == int(payload.get("wave") or 0)
    return same_change and same_wave


def refresh_wave_lockfile_status(
    spoke_dir: Path,
    change_id: str,
    wave: int,
    wave_status: str,
) -> Path | None:
    """Revalida `wave_status` e `sha256` do lockfile de uma onda já emitida.

    O espelho `.harness/spec-lock.json` só é atualizado quando já aponta para a
    mesma onda, preservando-o apontando para a última onda emitida.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        change_id: Identificador do Change Proposal.
        wave: Número da onda congelada.
        wave_status: Novo estado da onda (ex.: `FROZEN`).

    Returns:
        Caminho do lockfile atualizado ou None quando o lockfile ainda não existe.
    """
    wave_path = wave_lockfile_path(spoke_dir, change_id, wave)
    if not wave_path.is_file():
        return None
    payload = json.loads(wave_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return None
    payload["wave_status"] = wave_status
    payload["sha256"] = compute_lockfile_sha256(payload)
    write_spec_lockfile(spoke_dir, payload, target_path=wave_path)
    if mirror_targets_wave(spoke_dir, payload):
        write_spec_lockfile(spoke_dir, payload)
    return wave_path


def refresh_wave_lockfiles_for_status(
    spoke_dir: Path,
    change_id: str,
    waves: list[int],
    wave_status: str,
) -> list[Path]:
    """Revalida `wave_status` e `sha256` dos lockfiles de múltiplas ondas emitidas.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        change_id: Identificador do Change Proposal.
        waves: Números das ondas congeladas.
        wave_status: Novo estado aplicado (ex.: `FROZEN`).

    Returns:
        Lista de lockfiles atualizados que já existiam no spoke.
    """
    updated: list[Path] = []
    for wave in waves:
        lock_path = refresh_wave_lockfile_status(
            spoke_dir, change_id, wave, wave_status
        )
        if lock_path is not None:
            updated.append(lock_path)
    return updated


def refresh_wave_lockfile_for_sibling_spoke(
    spec_hub_dir: Path,
    change_id: str,
    wave: int,
    repo: str,
    wave_status: str,
) -> Path | None:
    """Revalida o lockfile da onda no spoke irmão do spec-hub, quando existir.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub` (irmão dos spokes no workspace).
        change_id: Identificador do Change Proposal.
        wave: Número da onda congelada.
        repo: Slug `owner/repo` do spoke que executou a onda.
        wave_status: Novo estado aplicado à onda.

    Returns:
        Caminho do lockfile atualizado ou None quando o spoke/lockfile não existe.
    """
    repo_name = str(repo).split("/")[-1].strip()
    if not repo_name:
        return None
    spoke_dir = spec_hub_dir.parent / repo_name
    if not spoke_dir.is_dir():
        return None
    return refresh_wave_lockfile_status(spoke_dir, change_id, wave, wave_status)


def build_requirement_owners(spec_hub_dir: Path) -> dict[str, str]:
    """Mapeia cada REQ-ID declarado no spec-hub para a capability proprietária.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Dicionário `REQ-ID -> capability_id`; vazio quando o hub não declara requisitos.
    """
    owners: dict[str, str] = {}
    for cap, _ in load_all_capability_nodes(spec_hub_dir):
        for req_id in cap.requirements:
            owners[strip_wikilink(req_id)] = cap.capability_id
    for req, _ in load_all_requirements(spec_hub_dir):
        if req.req_id:
            owners.setdefault(req.req_id, strip_wikilink(req.capability))
    return owners


def find_orphan_requirements(
    requirements: list[str],
    capability: str,
    owners: dict[str, str],
) -> list[str]:
    """Identifica REQ-IDs órfãos frente ao catálogo de requisitos do spec-hub.

    Um REQ-ID é órfão quando não existe no catálogo (`owners`) ou quando pertence
    a outra capability que não a dona da onda avaliada. Quando o spec-hub não
    declara catálogo algum, a validação é ignorada para preservar hubs legados.

    Args:
        requirements: REQ-IDs declarados pela onda.
        capability: Capability dona da onda.
        owners: Mapa `REQ-ID -> capability_id` extraído do spec-hub.

    Returns:
        Lista de REQ-IDs órfãos na ordem original, sem duplicatas.
    """
    if not owners:
        return []
    clean_cap = strip_wikilink(capability)
    orphans: list[str] = []
    for raw_req in requirements:
        req_id = strip_wikilink(str(raw_req))
        if not req_id or req_id in orphans:
            continue
        if owners.get(req_id) != clean_cap:
            orphans.append(req_id)
    return orphans


def collect_orphan_requirements(
    waves: list[ExecutionWave],
    spec_hub_dir: Path,
) -> dict[str, list[int]]:
    """Agrupa os REQ-IDs órfãos das ondas não concluídas por REQ-ID.

    Args:
        waves: Ondas do Change Proposal.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Mapa `REQ-ID -> ondas que o declaram`; vazio quando todas as ondas estão sadias.
    """
    owners = build_requirement_owners(spec_hub_dir)
    orphans: dict[str, list[int]] = {}
    for wave in waves:
        if wave.status.upper() in COMPLETED_WAVE_STATES:
            continue
        detected = find_orphan_requirements(
            wave.requirements, wave.capability, owners
        )
        for req_id in detected:
            orphans.setdefault(req_id, []).append(wave.wave)
    return orphans


def create_change_proposal(
    title: str,
    primary_capability: str,
    spec_hub_dir: Path,
    change_type: str = "feature",
    affected_capabilities: list[AffectedCapability] | None = None,
    execution_waves: list[ExecutionWave] | None = None,
    intent: str = "",
    delta_action: str = "ADD_REQ",
    target_req_ids: list[str] | None = None,
    change_id: str | None = None,
) -> Path:
    """Cria um novo Change Proposal em `changes/active/<CHG|BUG-ID>-<slug>.md`.

    Args:
        title: Título resumido da mudança.
        primary_capability: Capability principal afetada.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        change_type: Tipo da proposta (`feature` ou `bug`).
        affected_capabilities: Lista explícita de capabilities afetadas.
        execution_waves: Ondas pré-calculadas (ou auto-calculadas se None).
        intent: Descrição textual da intenção do operador.
        delta_action: Ação recomendada (`MODIFY_REQ` ou `ADD_REQ`).
        target_req_ids: Requisitos existentes impactados.
        change_id: Identificador explícito opcional.

    Returns:
        Path do arquivo Markdown gravado em `changes/active/`.
    """
    resolved_id = change_id or get_next_change_id(spec_hub_dir, change_type=change_type)
    clean_cap = strip_wikilink(primary_capability)
    clean_reqs = [strip_wikilink(req) for req in (target_req_ids or []) if req.strip()]
    affected = affected_capabilities or [
        AffectedCapability(
            capability=clean_cap,
            role="upstream-contract",
            requirements=clean_reqs,
        )
    ]
    waves = (
        execution_waves
        if execution_waves is not None
        else auto_compute_change_waves(affected, spec_hub_dir)
    )
    frontmatter = build_change_frontmatter(
        resolved_id, change_type, clean_cap, affected, waves
    )
    reqs_md = "\n".join(f"- [[{req}]]" for req in clean_reqs) or "- (novo requisito a definir)"
    body = (
        f"# {resolved_id}: {title}\n\n"
        f"## Intenção\n\n"
        f"{intent.strip() or title}\n\n"
        f"## Delta Proposto (`{delta_action}`)\n\n"
        f"- Capability principal: [[{clean_cap}]]\n"
        f"- Ação: `{delta_action}`\n\n"
        f"### Requisitos Impactados\n\n"
        f"{reqs_md}\n"
    )
    active_dir = spec_hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    target_path = active_dir / f"{resolved_id}-{slugify(title)}.md"
    target_path.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
    return target_path

def generate_spec_lockfile(
    change: ChangeProposal,
    wave: ExecutionWave,
    spec_hub_sha: str,
) -> dict[str, Any]:
    """Emite o conteúdo read-only do lockfile da onda para um spoke.

    Args:
        change: Change Proposal em execução.
        wave: Onda composta atribuída ao spoke.
        spec_hub_sha: Commit SHA imutável do `<project>-spec-hub`.

    Returns:
        Dicionário serializável em JSON para gravação em
        `.harness/spec-locks/<change-id>-w<N>.json` (e espelho `.harness/spec-lock.json`).
    """
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "read_only": True,
        "spec_hub_repo": "",
        "spec_hub_sha": spec_hub_sha,
        "change_id": change.change_id,
        "change_type": change.change_type,
        "primary_capability": change.primary_capability,
        "wave": wave.wave,
        "wave_status": str(wave.status or "PENDING").upper(),
        "capability": wave.capability,
        "repo": wave.repo,
        "requirements": list(wave.requirements),
        "req_ids": list(wave.requirements),
        "depends_on": list(wave.depends_on),
        "depends_on_waves": list(wave.depends_on),
        "release_gate": wave.release_gate,
        "required_release": wave.required_release,
        "required_releases": (
            [{"requirement": wave.required_release}] if wave.required_release else []
        ),
        "contracts": [],
        "upstream_contracts_sha": "",
        "affected_capabilities": [
            item.capability for item in change.affected_capabilities
        ],
    }
    payload["sha256"] = compute_lockfile_sha256(payload)
    return payload

def enrich_spec_lockfile(
    lockfile: dict[str, Any],
    spec_hub_dir: Path | None = None,
    spec_hub_repo: str = "",
) -> dict[str, Any]:
    """Enriquece o lockfile com contratos, hash upstream, `orphan_reqs` e `sha256`.

    Args:
        lockfile: Payload base produzido por `generate_spec_lockfile`.
        spec_hub_dir: Raiz do spec-hub usada para validar REQ-IDs e contratos.
        spec_hub_repo: Slug `owner/repo` do spec-hub.

    Returns:
        Payload enriquecido com `orphan_reqs` (sempre presente; vazio quando todos os
        REQ-IDs pertencem à capability da onda ou quando não há spec-hub) e `sha256`
        recalculado sobre o payload corrente.
    """
    enriched = dict(lockfile)
    if spec_hub_repo:
        enriched["spec_hub_repo"] = spec_hub_repo
    enriched["orphan_reqs"] = []

    if spec_hub_dir is not None and spec_hub_dir.is_dir():
        cap_map = {
            cap.capability_id: cap for cap, _ in load_all_capability_nodes(spec_hub_dir)
        }
        wave_cap = cap_map.get(str(enriched.get("capability", "")))
        if wave_cap is not None:
            enriched["contracts"] = [
                {"symbol": contract.symbol, "signature": contract.signature}
                for contract in wave_cap.contracts
            ]
            enriched["upstream_contracts_sha"] = collect_upstream_contracts_sha(
                wave_cap, cap_map
            )
        enriched["orphan_reqs"] = find_orphan_requirements(
            [str(item) for item in enriched.get("req_ids", [])],
            str(enriched.get("capability", "")),
            build_requirement_owners(spec_hub_dir),
        )

    enriched["sha256"] = compute_lockfile_sha256(enriched)
    return enriched

def consolidate_change_proposal(
    change_path: Path,
    spec_hub_dir: Path,
) -> list[Path]:
    """Consolida atomicamente um Change Proposal concluído em todas as capabilities afetadas.

    Requisitos adicionados (`ADD_REQ`) ainda sem arquivo próprio são materializados
    em `capabilities/<cap>/REQ-*.md` em vez de deixar wikilink órfão. Cada onda do
    Change Proposal tem o lockfile autoritativo já emitido no spoke irmão
    revalidado para `wave_status: FROZEN` (paridade com `finish_change_wave`),
    preservando o espelho `.harness/spec-lock.json` apontando para a última onda
    emitida no Gate 2.

    Args:
        change_path: Caminho do Change Proposal em `changes/active/`.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        Lista de arquivos atualizados/gerados (capabilities, requisitos, arquivo arquivado, catálogo e base).

    Raises:
        ValueError: Quando ainda existem ondas não finalizadas no Change Proposal.
    """
    proposal = load_change_proposal(change_path)
    pending_waves = [
        w.wave
        for w in proposal.execution_waves
        if w.status.upper() not in COMPLETED_WAVE_STATES
    ]
    if pending_waves:
        raise ValueError(
            f"Consolidação recusada para {proposal.change_id}: "
            f"ondas ainda pendentes {pending_waves}."
        )

    raw_text = change_path.read_text(encoding="utf-8")
    frontmatter, body = extract_yaml_frontmatter(raw_text)
    amendments_by_cap = group_ast_amendments_by_capability(body, proposal.primary_capability)
    updated_paths = apply_consolidation_to_affected_capabilities(
        proposal=proposal,
        spec_hub_dir=spec_hub_dir,
        change_stem=change_path.stem,
        amendments_by_cap=amendments_by_cap,
    )

    frontmatter["status"] = "CONSOLIDATED"
    archive_dir = spec_hub_dir / "changes" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived_path = archive_dir / change_path.name
    change_path.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")
    shutil.move(str(change_path), str(archived_path))
    updated_paths.append(archived_path)

    for wave in proposal.execution_waves:
        refresh_wave_lockfile_for_sibling_spoke(
            spec_hub_dir=spec_hub_dir,
            change_id=proposal.change_id,
            wave=wave.wave,
            repo=wave.repo,
            wave_status="FROZEN",
        )

    build_catalog(spec_hub_dir, write_file=True)
    updated_paths.append(spec_hub_dir / "catalog.yaml")
    base_path = generate_obsidian_base(spec_hub_dir)
    updated_paths.append(base_path)
    return updated_paths

def unblock_ready_waves(waves_raw: list[dict[str, Any]]) -> list[int]:
    """Transiciona ondas `BLOCKED` para `PENDING` quando todos os predecessores congelaram."""
    done_ids = {
        int(item["wave"])
        for item in waves_raw
        if str(item.get("status", "")).upper() in COMPLETED_WAVE_STATES
    }
    unblocked: list[int] = []
    for item in waves_raw:
        if str(item.get("status", "")).upper() != "BLOCKED":
            continue
        deps = [int(d) for d in item.get("depends_on", [])]
        if all(dep in done_ids for dep in deps):
            item["status"] = "PENDING"
            unblocked.append(int(item["wave"]))
    return unblocked

def find_unsatisfied_wave_dependencies(
    waves_raw: list[dict[str, Any]],
    target_wave: dict[str, Any],
) -> list[int]:
    """Lista predecessores (`depends_on`) do alvo que ainda não foram congelados.

    Args:
        waves_raw: Lista bruta de ondas do frontmatter do Change Proposal.
        target_wave: Onda avaliada para congelamento.

    Returns:
        Números das ondas predecessoras fora de `COMPLETED_WAVE_STATES`, na ordem
        declarada; lista vazia quando a ordem topológica do DAG composto está
        satisfeita.
    """
    status_by_wave = {
        int(item.get("wave", -1)): str(item.get("status", "")).upper()
        for item in waves_raw
        if isinstance(item, dict)
    }
    raw_deps = target_wave.get("depends_on") or []
    return [
        int(dep)
        for dep in raw_deps
        if status_by_wave.get(int(dep), "") not in COMPLETED_WAVE_STATES
    ]

def collect_unsatisfied_wave_dependencies(
    waves: list[ExecutionWave],
) -> dict[int, list[int]]:
    """Agrupa por onda os predecessores (`depends_on`) ainda não congelados.

    Complementa `find_unsatisfied_wave_dependencies` para as ondas já tipadas
    (`ExecutionWave`), permitindo que o despacho e o fechamento multi-onda
    recusem operações fora da ordem topológica do DAG composto.

    Args:
        waves: Ondas tipadas do Change Proposal.

    Returns:
        Mapa `onda -> predecessores pendentes`; vazio quando a ordem topológica
        do DAG composto está satisfeita em todas as ondas.
    """
    status_by_wave = {wave.wave: str(wave.status or "").upper() for wave in waves}
    pending: dict[int, list[int]] = {}
    for wave in waves:
        unsatisfied = [
            dep
            for dep in wave.depends_on
            if status_by_wave.get(dep, "") not in COMPLETED_WAVE_STATES
        ]
        if unsatisfied:
            pending[wave.wave] = unsatisfied
    return pending

def record_wave_completion(
    change_path: Path,
    wave_number: int,
    spec_hub_dir: Path,
) -> WaveCompletionOutcome:
    """Registra conclusão de uma onda (`WAVE_MERGED` → `FROZEN`) e consolida apenas na última.

    Args:
        change_path: Caminho do Change Proposal em `changes/active/`.
        wave_number: Número da onda recém-concluída e mergeada.
        spec_hub_dir: Raiz do `<project>-spec-hub`.

    Returns:
        `WaveCompletionOutcome` indicando se a onda congelou ou consolidou o Change Proposal.

    Raises:
        ValueError: Se `wave_number` não existir no Change Proposal ou se algum
            predecessor declarado em `depends_on` ainda não estiver `FROZEN`
            (ordem topológica do DAG composto).
    """
    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    waves_raw = frontmatter.get("execution_waves", [])
    if not isinstance(waves_raw, list):
        raise TypeError(
            f"execution_waves inválido em {change_path.name}: esperado lista."
        )

    target_wave = next(
        (item for item in waves_raw if isinstance(item, dict) and int(item.get("wave", -1)) == wave_number),
        None,
    )
    if target_wave is None:
        raise ValueError(f"Onda {wave_number} não encontrada em {change_path.name}.")

    pending_deps = find_unsatisfied_wave_dependencies(waves_raw, target_wave)
    if pending_deps:
        raise ValueError(
            f"Congelamento recusado para a onda {wave_number} de "
            f"{change_path.name}: predecessores {pending_deps} ainda não estão "
            "FROZEN (ordem topológica do DAG composto)."
        )

    target_wave["status"] = "FROZEN"
    unblocked = unblock_ready_waves(waves_raw)
    frontmatter["execution_waves"] = waves_raw
    change_path.write_text(render_markdown_with_frontmatter(frontmatter, body), encoding="utf-8")

    change_id = str(frontmatter.get("change_id") or change_path.stem)
    refresh_wave_lockfile_for_sibling_spoke(
        spec_hub_dir=spec_hub_dir,
        change_id=change_id,
        wave=wave_number,
        repo=str(target_wave.get("repo") or ""),
        wave_status="FROZEN",
    )
    all_done = all(
        str(item.get("status", "")).upper() in COMPLETED_WAVE_STATES
        for item in waves_raw
        if isinstance(item, dict)
    )
    if not all_done:
        return WaveCompletionOutcome(
            change_id=change_id,
            wave=wave_number,
            wave_status="FROZEN",
            lifecycle_event="WAVE_MERGED",
            is_final_wave=False,
            consolidated=False,
            should_close_origin_issue=False,
            unblocked_waves=unblocked,
            updated_paths=[change_path],
        )

    updated = consolidate_change_proposal(change_path, spec_hub_dir)
    return WaveCompletionOutcome(
        change_id=change_id,
        wave=wave_number,
        wave_status="FROZEN",
        lifecycle_event="CHANGE_CONSOLIDATED",
        is_final_wave=True,
        consolidated=True,
        should_close_origin_issue=True,
        unblocked_waves=[],
        updated_paths=updated,
    )
