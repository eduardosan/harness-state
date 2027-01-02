"""Classificação Tipo A/B de bugs contra Living Capabilities e criação de propostas BUG-XXX."""

import re
from pathlib import Path

from harness_state.bug_parser import BugPlan
from harness_state.capabilities import (
    load_all_capability_nodes,
    load_manifest,
    strip_wikilink,
)
from harness_state.models import BugClassification, CapabilityNode, ExecutionWave
from harness_state.spec.lifecycle import (
    create_change_proposal,
    extract_yaml_frontmatter,
    load_change_proposal,
    render_markdown_with_frontmatter,
    resolve_spec_file_path,
)

__all__ = [
    "REQ_ID_PATTERN",
    "SPEC_GAP_KEYWORDS",
    "build_spoke_execution_wave",
    "check_spec_gate_approval",
    "classify_bug_against_capability",
    "create_bug_proposal",
    "extract_explicit_req_ids",
    "find_active_bug_proposal",
    "find_capabilities_for_spoke",
    "indicates_spec_gap",
    "plan_unified_bug_proposal",
    "resolve_manifest_repo_slug",
    "score_capability_for_bug",
]


REQ_ID_PATTERN = re.compile(r"\bREQ-[A-Z0-9]+-[A-Z0-9]+\b")

SPEC_GAP_KEYWORDS = (
    "spec gap",
    "lacuna",
    "contrato",
    "contract change",
    "novo requisito",
    "assinatura",
    "breaking",
    "não especificado",
    "nao especificado",
    "type_b",
)

def score_capability_for_bug(cap: CapabilityNode, combined_lower: str) -> int:
    """Pontua aderência de uma capability ao sintoma/stack trace de um bug."""
    score = 0
    if cap.capability_id.lower() in combined_lower:
        score += 2
    for owner in cap.code_owners:
        norm_path = owner.path.replace("\\", "/").lstrip("./").lower()
        if norm_path and norm_path in combined_lower:
            score += 5
        for symbol in owner.symbols:
            if symbol and symbol.lower() in combined_lower:
                score += 4
    for contract in cap.contracts:
        symbol_tail = contract.symbol.split("::")[-1].lower()
        if symbol_tail and symbol_tail in combined_lower:
            score += 3
    return score

def extract_explicit_req_ids(text: str) -> list[str]:
    """Extrai identificadores `REQ-*-*` mencionados explicitamente no texto."""
    return list(dict.fromkeys(REQ_ID_PATTERN.findall(text.upper())))

def indicates_spec_gap(text_lower: str) -> bool:
    """Identifica sinais textuais de lacuna de especificação ou mudança contratual."""
    return any(keyword in text_lower for keyword in SPEC_GAP_KEYWORDS)

def classify_bug_against_capability(
    symptom: str,
    stack_or_log: str,
    capabilities: list[CapabilityNode],
) -> tuple[str, list[str], BugClassification]:
    """Classifica um defeito contra as Living Capabilities e `REQ-IDs` vigentes.

    Args:
        symptom: Descrição do sintoma relatado.
        stack_or_log: Stack trace, caminho de arquivo ou trecho de log.
        capabilities: Lista de `CapabilityNode` carregadas do spec-hub.

    Returns:
        Tupla `(primary_capability, req_ids, BugClassification)`.
    """
    combined = f"{symptom}\n{stack_or_log}"
    combined_lower = combined.lower()
    explicit_reqs = extract_explicit_req_ids(combined)

    best_cap: CapabilityNode | None = None
    best_score = 0
    for cap in capabilities:
        cap_score = score_capability_for_bug(cap, combined_lower)
        if cap_score > best_score:
            best_score = cap_score
            best_cap = cap

    if best_cap is None:
        return "", explicit_reqs, BugClassification.TYPE_B_SPEC_GAP

    merged_reqs = list(
        dict.fromkeys(
            [
                *[strip_wikilink(req) for req in best_cap.requirements if req.strip()],
                *explicit_reqs,
            ]
        )
    )
    if not merged_reqs or indicates_spec_gap(combined_lower):
        return best_cap.capability_id, merged_reqs, BugClassification.TYPE_B_SPEC_GAP

    return best_cap.capability_id, merged_reqs, BugClassification.TYPE_A_VIOLATION

def create_bug_proposal(
    title: str,
    primary_capability: str,
    classification: BugClassification,
    spec_hub_dir: Path,
    req_ids: list[str] | None = None,
    symptom: str = "",
    execution_waves: list[ExecutionWave] | None = None,
) -> Path:
    """Cria um Change Proposal unificado de defeito em `changes/active/BUG-XXX-*.md`.

    Args:
        title: Título curto do defeito.
        primary_capability: Capability principal impactada.
        classification: `TYPE_A_VIOLATION` ou `TYPE_B_SPEC_GAP`.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        req_ids: Requisitos afetados pela regressão ou lacuna.
        symptom: Descrição do sintoma.
        execution_waves: Ondas compostas explícitas (ou auto-calculadas se None).

    Returns:
        Path do arquivo `BUG-XXX-*.md` criado.
    """
    is_type_b = classification == BugClassification.TYPE_B_SPEC_GAP
    delta_action = "MODIFY_REQ" if is_type_b else "ADD_REGRESSION_SCENARIO"
    bug_path = create_change_proposal(
        title=title,
        primary_capability=primary_capability,
        spec_hub_dir=spec_hub_dir,
        change_type="bug",
        execution_waves=execution_waves,
        intent=symptom or title,
        delta_action=delta_action,
        target_req_ids=req_ids or [],
    )
    frontmatter, body = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    frontmatter["bug_classification"] = classification.value
    frontmatter["gate2_required"] = is_type_b
    frontmatter["status"] = "DRAFT" if is_type_b else "IN_PROGRESS"
    bug_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body),
        encoding="utf-8",
    )
    return bug_path

