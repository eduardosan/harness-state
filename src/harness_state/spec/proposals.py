"""Parsing, serialização, lockfile e helpers de Change Proposals (SDD)."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from harness_state.capabilities import (
    load_all_capability_nodes,
    load_manifest,
    strip_wikilink,
)
from harness_state.models import (
    AffectedCapability,
    BugClassification,
    ChangeProposal,
    EscapeStage,
    ExecutionWave,
)
from harness_state.spec.waves import calculate_composite_waves

__all__ = [
    "BUG_ID_REGEX",
    "CHANGE_ID_REGEX",
    "COMPLETED_WAVE_STATES",
    "auto_compute_change_waves",
    "build_change_frontmatter",
    "collect_upstream_contracts_sha",
    "compute_lockfile_sha256",
    "extract_yaml_frontmatter",
    "get_next_change_id",
    "load_change_proposal",
    "normalize_proposal_prompt_names",
    "parse_affected_capabilities",
    "parse_execution_waves",
    "parse_optional_enum_field",
    "render_markdown_with_frontmatter",
    "slugify",
    "write_spec_lockfile",
]


CHANGE_ID_REGEX = re.compile(r"CHG-(\d+)", re.IGNORECASE)

BUG_ID_REGEX = re.compile(r"BUG-(\d+)", re.IGNORECASE)

COMPLETED_WAVE_STATES = frozenset(
    {"FROZEN", "MERGED", "DONE", "COMPLETED", "WAVE_MERGED"}
)

def extract_yaml_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extrai o bloco de frontmatter YAML do topo de uma especificação Markdown.

    Args:
        text: Conteúdo completo do arquivo Markdown.

    Returns:
        Tupla contendo `(dicionario_frontmatter, corpo_markdown)`.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break

    if end_idx == -1:
        return {}, text

    yaml_block = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        parsed = yaml.safe_load(yaml_block)
        if isinstance(parsed, dict):
            return parsed, body
    except yaml.YAMLError:
        return {}, text
    return {}, body

def render_markdown_with_frontmatter(frontmatter: dict[str, Any], body: str) -> str:
    """Serializa frontmatter YAML e corpo Markdown preservando ordem das chaves."""
    yaml_header = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    clean_body = body.lstrip("\n")
    return f"---\n{yaml_header}\n---\n\n{clean_body}"

def slugify(text: str) -> str:
    """Converte texto livre em slug seguro para nome de arquivo.

    Args:
        text: Texto a ser convertido.

    Returns:
        Slug em minúsculas separado por hífens.
    """
    clean_text = re.sub(r"[^\w\s-]", "", text.strip().lower())
    return re.sub(r"[-\s]+", "-", clean_text)

def get_next_change_id(spec_hub_dir: Path, change_type: str = "feature") -> str:
    """Calcula o próximo identificador sequencial (`CHG-XXX` ou `BUG-XXX`).

    Args:
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        change_type: Tipo de mudança (`feature` ou `bug`).

    Returns:
        Próximo ID formatado com 3 dígitos.
    """
    is_bug = change_type.strip().lower() == "bug"
    prefix = "BUG" if is_bug else "CHG"
    regex = BUG_ID_REGEX if is_bug else CHANGE_ID_REGEX
    highest = 0
    for subdir_name in ("active", "archive"):
        folder = spec_hub_dir / "changes" / subdir_name
        if not folder.is_dir():
            continue
        for md_file in folder.glob("*.md"):
            match = regex.search(md_file.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return f"{prefix}-{highest + 1:03d}"

def parse_affected_capabilities(raw_items: Any) -> list[AffectedCapability]:
    """Converte entradas brutas de frontmatter em `list[AffectedCapability]`."""
    if not isinstance(raw_items, list):
        return []
    result: list[AffectedCapability] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_reqs = item.get("requirements", [])
        reqs = (
            [strip_wikilink(str(r)) for r in raw_reqs if str(r).strip()]
            if isinstance(raw_reqs, list)
            else []
        )
        result.append(
            AffectedCapability(
                capability=strip_wikilink(str(item.get("capability") or "")),
                role=str(item.get("role") or "downstream-consumer"),
                requirements=reqs,
            )
        )
    return result

def parse_execution_waves(raw_items: Any) -> list[ExecutionWave]:
    """Converte entradas brutas de frontmatter em `list[ExecutionWave]`."""
    if not isinstance(raw_items, list):
        return []
    waves: list[ExecutionWave] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_reqs = item.get("requirements", [])
        reqs = (
            [strip_wikilink(str(r)) for r in raw_reqs if str(r).strip()]
            if isinstance(raw_reqs, list)
            else []
        )
        raw_deps = item.get("depends_on", [])
        deps = [int(d) for d in raw_deps] if isinstance(raw_deps, list) else []
        raw_wave = item.get("wave")
        wave_number = (
            len(waves) + 1
            if raw_wave is None or (isinstance(raw_wave, str) and not raw_wave.strip())
            else int(raw_wave)
        )
        waves.append(
            ExecutionWave(
                wave=wave_number,
                capability=strip_wikilink(str(item.get("capability") or "")),
                repo=str(item.get("repo") or ""),
                requirements=reqs,
                depends_on=deps,
                release_gate=bool(item.get("release_gate", False)),
                required_release=item.get("required_release"),
                status=str(item.get("status") or "PENDING"),
            )
        )
    return waves

def parse_optional_enum_field(value: Any, enum_cls: type[BugClassification] | type[EscapeStage]) -> Any:
    """Converte string opcional do frontmatter para enum ou None."""
    if not value:
        return None
    try:
        return enum_cls(str(value))
    except ValueError:
        return None

def normalize_proposal_prompt_names(raw_prompts: Any) -> list[str]:
    """Normaliza lista de prompts (strings ou dicts com `name`) para nomes únicos não vazios."""
    if not isinstance(raw_prompts, list):
        return []
    names: list[str] = []
    for item in raw_prompts:
        raw_name = item.get("name") if isinstance(item, dict) else item
        name = str(raw_name or "").strip()
        if name:
            names.append(name)
    return names

def load_change_proposal(path: Path) -> ChangeProposal:
    """Carrega um Change Proposal (`changes/active|archive/*.md`).

    Args:
        path: Caminho do arquivo Markdown do Change Proposal.

    Returns:
        Instância tipada de `ChangeProposal`.

    Raises:
        FileNotFoundError: Se o arquivo não existir.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Change Proposal não encontrado: {path}")
    frontmatter, _ = extract_yaml_frontmatter(path.read_text(encoding="utf-8"))
    prompts = normalize_proposal_prompt_names(frontmatter.get("prompts", []))
    return ChangeProposal(
        change_id=str(frontmatter.get("change_id") or path.stem),
        change_type=str(frontmatter.get("change_type") or "feature"),
        status=str(frontmatter.get("status") or "DRAFT"),
        primary_capability=strip_wikilink(
            str(frontmatter.get("primary_capability") or "")
        ),
        affected_capabilities=parse_affected_capabilities(
            frontmatter.get("affected_capabilities")
        ),
        execution_waves=parse_execution_waves(frontmatter.get("execution_waves")),
        bug_classification=parse_optional_enum_field(
            frontmatter.get("bug_classification"), BugClassification
        ),
        escape_stage=parse_optional_enum_field(
            frontmatter.get("escape_stage"), EscapeStage
        ),
        ishikawa_axis=str(frontmatter.get("ishikawa_axis") or ""),
        root_cause_category=str(frontmatter.get("root_cause_category") or ""),
        proposed_prevention=str(frontmatter.get("proposed_prevention") or ""),
        prompts=prompts,
        issue_ref=(
            str(frontmatter["issue_ref"])
            if frontmatter.get("issue_ref") is not None
            else None
        ),
        origin_spoke=(
            str(frontmatter["origin_spoke"])
            if frontmatter.get("origin_spoke") is not None
            else None
        ),
        delta=(
            dict(frontmatter["delta"])
            if isinstance(frontmatter.get("delta"), dict)
            else {}
        ),
        test_refs=(
            [str(item) for item in frontmatter["test_refs"]]
            if isinstance(frontmatter.get("test_refs"), list)
            else []
        ),
    )

