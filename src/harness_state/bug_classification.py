"""Classificação Tipo A/B de bugs contra Living Capabilities e criação de propostas BUG-XXX."""

import re
from pathlib import Path

from harness_state.bug_parser import BugPlan
from harness_state.capabilities import load_all_capability_nodes, strip_wikilink
from harness_state.models import BugClassification, CapabilityNode, ExecutionWave
from harness_state.spec.lifecycle import (
    create_change_proposal,
    extract_yaml_frontmatter,
    load_change_proposal,
    render_markdown_with_frontmatter,
)

__all__ = [
    "REQ_ID_PATTERN",
    "SPEC_GAP_KEYWORDS",
    "check_spec_gate_approval",
    "classify_bug_against_capability",
    "create_bug_proposal",
    "extract_explicit_req_ids",
    "find_active_bug_proposal",
    "indicates_spec_gap",
    "plan_unified_bug_proposal",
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
    from harness_state.spec.lifecycle import (
        extract_yaml_frontmatter,
        resolve_spec_file_path,
    )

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

def plan_unified_bug_proposal(
    plan: BugPlan,
    spec_hub_dir: Path,
    stack_or_log: str = "",
) -> tuple[Path, BugClassification, list[str]]:
    """Classifica um `BugPlan` e gera `changes/active/BUG-XXX-*.md` unificado.

    Atualiza `plan.affected_capability` (quando vazio) e `plan.linked_spec` com
    o `change_id` gerado no `spec-hub`.

    Args:
        plan: Instância do `BugPlan` elicitado no Gate 0.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        stack_or_log: Evidência curada de log/stack trace para roteamento por `code_owners`.

    Returns:
        Tupla `(bug_path, classification, req_ids)`.
    """
    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    symptom = " ".join(
        part
        for part in (plan.title, plan.summary, plan.observed_behavior, plan.intake_prompt)
        if part
    )
    primary_cap, req_ids, classification = classify_bug_against_capability(
        symptom=symptom,
        stack_or_log=stack_or_log,
        capabilities=capabilities,
    )
    resolved_cap = (
        plan.affected_capability.strip()
        or primary_cap
        or (capabilities[0].capability_id if capabilities else "unassigned")
    )
    bug_path = create_bug_proposal(
        title=plan.title or "Bugfix SDD",
        primary_capability=resolved_cap,
        classification=classification,
        spec_hub_dir=spec_hub_dir,
        req_ids=req_ids,
        symptom=plan.observed_behavior or plan.summary or plan.title,
    )
    proposal = load_change_proposal(bug_path)
    if not plan.affected_capability.strip():
        plan.affected_capability = resolved_cap
    plan.linked_spec = proposal.change_id
    return bug_path, classification, req_ids