def check_spec_gate_approval(
    spec_target: str,
    workspace_root: Path = Path("."),
) -> tuple[bool, str, Path | None]:
    """Verifica se a especificação vinculada ao defeito foi aprovada no Gate 2.

    Args:
        spec_target: Identificador da spec (ex: SPEC-012) ou caminho do arquivo.
        workspace_root: Raiz do repositório para resolução de caminhos.

    Returns:
        Tupla contendo `(is_approved, status_string, resolved_path)`.
    """

    spec_file = resolve_spec_file_path(
        spec_target=spec_target,
        workspace_root=workspace_root,
    )
    if not spec_file or not spec_file.is_file():
        return False, "NOT_FOUND", None

    content = spec_file.read_text(encoding="utf-8")
    meta, _ = extract_yaml_frontmatter(content)
    raw_status = meta.get("status")
    if not raw_status:
        match = re.search(r"status:\s*([A-Za-z_-]+)", content, re.IGNORECASE)
        raw_status = match.group(1).upper() if match else "UNKNOWN"
    else:
        raw_status = str(raw_status).upper()

    is_approved = raw_status in ("APPROVED", "MERGED", "IMPLEMENTED")
    return is_approved, raw_status, spec_file

def find_active_bug_proposal(
    spec_hub_dir: Path,
    bug_or_issue_ref: str,
) -> Path | None:
    """Localiza `changes/active/BUG-*.md` por `change_id`, nome ou `issue_ref`.

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        bug_or_issue_ref: ID do bug (ex.: `BUG-012`), número da issue (ex.: `42`) ou stem.

    Returns:
        `Path` do arquivo encontrado em `changes/active/` ou `None`.
    """
    active_dir = spec_hub_dir / "changes" / "active"
    if not active_dir.is_dir():
        return None
    normalized = bug_or_issue_ref.strip().lstrip("#").lower()
    if not normalized:
        return None

    for candidate in sorted(active_dir.glob("BUG-*.md")):
        if candidate.stem.lower() == normalized or candidate.name.lower() == normalized:
            return candidate
        frontmatter, _ = extract_yaml_frontmatter(candidate.read_text(encoding="utf-8"))
        change_id = str(frontmatter.get("change_id") or "").strip().lower()
        if change_id == normalized:
            return candidate
        issue_ref = str(frontmatter.get("issue_ref") or "").strip().lower()
        if issue_ref and (
            issue_ref == normalized
            or issue_ref == f"#{normalized}"
            or issue_ref.endswith(f"#{normalized}")
        ):
            return candidate
    return None

def resolve_manifest_repo_slug(spec_hub_dir: Path, spoke: str) -> str:
    """Resolve o slug canônico (`owner/repo` ou `name`) de um spoke via `manifest.yaml`.

    Args:
        spec_hub_dir: Diretório raiz do spec-hub.
        spoke: Nome curto ou slug `owner/repo` do spoke informado.

    Returns:
        Identificador canônico encontrado no manifesto ou `spoke.strip()`.
    """
    cleaned = spoke.strip()
    if not cleaned:
        return ""
    manifest_path = spec_hub_dir / "manifest.yaml"
    if not manifest_path.is_file():
        return cleaned
    manifest = load_manifest(manifest_path)
    target_lower = cleaned.lower()
    target_short = target_lower.split("/")[-1]
    for repo in manifest.repositories:
        repo_name = repo.name.strip()
        repo_slug = repo.repo.strip()
        slug_short = repo_slug.split("/")[-1].lower() if repo_slug else ""
        candidates = {
            item
            for item in (repo_name.lower(), repo_slug.lower(), slug_short)
            if item
        }
        if target_lower in candidates or (target_short and target_short in candidates):
            return repo_slug or repo_name
    return cleaned


def find_capabilities_for_spoke(
    capabilities: list[CapabilityNode],
    spoke: str,
    repo_slug: str,
) -> list[CapabilityNode]:
    """Filtra capabilities que possuem `code_owners` pertencentes ao spoke informado.

    Args:
        capabilities: Todas as capabilities carregadas do spec-hub.
        spoke: Nome curto ou slug do spoke.
        repo_slug: Slug canônico resolvido no manifesto.

    Returns:
        Lista de `CapabilityNode` donas de ao menos um arquivo no spoke.
    """
    targets = {
        value.strip().lower()
        for value in (
            spoke,
            repo_slug,
            spoke.split("/")[-1],
            repo_slug.split("/")[-1],
        )
        if value.strip()
    }
    matched: list[CapabilityNode] = []
    for cap in capabilities:
        owner_names = {
            name
            for owner in cap.code_owners
            for name in (
                owner.repo.strip().lower(),
                owner.repo.strip().split("/")[-1].lower(),
            )
            if name
        }
        if owner_names & targets:
            matched.append(cap)
    return matched