def auto_compute_change_waves(
    affected: list[AffectedCapability],
    spec_hub_dir: Path,
) -> list[ExecutionWave]:
    """Calcula automaticamente ondas compostas a partir do spec-hub."""
    cap_nodes = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    if not cap_nodes:
        return []
    manifest_path = spec_hub_dir / "manifest.yaml"
    repo_dag: dict[str, list[str]] = {}
    if manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        repo_dag = {r.name: list(r.depends_on) for r in manifest.repositories}
    capability_dag = {
        cap.capability_id: list(cap.depends_on_capabilities) for cap in cap_nodes
    }
    code_owners_map = {
        cap.capability_id: list(cap.code_owners) for cap in cap_nodes
    }
    return calculate_composite_waves(
        affected_capabilities=affected,
        capability_dag=capability_dag,
        repo_dag=repo_dag,
        code_owners_map=code_owners_map,
    )

def build_change_frontmatter(
    change_id: str,
    change_type: str,
    primary_capability: str,
    affected: list[AffectedCapability],
    waves: list[ExecutionWave],
) -> dict[str, Any]:
    """Monta o dicionário de frontmatter YAML canônico para um Change Proposal."""
    return {
        "type": "change",
        "change_id": change_id,
        "change_type": change_type,
        "status": "DRAFT",
        "primary_capability": primary_capability,
        "affected_capabilities": [
            {
                "capability": f"[[{strip_wikilink(item.capability)}]]",
                "role": item.role,
                "requirements": [
                    f"[[{strip_wikilink(req)}]]" for req in item.requirements
                ],
            }
            for item in affected
        ],
        "execution_waves": [wave.model_dump() for wave in waves],
        "tags": ["change", change_type],
    }

def compute_lockfile_sha256(payload: dict[str, Any]) -> str:
    """Calcula SHA-256 canônico de um lockfile excluindo a chave `sha256`."""
    canonical = {k: v for k, v in payload.items() if k != "sha256"}
    serialized = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

def collect_upstream_contracts_sha(
    wave_cap: Any,
    cap_map: dict[str, Any],
) -> str:
    """Calcula SHA-256 canônico dos contratos das capabilities upstream."""
    upstream_contracts: list[dict[str, str]] = []
    for dep_id in wave_cap.depends_on_capabilities:
        dep_cap = cap_map.get(strip_wikilink(dep_id))
        if dep_cap is None:
            continue
        upstream_contracts.extend(
            {"symbol": contract.symbol, "signature": contract.signature}
            for contract in dep_cap.contracts
        )
    if not upstream_contracts:
        return ""
    serialized = json.dumps(
        upstream_contracts, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

def write_spec_lockfile(spoke_dir: Path, lockfile_data: dict[str, Any]) -> Path:
    """Persiste `.harness/spec-lock.json` no diretório do repositório spoke.

    Args:
        spoke_dir: Raiz local do repositório spoke.
        lockfile_data: Metadados gerados por `generate_spec_lockfile`.

    Returns:
        Path completo do arquivo gravado.
    """
    target_path = spoke_dir / ".harness" / "spec-lock.json"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(
        json.dumps(lockfile_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target_path