def build_spoke_execution_wave(
    capability_id: str,
    repo_slug: str,
    req_ids: list[str],
) -> ExecutionWave:
    """Constrói uma onda única fixada explicitamente no repositório do spoke."""
    return ExecutionWave(
        wave=1,
        capability=capability_id,
        repo=repo_slug,
        requirements=list(req_ids),
        depends_on=[],
        release_gate=False,
        required_release=None,
        status="PENDING",
    )


def resolve_bug_target_for_spoke(
    symptom: str,
    stack_or_log: str,
    spoke: str,
    spec_hub_dir: Path,
    capabilities: list[CapabilityNode],
) -> tuple[str, list[str], BugClassification, list[ExecutionWave]]:
    """Resolve capability, REQs, classificação e onda fixa quando `--spoke` é informado."""
    repo_slug = resolve_manifest_repo_slug(spec_hub_dir, spoke)
    explicit_reqs = extract_explicit_req_ids(f"{symptom}\n{stack_or_log}")
    spoke_caps = find_capabilities_for_spoke(capabilities, spoke, repo_slug)
    if not spoke_caps:
        return (
            "unassigned",
            explicit_reqs,
            BugClassification.TYPE_B_SPEC_GAP,
            [build_spoke_execution_wave("unassigned", repo_slug, explicit_reqs)],
        )
    primary_cap, req_ids, classification = classify_bug_against_capability(
        symptom=symptom,
        stack_or_log=stack_or_log,
        capabilities=spoke_caps,
    )
    if not primary_cap:
        primary_cap = min(spoke_caps, key=lambda item: item.capability_id).capability_id
        req_ids = explicit_reqs
        classification = BugClassification.TYPE_B_SPEC_GAP
    return (
        primary_cap,
        req_ids,
        classification,
        [build_spoke_execution_wave(primary_cap, repo_slug, req_ids)],
    )


def plan_unified_bug_proposal(
    plan: BugPlan,
    spec_hub_dir: Path,
    stack_or_log: str = "",
    *,
    auto_approve: bool = False,
) -> tuple[Path, BugClassification, list[str]]:
    """Classifica um `BugPlan` e gera `changes/active/BUG-XXX-*.md` unificado.

    Atualiza `plan.affected_capability` (quando vazio) e `plan.linked_spec` com
    o `change_id` gerado no `spec-hub`.

    Args:
        plan: Instância do `BugPlan` elicitado no Gate 0.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        stack_or_log: Evidência curada de log/stack trace para roteamento por `code_owners`.
        auto_approve: Quando True, grava `TYPE_A_VIOLATION` / `IN_PROGRESS`
            (`gate2_required: false`) preservando o bloqueio anti-drift.

    Returns:
        Tupla `(bug_path, classification, req_ids)`.
    """
    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    symptom = " ".join(
        part
        for part in (plan.title, plan.summary, plan.observed_behavior, plan.intake_prompt)
        if part
    )
    execution_waves: list[ExecutionWave] | None = None
    spoke = plan.affected_spoke.strip()
    if spoke:
        primary_cap, req_ids, classification, execution_waves = (
            resolve_bug_target_for_spoke(
                symptom=symptom,
                stack_or_log=stack_or_log,
                spoke=spoke,
                spec_hub_dir=spec_hub_dir,
                capabilities=capabilities,
            )
        )
    else:
        primary_cap, req_ids, classification = classify_bug_against_capability(
            symptom=symptom,
            stack_or_log=stack_or_log,
            capabilities=capabilities,
        )
    if auto_approve:
        # Business Rule: pré-aprovação humana na origem (ex.: card Dependabot no Slack)
        # evita bloqueio espúrio de Gate 2 mantendo checagem anti-drift Tipo A.
        classification = BugClassification.TYPE_A_VIOLATION
    resolved_cap = (
        plan.affected_capability.strip()
        or primary_cap
        or (capabilities[0].capability_id if capabilities else "unassigned")
    )
    if execution_waves and resolved_cap != execution_waves[0].capability:
        execution_waves = [
            build_spoke_execution_wave(resolved_cap, execution_waves[0].repo, req_ids)
        ]
    bug_path = create_bug_proposal(
        title=plan.title or "Bugfix SDD",
        primary_capability=resolved_cap,
        classification=classification,
        spec_hub_dir=spec_hub_dir,
        req_ids=req_ids,
        symptom=plan.observed_behavior or plan.summary or plan.title,
        execution_waves=execution_waves,
    )
    proposal = load_change_proposal(bug_path)
    if not plan.affected_capability.strip():
        plan.affected_capability = resolved_cap
    plan.linked_spec = proposal.change_id
    return bug_path, classification, req_ids
