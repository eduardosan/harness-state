"""Módulo de ciclo de vida de bugs guiado por SDD (Spec-Driven Bugfix Lifecycle).

Este módulo implementa a especificação técnica formalizada em
docs/architecture/bug-lifecycle-sdd-flow.md, incluindo estruturação de planos
de bug, persistência de evidências de nuvem e geração de testes TDD Fail-First.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import redis
import yaml
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam

from harness_state import bug_classification, prompt_promotion
from harness_state.agents import AgentRunner
from harness_state.bug_classification import (
    REQ_ID_PATTERN,
    SPEC_GAP_KEYWORDS,
    build_spoke_execution_wave,
    check_spec_gate_approval,
    create_bug_proposal,
    extract_explicit_req_ids,
    find_active_bug_proposal,
    find_capabilities_for_spoke,
    indicates_spec_gap,
    plan_unified_bug_proposal,
    resolve_manifest_repo_slug,
    score_capability_for_bug,
)
from harness_state.bug_parser import (
    BugPlan,
    apply_bug_issue_metadata_line,
    apply_bug_issue_topology_metadata,
    collect_manifest_repos,
    discover_candidate_repositories,
    extract_git_remote_slug,
    extract_repos_from_manifest_file,
    fetch_github_issue_bug_plan,
    find_latest_bug_spec_file,
    load_bug_plan_target,
    parse_bug_issue_markdown,
    parse_bug_issue_prompts_line,
    process_bug_issue_section_line,
    resolve_bug_plan_by_issue_id,
)
from harness_state.bug_topology import (
    bug_plan_mentions_prompts,
    build_spoke_dependency_map,
    calculate_spoke_wave_recursive,
    discover_prompts_for_bug_spoke,
    ensure_bug_plan_has_prompts,
    find_matching_spoke_child_dir,
    is_ai_agent_spoke,
    resolve_spoke_directory,
    resolve_spoke_wave_and_dependencies,
)
from harness_state.capabilities import load_all_capability_nodes, strip_wikilink
from harness_state.client import redis_bug_key
from harness_state.config import get_active_config
from harness_state.labels import normalize_bug_label
from harness_state.models import (
    BugClassification,
    CapabilityNode,
    EscapeStage,
)
from harness_state.runtimes.llm_tiers import LLMTierKind, resolve_llm_tier_chain
from harness_state.sensors.drift_sensor import (
    check_spec_code_drift,
    check_traceability,
)
from harness_state.spec.lifecycle import (
    COMPLETED_WAVE_STATES,
    collect_unsatisfied_wave_dependencies,
    consolidate_change_proposal,
    extract_yaml_frontmatter,
    load_change_proposal,
    record_wave_completion,
    render_markdown_with_frontmatter,
)
from harness_state.workspace import find_manifest_path

# Facade re-exports preserved for existing callers and Spec Hub contracts.
__all__ = [
    "REQ_ID_PATTERN",
    "SPEC_GAP_KEYWORDS",
    "BugPlan",
    "apply_bug_issue_metadata_line",
    "apply_bug_issue_topology_metadata",
    "bug_plan_mentions_prompts",
    "build_spoke_dependency_map",
    "build_spoke_execution_wave",
    "calculate_spoke_wave_recursive",
    "check_spec_gate_approval",
    "classify_bug_against_capability",
    "collect_manifest_repos",
    "create_bug_proposal",
    "discover_candidate_repositories",
    "discover_prompts_for_bug_spoke",
    "ensure_bug_plan_has_prompts",
    "extract_explicit_req_ids",
    "extract_git_remote_slug",
    "extract_repos_from_manifest_file",
    "fetch_github_issue_bug_plan",
    "find_active_bug_proposal",
    "find_capabilities_for_spoke",
    "find_latest_bug_spec_file",
    "find_matching_spoke_child_dir",
    "finish_bug_proposal",
    "indicates_spec_gap",
    "is_ai_agent_spoke",
    "load_bug_plan_target",
    "parse_bug_issue_markdown",
    "parse_bug_issue_prompts_line",
    "plan_unified_bug_proposal",
    "process_bug_issue_section_line",
    "resolve_bug_plan_by_issue_id",
    "resolve_manifest_repo_slug",
    "resolve_spoke_directory",
    "resolve_spoke_wave_and_dependencies",
    "score_capability_for_bug",
]


def compile_bug_issue_boundaries_markdown(plan: BugPlan) -> str:
    """Compila a seção de fronteiras arquiteturais e topológicas do defeito.

    Args:
        plan: Instância do BugPlan com a especificação do defeito.

    Returns:
        Bloco em Markdown descrevendo spoke, onda, dependências e contratos.
    """
    origin = getattr(plan, "origin_spoke", "")
    affected = getattr(plan, "affected_spoke", "")
    origin_line = (
        f"- **Spoke Originário:** `{origin}`\n"
        if origin and origin != affected and isinstance(origin, str)
        else ""
    )
    raw_wave = getattr(plan, "wave", 1)
    is_multi_wave = isinstance(raw_wave, int) and raw_wave > 1
    wave_line = f"- **Onda Topológica:** `Wave {raw_wave}`\n" if is_multi_wave else ""
    raw_deps = getattr(plan, "depends_on", [])
    deps_line = ""
    if isinstance(raw_deps, list) and raw_deps:
        deps_str = ", ".join(f"`{d}`" for d in raw_deps)
        deps_line = f"- **Depende de:** {deps_str}\n"

    spec_line = (
        f"- **Especificação Vinculada:** `{plan.linked_spec}`\n"
        if plan.linked_spec
        else ""
    )
    prompts_block = ""
    if plan.prompts:
        prompts_list_str = ", ".join(f"`{p}`" for p in plan.prompts)
        prompts_block = (
            "## 📝 Prompts de IA Sob Governança (Langfuse)\n"
            f"- **Prompts Afetados:** {prompts_list_str}\n\n"
        )

    return (
        "## 🎯 Fronteiras Arquiteturais & Capacidades DDD Afetadas\n"
        f"- **Spoke Afetado:** `{plan.affected_spoke}`\n"
        f"{origin_line}"
        f"{wave_line}"
        f"{deps_line}"
        f"- **Business Capability:** `{plan.affected_capability}`\n"
        f"- **Runtime Contract:** `{plan.runtime_contract}`\n"
        f"{spec_line}\n"
        f"{prompts_block}"
    )


def compile_bug_issue_markdown(plan: BugPlan) -> str:
    """Compila a especificação do plano de bug em Markdown canônico para a Issue.

    Args:
        plan: Instância do BugPlan a ser formatada.

    Returns:
        String contendo o corpo integral da Issue em Markdown padronizado.
    """
    steps_markdown = "\n".join(
        f"{idx + 1}. {step}" for idx, step in enumerate(plan.reproduction_steps)
    )
    if not steps_markdown:
        steps_markdown = "1. Reprodução guiada pelo teste unitário formal."

    log_block = ""
    if plan.selected_cloud_log:
        log_block = (
            "## ☁️ Evidência Selecionada no Google Cloud Logging (GCP)\n\n"
            "```json\n"
            f"{plan.selected_cloud_log.strip()}\n"
            "```\n\n"
        )

    summary_tag = (
        "<details>\n"
        "<summary>💬 Transcrição do Diálogo de Elicitação"
        " (Prompt Intake Trace)</summary>\n\n"
    )

    title_header = f"# {plan.title}\n\n" if plan.title else ""
    boundaries_block = compile_bug_issue_boundaries_markdown(plan)

    clean_rule = (
        plan.business_rule
        or "O sistema deve cumprir as garantias do contrato de negócio."
    )
    while clean_rule.startswith("Business Rule:"):
        clean_rule = clean_rule[len("Business Rule:") :].strip()

    return (
        "<!-- flywheel:bug-plan:v1 -->\n"
        f"{title_header}"
        f"## 📋 Sumário Executivo do Defeito\n{plan.summary}\n\n"
        "## 🔍 Sintomas Observados vs. Comportamento Esperado\n"
        f"- **Comportamento Observado:** {plan.observed_behavior}\n"
        f"- **Comportamento Esperado:** {plan.expected_behavior}\n\n"
        f"{log_block}"
        f"{boundaries_block}"
        "## 🔬 Passos Determinísticos de Reprodução\n"
        f"{steps_markdown}\n\n"
        "## 🧪 Especificação do Teste TDD (Fail-First Contract)\n"
        f"- **Arquivo Alvo:** `{plan.test_file_path}`\n"
        f"- **Nome da Função de Teste:** `{plan.test_function_name}`\n"
        "- **Docstring Mandatória:**\n"
        "  ```python\n"
        f'  """Business Rule: {clean_rule}"""\n'
        "  ```\n\n"
        f"{summary_tag}"
        f'> **Prompt Original:** "{plan.intake_prompt}"\n'
        "</details>\n"
    )


def enrich_bug_plan_topology(
    plan: BugPlan, workspace_root: Path | None = None
) -> BugPlan:
    """Enriquece o BugPlan com onda topológica e spoke originário do manifesto.

    Args:
        plan: Instância do BugPlan a enriquecer.
        workspace_root: Diretório opcional da raiz do workspace.

    Returns:
        A mesma instância de BugPlan com os campos de topologia preenchidos.
    """
    if not plan.origin_spoke:
        plan.origin_spoke = plan.affected_spoke

    ws = workspace_root or Path(".")
    wave, deps = resolve_spoke_wave_and_dependencies(
        plan.affected_spoke, workspace_root=ws
    )
    plan.wave = wave
    if not plan.depends_on:
        plan.depends_on = deps

    manifest = find_manifest_path(workspace_root=ws)
    ensure_bug_plan_has_prompts(plan=plan, workspace_root=ws, manifest_path=manifest)
    return plan


def resolve_bug_spec_marker(plan: BugPlan) -> str:
    """Resolve o identificador de requisito para `@pytest.mark.spec(...)`."""
    explicit = plan.req_id.strip()
    if explicit:
        return explicit
    if plan.linked_spec and plan.linked_spec.strip().upper().startswith("REQ-"):
        return plan.linked_spec.strip()
    combined = f"{plan.summary} {plan.runtime_contract} {plan.business_rule}"
    found = REQ_ID_PATTERN.findall(combined.upper())
    return found[0] if found else ""


def generate_test_file_from_plan(plan: BugPlan, base_directory: Path) -> Path:
    """Gera fisicamente o arquivo de teste unitário TDD Fail-First.

    Inclui os marcadores `@pytest.mark.spec(...)` (quando um `REQ-ID` está
    associado) e `@pytest.mark.bug(...)` além da docstring `Business Rule:`.

    Args:
        plan: Especificação formal do defeito contendo contratos e asserções.
        base_directory: Diretório raiz do módulo/spoke onde o teste será criado.

    Returns:
        Path absoluto para o arquivo de teste unitário instanciado.
    """
    rel_path = plan.test_file_path or "tests/unit/test_bug_repro.py"
    target_path = base_directory / rel_path
    if target_path.is_file() and target_path.read_text(encoding="utf-8").strip():
        return target_path
    target_path.parent.mkdir(parents=True, exist_ok=True)

    func_name = plan.test_function_name or "test_bug_reproduction"
    rule = plan.business_rule or "O sistema deve atender ao contrato de negócio."
    while rule.startswith("Business Rule:"):
        rule = rule[len("Business Rule:") :].strip()

    marker_lines: list[str] = []
    spec_marker = resolve_bug_spec_marker(plan)
    if spec_marker:
        marker_lines.append(f'@pytest.mark.spec("{spec_marker}")')
    bug_marker = f"ISSUE-{plan.issue_id}" if plan.issue_id else "BUG-REPRO"
    marker_lines.append(f'@pytest.mark.bug("{bug_marker}")')
    markers_block = "\n".join(marker_lines) + "\n"

    content = (
        '"""Teste de reprodução determinística TDD para bugfix."""\n\n'
        "import pytest\n\n\n"
        f"{markers_block}"
        f"def {func_name}() -> None:\n"
        f'    """Business Rule: {rule}"""\n'
        '    assert False, "Reprodução TDD: falha mandatória antes da correção."\n'
    )

    target_path.write_text(content, encoding="utf-8")
    return target_path


def load_cloud_environment_config(
    manifest_path: Path, environment: str = "production"
) -> dict[str, Any]:
    """Carrega as configurações de nuvem declaradas no manifest.yaml do spec-hub.

    Args:
        manifest_path: Caminho do arquivo manifest.yaml.
        environment: Nome do ambiente a ser carregado (default: production).

    Returns:
        Dicionário com as configurações do ambiente de nuvem.

    Raises:
        FileNotFoundError: Se o arquivo manifest não existir.
        KeyError: Se o ambiente não estiver declarado no manifest.
    """
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest não encontrado em {manifest_path}")

    with open(manifest_path, encoding="utf-8") as file_stream:
        manifest_data = yaml.safe_load(file_stream) or {}

    cloud_envs = manifest_data.get("cloud_environments", {})
    if environment not in cloud_envs:
        raise KeyError(
            f"Ambiente '{environment}' não declarado em cloud_environments do manifest."
        )

    return cloud_envs[environment]


def build_container_filter_clause(container_name: list[str] | str) -> str:
    """Constrói a cláusula de filtro de containers para o Cloud Logging.

    Args:
        container_name: Nome do container ou lista de nomes de containers.

    Returns:
        Cláusula de filtro `resource.labels.container_name` ou string vazia.
    """
    if isinstance(container_name, list) and container_name:
        clean_containers = [c.strip() for c in container_name if c and c.strip()]
        if len(clean_containers) == 1:
            return f'resource.labels.container_name="{clean_containers[0]}"'
        if len(clean_containers) > 1:
            clauses = [
                f'resource.labels.container_name="{c}"' for c in clean_containers
            ]
            return f"({' OR '.join(clauses)})"
        return ""
    if isinstance(container_name, str) and container_name.strip():
        return f'resource.labels.container_name="{container_name.strip()}"'
    return ""


def build_gcloud_logging_command(
    cloud_config: dict[str, Any],
    container_name: list[str] | str,
    severity: str = "ERROR",
    since: str = "1h",
    start_time: str | None = None,
    end_time: str | None = None,
    custom_filter: str | None = None,
    limit: int = 30,
) -> list[str]:
    """Constrói os argumentos para invocação da CLI gcloud logging read.

    Args:
        cloud_config: Dicionário com as configurações de nuvem do ambiente.
        container_name: Nome do container ou lista de nomes de containers no cluster GKE.
        severity: Nível mínimo de severidade do log.
        since: Janela relativa padrão caso start_time não seja informado.
        start_time: Timestamp de início opcional em ISO 8601.
        end_time: Timestamp de término opcional em ISO 8601.
        custom_filter: Filtro adicional opcional.
        limit: Quantidade máxima de entradas a ler.

    Returns:
        Lista de strings com a invocação parametrizada do comando gcloud.
    """
    project_id = cloud_config.get("project_id", "")
    cluster_name = cloud_config.get("kubernetes", {}).get("cluster_name", "")

    query_parts = ['resource.type="k8s_container"']
    if cluster_name:
        query_parts.append(f'resource.labels.cluster_name="{cluster_name}"')

    container_clause = build_container_filter_clause(container_name)
    if container_clause:
        query_parts.append(container_clause)

    if severity:
        query_parts.append(f"severity>={severity}")

    use_freshness = False
    if start_time and end_time:
        query_parts.append(f'timestamp >= "{start_time}" AND timestamp <= "{end_time}"')
    elif start_time:
        query_parts.append(f'timestamp >= "{start_time}"')
    elif since:
        use_freshness = True

    if custom_filter:
        query_parts.append(f"({custom_filter})")

    cmd = [
        "gcloud",
        "logging",
        "read",
        " ".join(query_parts),
        f"--project={project_id}",
    ]
    if use_freshness:
        cmd.append(f"--freshness={since}")
    cmd.extend([f"--limit={limit}", "--format=json"])
    return cmd


def resolve_container_name_for_spoke(
    spoke: str,
    container_map: dict[str, str] | None = None,
) -> str:
    """Mapeia um spoke para o nome do container usando o mapa declarativo do manifest.

    Args:
        spoke: Identificador ou nome do repositório/spoke.
        container_map: Mapeamento opcional `{spoke_substr: container_name}` vindo de
            `manifest.yaml::cloud_environments.<env>.containers`.

    Returns:
        Nome do container resolvido ou o próprio `spoke` normalizado.
    """
    clean_spoke = spoke.strip().lower()
    if container_map:
        for key, val in container_map.items():
            clean_key = key.strip().lower()
            if clean_key and (clean_key in clean_spoke or clean_spoke in clean_key):
                return val
    return spoke.strip() or "unknown"


def resolve_flow_containers_for_spoke(
    spoke: str,
    container_map: dict[str, str] | None = None,
    companion_containers: list[str] | None = None,
) -> list[str]:
    """Resolve o container primário do spoke e containers auxiliares declarados.

    Args:
        spoke: Nome do spoke afetado.
        container_map: Mapeamento opcional de spoke para container.
        companion_containers: Containers auxiliares declarados no ambiente.

    Returns:
        Lista deduplicada de nomes de containers envolvidos no fluxo.
    """
    primary = resolve_container_name_for_spoke(spoke, container_map=container_map)
    containers: list[str] = [primary] if primary else []
    for companion in companion_containers or []:
        clean = companion.strip()
        if clean and clean not in containers:
            containers.append(clean)
    return containers


def build_fallback_log_query_context(
    user_response: str,
    base_containers: list[str],
    container_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Constrói parâmetros de busca de logs por heurística quando o LLM falha.

    Args:
        user_response: Texto livre informado pelo usuário.
        base_containers: Lista base de containers já em análise.
        container_map: Mapeamento opcional de alias -> container.

    Returns:
        Dicionário estruturado de parâmetros de busca.
    """
    containers = list(base_containers)
    lower_resp = user_response.lower()
    for alias, container_name in (container_map or {}).items():
        if alias.lower() in lower_resp and container_name not in containers:
            containers.append(container_name)
    for token in re.findall(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b", lower_resp):
        if (
            token not in containers
            and any(token in base or base in token for base in base_containers)
            or token not in containers
            and (
                "crm" in token
                or "api" in token
                or "runtime" in token
                or "worker" in token
            )
        ):
            containers.append(token)
    return {
        "containers": containers,
        "since": "6h" if "ontem" in lower_resp else "2h",
        "start_time": None,
        "end_time": None,
        "severity": "ERROR",
        "custom_filter": None,
    }


def extract_log_query_context_with_llm(
    user_response: str,
    base_containers: list[str],
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
    container_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Mapeia o contexto livre do usuário para parâmetros estruturados de log via LLM.

    Args:
        user_response: Texto livre informado pelo usuário com detalhes adicionais.
        base_containers: Lista base de containers já em análise.
        base_url: URL base opcional da API OpenAI.
        api_key: Chave opcional da API.
        model_name: Nome do modelo LLM.
        container_map: Mapeamento opcional de aliases declarados no manifest.

    Returns:
        Dicionário com containers, since, start_time, end_time e severidade.
    """
    mapping_lines = [
        f"- '{alias}' -> {cname}" for alias, cname in (container_map or {}).items()
    ]
    mapping_block = (
        "\n\nDECLARED SERVICE MAPPING:\n" + "\n".join(mapping_lines)
        if mapping_lines
        else ""
    )
    system_instruction = (
        "You are an SRE and Observability Engineer specialized in GCP "
        "Cloud Logging and Kubernetes.\n"
        "Your mission is to extract structured log search parameters from "
        "the user's free-form report."
        f"{mapping_block}\n\n"
        "Respond EXCLUSIVELY in JSON format with keys:\n"
        "{\n"
        '  "containers": ["container1", "container2"],\n'
        '  "since": "2h",\n'
        '  "start_time": null,\n'
        '  "end_time": null,\n'
        '  "severity": "ERROR",\n'
        '  "custom_filter": null\n'
        "}"
    )

    user_content = (
        f"Initial flow containers: {base_containers}\n"
        f'Additional user report: "{user_response}"'
    )

    data = call_llm_json_completion(
        system_instruction=system_instruction,
        user_content=user_content,
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        stream=False,
    )

    if not data or not isinstance(data, dict):
        return build_fallback_log_query_context(user_response, base_containers)

    extracted_containers = data.get("containers") or []
    final_containers = list(base_containers)
    for c in extracted_containers:
        if c and c not in final_containers:
            final_containers.append(c)

    return {
        "containers": final_containers,
        "since": data.get("since") or "2h",
        "start_time": data.get("start_time"),
        "end_time": data.get("end_time"),
        "severity": data.get("severity") or "ERROR",
        "custom_filter": data.get("custom_filter"),
    }


def format_gcloud_log_entries_summary(entries: list[dict[str, Any]]) -> list[str]:
    """Formata um resumo conciso das primeiras entradas de log do GCP.

    Args:
        entries: Lista de dicionários de eventos de log do Cloud Logging.

    Returns:
        Lista de linhas de resumo formatadas.
    """
    sample_msgs: list[str] = []
    for entry in entries[:3]:
        ts = entry.get("timestamp", "")
        json_payload = entry.get("jsonPayload")
        payload = entry.get("textPayload") or (
            json_payload.get("message") if isinstance(json_payload, dict) else None
        )
        if not payload and isinstance(json_payload, dict):
            payload = json.dumps(json_payload)
        if payload:
            first_line = str(payload).strip().splitlines()[0]
            sample_msgs.append(f"    • [{ts[:19]}] {first_line[:90]}")
    return sample_msgs


def execute_gcloud_log_query(cmd: list[str]) -> tuple[str | None, list[dict[str, Any]]]:
    """Executa um comando `gcloud logging read` e decodifica as entradas JSON.

    Args:
        cmd: Lista de argumentos do comando `gcloud`.

    Returns:
        Tupla `(raw_stdout_ou_None, lista_de_entradas)`.
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        sys.stdout.write(f"  ⚠ Não foi possível executar gcloud: {exc}\n\n")
        sys.stdout.flush()
        return None, []

    if proc.returncode != 0 or not proc.stdout.strip():
        return "", []

    raw_stdout = proc.stdout.strip()
    try:
        parsed = json.loads(raw_stdout)
        return raw_stdout, parsed if isinstance(parsed, list) else []
    except Exception:  # noqa: BLE001
        return raw_stdout, []


def print_discovered_log_entries(
    entries: list[dict[str, Any]],
    header_msg: str,
) -> None:
    """Imprime no stdout a confirmação e o resumo das entradas de log localizadas.

    Args:
        entries: Lista de eventos de erro localizados.
        header_msg: Mensagem de cabeçalho de confirmação.
    """
    sys.stdout.write(header_msg)
    sample_msgs = format_gcloud_log_entries_summary(entries)
    if sample_msgs:
        sys.stdout.write(
            "  Resumo dos eventos encontrados:\n" + "\n".join(sample_msgs) + "\n\n"
        )
    sys.stdout.flush()


def load_production_cloud_config(manifest_path: Path | None) -> dict[str, Any] | None:
    """Carrega `cloud_environments.production` do manifest ou reporta ausência."""
    if not (manifest_path and manifest_path.is_file()):
        sys.stdout.write(
            "  ⚠ manifest.yaml com `cloud_environments.production` não informado; "
            "consulta automática de logs pulada.\n"
        )
        sys.stdout.flush()
        return None
    try:
        return load_cloud_environment_config(manifest_path, "production")
    except (KeyError, OSError, yaml.YAMLError) as exc:
        sys.stdout.write(
            f"  ⚠ Configuração `cloud_environments.production` indisponível "
            f"em {manifest_path}: {exc}\n"
        )
        sys.stdout.flush()
        return None


def interactive_fetch_cloud_logs(
    spoke: str = "",
    manifest_path: Path | None = None,
    prompt_fn: Callable[[str], str] | None = None,
    default_window: str = "2h",
) -> str | None:
    """Investiga automaticamente logs no fluxo do agente e do runtime auxiliar.

    Elimina perguntas iniciais. Se nada for localizado automaticamente, solicita
    mais informações ao usuário e mapeia via LLM novos serviços e janelas.

    Args:
        spoke: Nome do spoke afetado para resolver os containers do fluxo.
        manifest_path: Caminho opcional do manifest.yaml.
        prompt_fn: Função opcional para captura de input do usuário.
        default_window: Janela relativa padrão (default: 2h).

    Returns:
        String contendo os logs JSON curados ou None.
    """
    active_prompt_fn = prompt_fn or input
    cloud_config = load_production_cloud_config(manifest_path)
    if cloud_config is None:
        return None

    raw_container_map = cloud_config.get("containers")
    container_map = (
        {str(k): str(v) for k, v in raw_container_map.items()}
        if isinstance(raw_container_map, dict)
        else {}
    )
    raw_companions = cloud_config.get("companion_containers")
    companions = (
        [str(item) for item in raw_companions]
        if isinstance(raw_companions, list)
        else []
    )
    flow_containers = resolve_flow_containers_for_spoke(
        spoke,
        container_map=container_map,
        companion_containers=companions,
    )
    containers_label = ", ".join(flow_containers)

    sys.stdout.write(
        f"\n  ⏳ Analisando logs do fluxo ({containers_label}) no "
        "GCP Cloud Logging...\n"
    )
    sys.stdout.flush()

    cmd = build_gcloud_logging_command(
        cloud_config=cloud_config,
        container_name=flow_containers,
        severity="ERROR",
        since=default_window,
        limit=25,
    )
    raw_stdout, entries = execute_gcloud_log_query(cmd)
    if raw_stdout is None:
        return None

    if entries:
        print_discovered_log_entries(
            entries,
            f"  ✓ {len(entries)} eventos de erro localizados no fluxo "
            f"({containers_label})!\n",
        )
        return raw_stdout

    sys.stdout.write(
        f"  ⚠ Nenhum log de erro localizado automaticamente no fluxo "
        f"({containers_label}) na janela recente ({default_window}).\n"
    )
    sys.stdout.flush()

    try:
        user_info = active_prompt_fn(
            "Forneça mais detalhes para localizar os logs (ex: quando aconteceu "
            "o erro, horário aproximado ou outros serviços envolvidos como "
            "evo-crm, evolution-api) [Enter para pular]: "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        user_info = ""

    if not user_info:
        sys.stdout.write(
            "  Prosseguindo com a elicitação técnica do defeito via IA.\n\n"
        )
        sys.stdout.flush()
        return None

    sys.stdout.write("  🤖 Mapeando contexto e serviços adicionais via IA...\n")
    sys.stdout.flush()

    query_params = extract_log_query_context_with_llm(
        user_response=user_info,
        base_containers=flow_containers,
    )
    refined_containers = query_params.get("containers") or flow_containers
    refined_start = query_params.get("start_time")

    sys.stdout.write(
        "  ⏳ Reconsultando logs no GCP para os serviços: "
        f"{', '.join(refined_containers)}...\n"
    )
    sys.stdout.flush()

    second_cmd = build_gcloud_logging_command(
        cloud_config=cloud_config,
        container_name=refined_containers,
        severity=query_params.get("severity") or "ERROR",
        since=(query_params.get("since") or default_window)
        if not refined_start
        else "",
        start_time=refined_start,
        end_time=query_params.get("end_time"),
        custom_filter=query_params.get("custom_filter"),
        limit=25,
    )
    second_stdout, second_entries = execute_gcloud_log_query(second_cmd)
    if second_stdout is None:
        return None

    if second_entries:
        print_discovered_log_entries(
            second_entries,
            f"  ✓ {len(second_entries)} eventos de erro localizados nos "
            "serviços expandidos!\n",
        )
        return second_stdout

    sys.stdout.write(
        "  ⚠ Nenhum log encontrado mesmo com os parâmetros adicionais.\n"
        "  Prosseguindo com a elicitação técnica do defeito via IA.\n\n"
    )
    sys.stdout.flush()
    return None


def resolve_most_probable_spoke(
    candidate_spoke: str,
    known_repos: list[Any],
) -> str:
    """Resolve e normaliza o repositório mais provável a partir de conhecidos.

    Args:
        candidate_spoke: Nome retornado pelo LLM ou inferido pelo contexto.
        known_repos: Lista de nomes ou dicionários de repositórios conhecidos.

    Returns:
        Nome canônico do repositório mais provável ou 'unknown'.
    """
    clean_candidate = candidate_spoke.strip().lower()
    if clean_candidate in ("", "unknown", "none", "null"):
        return "unknown"

    repo_names: list[str] = []
    for r in known_repos:
        if isinstance(r, dict) and "name" in r:
            repo_names.append(r["name"])
        elif isinstance(r, str):
            repo_names.append(r.split()[0].strip())

    for name in repo_names:
        clean_name = name.lower()
        if clean_candidate == clean_name or clean_candidate.endswith(f"/{clean_name}"):
            return name

    for name in repo_names:
        clean_name = name.lower()
        if clean_name in clean_candidate or clean_candidate in clean_name:
            return name

    return candidate_spoke


def infer_spoke_from_prompt_heuristic(
    prompt: str,
    repos_context: list[Any],
) -> str:
    """Infere deterministicamente o spoke mais provável por palavras-chave do domínio.

    Args:
        prompt: Relato do usuário.
        repos_context: Lista de repositórios conhecidos.

    Returns:
        Nome do spoke mais provável ou 'unknown'.
    """
    clean_p = prompt.lower()
    repo_names: list[str] = []
    for r in repos_context:
        name = r.get("name") if isinstance(r, dict) else str(r).split()[0].strip()
        if not name:
            continue
        repo_names.append(name)
        name_tokens = [tok for tok in re.split(r"[-_]", name.lower()) if len(tok) > 2]
        if name.lower() in clean_p or (
            name_tokens and sum(1 for tok in name_tokens if tok in clean_p) >= 2
        ):
            return name

    if len(repo_names) == 1:
        return repo_names[0]
    return "unknown"


def extract_json_payload_from_text(text: str) -> dict[str, Any] | None:
    """Extrai um payload JSON válido a partir de uma saída textual do agente.

    Args:
        text: Texto bruto emitido pelo agente ou LLM.

    Returns:
        Dicionário com o payload JSON decodificado ou None.
    """
    clean = text.strip()
    if not clean:
        return None

    match_markdown = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean, re.DOTALL)
    if match_markdown:
        try:
            return json.loads(match_markdown.group(1).strip())
        except json.JSONDecodeError:
            pass

    start_idx = clean.find("{")
    end_idx = clean.rfind("}")
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        candidate = clean[start_idx : end_idx + 1]
        try:
            return json.loads(candidate.strip())
        except json.JSONDecodeError:
            pass

    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        return None


def process_llm_stream_chunk(
    delta: Any,
    target_model: str,
    thought_header_printed: bool,
    tokens: list[str],
) -> bool:
    """Processa um único chunk delta do stream OpenAI e escreve no stdout.

    Args:
        delta: Objeto delta do chunk.
        target_model: Nome do modelo LLM.
        thought_header_printed: Indica se o cabeçalho de pensamento já foi impresso.
        tokens: Lista acumuladora de tokens de conteúdo.

    Returns:
        Novo estado de `thought_header_printed`.
    """
    reasoning_tk = getattr(delta, "reasoning_content", None)
    if reasoning_tk:
        if not thought_header_printed:
            sys.stdout.write(f"\n💭 [{target_model} Pensamento]:\n  ")
            thought_header_printed = True
        sys.stdout.write(reasoning_tk)
        sys.stdout.flush()
        return thought_header_printed

    tk = getattr(delta, "content", None)
    if not tk:
        return thought_header_printed

    tokens.append(tk)
    display_tk = tk
    if "<think>" in display_tk:
        if not thought_header_printed:
            sys.stdout.write(f"\n💭 [{target_model} Pensamento]:\n  ")
            thought_header_printed = True
        display_tk = display_tk.replace("<think>", "")
    if "</think>" in display_tk:
        display_tk = display_tk.replace("</think>", "\n\n")

    sys.stdout.write(display_tk)
    sys.stdout.flush()
    return thought_header_printed


def consume_llm_stream_response(
    stream_resp: Any,
    target_model: str,
) -> str:
    """Consome o stream de tokens do cliente OpenAI e imprime pensamento/conteúdo.

    Args:
        stream_resp: Iterador de chunks retornado pelo `client.chat.completions.create`.
        target_model: Nome do modelo em execução.

    Returns:
        Conteúdo textual acumulado dos chunks de resposta.
    """
    tokens: list[str] = []
    thought_header_printed = False

    for chunk in stream_resp:
        if not chunk.choices:
            continue
        thought_header_printed = process_llm_stream_chunk(
            chunk.choices[0].delta, target_model, thought_header_printed, tokens
        )

    sys.stdout.write("\n")
    sys.stdout.flush()
    return "".join(tokens)


def request_tier_json_completion(
    tier: Any,
    messages: list[ChatCompletionMessageParam],
    stream: bool,
) -> dict[str, Any] | None:
    """Executa requisição JSON em um único tier LLM com candidatos de modelo."""

    extra_headers = dict(tier.headers) if tier.headers else None
    client = OpenAI(
        base_url=tier.base_url,
        api_key=tier.api_key,
        timeout=60.0,
        default_headers=extra_headers,
    )
    candidate_models = [tier.model_name]
    if tier.kind == LLMTierKind.OLLAMA and ":7b" in tier.model_name:
        candidate_models.append(tier.model_name.replace(":7b", ":latest"))

    for target_model in candidate_models:
        try:
            if stream:
                stream_resp = client.chat.completions.create(
                    model=target_model,
                    messages=messages,
                    temperature=0.1,
                    stream=True,
                )
                raw_content = consume_llm_stream_response(stream_resp, target_model)
            else:
                sync_resp = client.chat.completions.create(
                    model=target_model,
                    messages=messages,
                    temperature=0.1,
                    stream=False,
                )
                raw_content = sync_resp.choices[0].message.content or ""

            parsed = extract_json_payload_from_text(raw_content)
            if parsed is not None:
                return parsed
        except Exception:  # noqa: BLE001, S112
            continue
    return None


def call_llm_json_completion(
    system_instruction: str,
    user_content: str,
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
    stream: bool = True,
) -> dict[str, Any] | None:
    """Envia requisição JSON seguindo failover `opencode → openrouter → ollama`.

    Args:
        system_instruction: Mensagem de sistema / prompt mestre.
        user_content: Mensagem de entrada do usuário.
        base_url: Endpoint base explícito opcional.
        api_key: Chave de API explícita opcional.
        model_name: Nome do modelo alvo opcional.
        stream: Habilita streaming dos tokens no terminal.

    Returns:
        Dicionário com o payload JSON decodificado ou None em caso de falha.
    """

    resolved_ollama_url = base_url
    resolved_ollama_key = api_key
    if not resolved_ollama_url or not resolved_ollama_key:
        default_url, default_key = AgentRunner()._resolve_ollama_settings()
        resolved_ollama_url = resolved_ollama_url or default_url
        resolved_ollama_key = resolved_ollama_key or default_key

    tiers = resolve_llm_tier_chain(
        primary_model_override=model_name,
        base_url_override=resolved_ollama_url,
        api_key_override=resolved_ollama_key,
    )
    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": user_content},
    ]

    for tier in tiers:
        parsed = request_tier_json_completion(tier, messages, stream)
        if parsed is not None:
            return parsed

    return None


def format_manifest_repos_for_prompt(repos_context: list[Any]) -> list[str]:
    """Formata a lista de repositórios do manifesto para inclusão no prompt do LLM.

    Args:
        repos_context: Lista de dicionários ou strings de repositórios.

    Returns:
        Lista de descrições formatadas.
    """
    repos_desc: list[str] = []
    for r in repos_context:
        if isinstance(r, dict):
            details = [f"name: {r.get('name')}"]
            for key in ("role", "entrypoint", "description"):
                if r.get(key):
                    details.append(f"{key}: {r.get(key)}")
            repos_desc.append("{" + ", ".join(details) + "}")
        else:
            repos_desc.append(str(r))
    return repos_desc


def build_fallback_bug_plan(
    prompt: str,
    repos_context: list[Any],
    cloud_log: str | None,
) -> BugPlan:
    """Constrói um `BugPlan` padrão por heurística quando o LLM não retorna JSON.

    Args:
        prompt: Relato livre do usuário.
        repos_context: Lista de repositórios conhecidos.
        cloud_log: Evidência opcional do Cloud Logging.

    Returns:
        Instância de BugPlan preenchida com valores padrão seguros.
    """
    inferred_spoke = infer_spoke_from_prompt_heuristic(prompt, repos_context)
    plan = BugPlan(
        title=(
            f"[Bug] {prompt[:60]}..."
            if len(prompt) > 60
            else f"[Bug] {prompt or 'Defeito'}"
        ),
        summary=prompt or "Defeito a ser investigado via TDD.",
        observed_behavior="Comportamento anômalo reportado em tempo de execução.",
        expected_behavior="Execução conforme as regras de negócio.",
        affected_spoke=inferred_spoke,
        affected_capability="core",
        runtime_contract="Service.execute",
        reproduction_steps=["1. Reproduzir o fluxo reportado pelo usuário."],
        test_file_path="tests/unit/test_bug_repro.py",
        test_function_name="test_reproduce_reported_bug",
        business_rule="O sistema deve cumprir as garantias do contrato de negócio.",
        selected_cloud_log=cloud_log,
        intake_prompt=prompt,
        prompts=[],
    )
    return enrich_bug_plan_topology(plan)


def request_bug_plan_json(
    system_instruction: str,
    user_content: str,
    task_label: str,
    agent: Any,
    continue_session: bool,
    base_url: str,
    api_key: str,
    model_name: str,
    stream: bool,
) -> dict[str, Any] | None:
    """Solicita JSON estruturado ao agente CLI (se informado) ou ao LLM HTTP."""
    plan_data = None
    if agent is not None:
        agent_prompt = (
            f"{system_instruction}\n\n"
            f"{user_content}\n\n"
            "Responda estritamente com o bloco JSON contendo as chaves solicitadas."
        )
        exit_code, agent_output = AgentRunner().run_prompt(
            agent=agent,
            working_dir=Path("."),
            prompt_text=agent_prompt,
            task_label=task_label,
            continue_session=continue_session,
        )
        if exit_code == 0 and agent_output:
            plan_data = extract_json_payload_from_text(agent_output)

    if plan_data:
        return plan_data

    return call_llm_json_completion(
        system_instruction=system_instruction,
        user_content=user_content,
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        stream=stream,
    )


def build_bug_plan_from_dict(
    plan_data: dict[str, Any],
    prompt: str,
    repos_context: list[Any],
    cloud_log: str | None,
) -> BugPlan:
    """Constrói um `BugPlan` a partir do JSON retornado na eliciação."""
    raw_spoke = plan_data.get("affected_spoke") or ""
    resolved_spoke = resolve_most_probable_spoke(raw_spoke, repos_context)
    if resolved_spoke == "unknown":
        resolved_spoke = infer_spoke_from_prompt_heuristic(prompt, repos_context)

    return BugPlan(
        title=plan_data.get("title") or f"[Bug] {prompt}",
        summary=plan_data.get("summary") or prompt,
        observed_behavior=(
            plan_data.get("observed_behavior") or "Comportamento divergente observado."
        ),
        expected_behavior=(
            plan_data.get("expected_behavior") or "Comportamento esperado pelo negócio."
        ),
        affected_spoke=resolved_spoke,
        affected_capability=plan_data.get("affected_capability") or "core",
        runtime_contract=plan_data.get("runtime_contract") or "Service.execute",
        reproduction_steps=plan_data.get("reproduction_steps") or [],
        test_file_path=(
            plan_data.get("test_file_path") or "tests/unit/test_bug_repro.py"
        ),
        test_function_name=(
            plan_data.get("test_function_name") or "test_reproduce_reported_bug"
        ),
        business_rule=(
            plan_data.get("business_rule")
            or "O sistema deve cumprir as garantias do contrato de negócio."
        ),
        selected_cloud_log=cloud_log,
        intake_prompt=prompt,
        prompts=plan_data.get("prompts") or [],
    )


def elicit_bug_plan_with_llm(
    prompt: str,
    manifest_repos: list[Any] | None = None,
    cloud_log: str | None = None,
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
    stream: bool = True,
    agent: Any = None,
    continue_session: bool | None = None,
) -> BugPlan:
    """Elicita uma especificação formal de bug a partir de um prompt informal via LLM.

    Args:
        prompt: Relato livre do defeito informado pelo usuário.
        manifest_repos: Lista opcional de repositórios ou metadados conhecidos.
        cloud_log: Evidência de log curada opcional coletada do Cloud Logging.
        base_url: URL base compatível com a API da OpenAI.
        api_key: Chave de API para autenticação no servidor LLM.
        model_name: Nome do modelo no servidor LLM.
        stream: Se True, transmite a resposta do modelo em tempo real no console.
        agent: Instância opcional de DetectedAgent para execução via CLI.
        continue_session: Se True, retoma sessão anterior. Padrão None (desativado).

    Returns:
        Instância estruturada de BugPlan.
    """
    resolved_continue = (
        bool(continue_session) if continue_session is not None else False
    )
    repos_context = manifest_repos or []
    repos_desc = format_manifest_repos_for_prompt(repos_context)

    system_instruction = (
        "You are a Software Architect and QA Engineer specialized in "
        "Spec-Driven Development (SDD) and Domain-Driven Design (DDD).\n"
        "Your mission is to convert an informal bug report into a formal, "
        "rigorous defect specification.\n\n"
        "MANDATORY SPOKE INFERENCE:\n"
        "If the user does not name the repository directly, you MUST analyze "
        "the symptoms and context to INFER THE MOST LIKELY SPOKE among the "
        "known ecosystem repositories provided, using their roles, names, and "
        "entrypoints.\n"
        "Set 'unknown' only when there is complete cross-cutting ambiguity.\n\n"
        "You MUST respond EXCLUSIVELY in JSON format with keys:\n"
        '- "title": Concise Issue title (e.g., "fix(customer-support-vehicles): '
        'car search error")\n'
        '- "summary": Executive summary of the failure in 1 to 2 sentences\n'
        '- "observed_behavior": Observed anomalous behavior\n'
        '- "expected_behavior": Expected behavior per the business rule\n'
        '- "affected_spoke": Identified repository/spoke name from known repos\n'
        '- "affected_capability": Impacted DDD/business capability name\n'
        '- "runtime_contract": Violated contract class/method name\n'
        '- "reproduction_steps": List of strings with deterministic reproduction steps\n'
        '- "test_file_path": Relative TDD test file path '
        '(e.g., "tests/unit/test_vehicle_search.py")\n'
        '- "test_function_name": Unit test function name '
        '(e.g., "test_vehicle_search_returns_available_cars")\n'
        '- "business_rule": Mandatory business rule for the TDD test docstring\n'
        '- "prompts": List of Langfuse-governed prompt identifiers '
        '(e.g., ["vehicles/vehicle_search_agent_instruction"]) if the bug involves '
        "AI agents, system instructions, or prompts.py\n"
    )

    user_content = (
        f'Informal user report: "{prompt}"\n'
        "Known ecosystem repositories:\n" + "\n".join(f"- {d}" for d in repos_desc)
    )
    if cloud_log:
        user_content += (
            f"\nEvidence collected from Cloud Logging:\n```json\n{cloud_log}\n```\n"
        )

    plan_data = request_bug_plan_json(
        system_instruction=system_instruction,
        user_content=user_content,
        task_label="eliciação técnica do defeito",
        agent=agent,
        continue_session=resolved_continue,
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        stream=stream,
    )
    if not plan_data:
        return build_fallback_bug_plan(prompt, repos_context, cloud_log)

    plan = build_bug_plan_from_dict(plan_data, prompt, repos_context, cloud_log)
    return enrich_bug_plan_topology(plan)


def build_bug_fix_prompt(plan: BugPlan, test_file_path: str) -> str:
    """Constrói o prompt prescritivo para o agente de IA solucionar o defeito.

    Args:
        plan: Especificação formal do defeito (BugPlan).
        test_file_path: Caminho do arquivo de teste de reprodução TDD (Red).

    Returns:
        Texto estruturado em Markdown com as instruções operacionais de fix.
    """
    lines = [
        f"# 🛠️ Task: TDD Bug Fix: {plan.title}",
        f"- **Target Spoke:** `{plan.affected_spoke}`",
        f"- **Affected DDD Capability:** `{plan.affected_capability}`",
        f"- **Violated Contract:** `{plan.runtime_contract}`",
        "",
        "## 📋 Diagnosis and Defect Rules",
        f"- **Summary:** {plan.summary}",
        f"- **Observed Behavior:** {plan.observed_behavior}",
        f"- **Expected Behavior:** {plan.expected_behavior}",
        f"- **Mandatory Business Rule:** {plan.business_rule}",
        "",
        "## 🧪 TDD Reproduction Test (Fail-First Red)",
        "The unit test reproducing the failure already exists and is failing:",
        f"- **File:** `{test_file_path}`",
        f"- **Function:** `{plan.test_function_name}`",
        "",
        "## 🎯 Mandatory Execution Instructions:",
        f"1. Inspect `{test_file_path}` to understand the required contract and assertion.",
        "2. Locate the responsible source code in the project and apply the minimal fix.",
        (f"3. Run the test with pytest and ensure `{test_file_path}` passes (Green)."),
        "4. Mandatory Root Cause Analysis (RCA, Ishikawa Diagram, and 5 Whys):",
        (
            "   - BEFORE modifying any code, build an Ishikawa Diagram covering "
            "all 6 categories: Method, Machine/Environment, People/Agent, "
            "Material/Dependencies, Measurement/Tests, and Environment."
        ),
        (
            "   - Answer the 5 Whys and reject fixes that only address the "
            "surface symptom."
        ),
        (
            "   - DELIVERABLE: include the Ishikawa Diagram and 5 Whys in the "
            "Pull Request body ('Ishikawa' and '5 Whys' sections). Without them, "
            "the fix is considered incomplete."
        ),
        (
            "   - NEVER mask errors or missing dependencies by wrapping calls "
            "in try-except or artificial mocks."
        ),
        (
            "   - If a CLI command, binary (e.g., gcloud, git, uv), or service "
            "failed, investigate the structural root cause and environment."
        ),
        ("   - Use the 5 Whys to ensure your fix resolves the deep root cause."),
        "5. Mandatory Architectural Guidelines:",
        "   - NEVER define nested functions (except required decorators).",
        "   - NEVER nest try-except blocks.",
        "   - NEVER use leading underscores on standalone module variables or functions.",
        "   - Keep cognitive complexity <= 15 (enforced by complexipy).",
        "   - Imports must be strictly sorted with isort, without try-except.",
        "   - Comply strictly with PEP 8 (88 columns) and Google Style Docstrings.",
        (
            "6. Validation: Run local sensors (`just verify` or `pytest`) and "
            "ensure 100% success with no regressions."
        ),
    ]
    if plan.issue_id:
        lines.append(
            f"7. Issue Link: the Pull Request body MUST include `Fixes #{plan.issue_id}` "
            f"and the branch name must include `issue-{plan.issue_id}`. Otherwise "
            "the post-merge pipeline cannot match the issue and topological waves "
            "will not advance."
        )
    return "\n".join(lines)


def build_bug_feedback_prompt(
    plan: BugPlan,
    test_file_path: str,
    feedback: str,
    iteration: int,
    max_iterations: int,
) -> str:
    """Constrói prompt de feedback prescritivo para iterações do ciclo de bugfix.

    Args:
        plan: Especificação formal do defeito (BugPlan).
        test_file_path: Caminho do arquivo de teste de reprodução TDD (Red).
        feedback: Diagnóstico com falhas nos testes ou sensores determinísticos.
        iteration: Número da iteração atual no ciclo interativo.
        max_iterations: Limite máximo de iterações configurado.

    Returns:
        Texto estruturado em Markdown com feedback detalhado para o agente.
    """
    lines = [
        (
            f"# ⚠️ Incomplete Fix: Defect Verification Failed "
            f"({iteration}/{max_iterations})"
        ),
        f"- **Defect:** `{plan.title}`",
        f"- **Target Spoke:** `{plan.affected_spoke}`",
        f"- **TDD Test:** `{test_file_path}`",
        "",
        "## ❌ Previous Attempt Failure Diagnosis",
        "The previous fix attempt failed tests or deterministic sensors:",
        "```",
        feedback.strip(),
        "```",
        "",
        "## 🎯 Fix Instructions:",
        (
            f"1. Carefully analyze the failure above and fix the source code "
            f"in `{plan.affected_spoke}`."
        ),
        f"2. Test `{test_file_path}` must pass (Green phase).",
        (
            "3. Deterministic sensors (`just verify` or pytest) must pass 100% "
            "with no regressions."
        ),
        (
            "4. Preserve architectural guidelines: no nested functions, "
            "no nested try-except blocks,"
        ),
        "   strict isort, PEP 8, and Google Python Style docstrings.",
    ]
    if plan.issue_id:
        lines.append(f"5. Remember to preserve the link to issue `{plan.issue_id}`.")
    return "\n".join(lines)


def refine_bug_plan_with_llm(
    current_plan: BugPlan,
    refinement_instruction: str,
    manifest_repos: list[Any] | None = None,
    cloud_log: str | None = None,
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
    stream: bool = True,
    agent: Any = None,
    continue_session: bool | None = None,
) -> BugPlan:
    """Refina iterativamente o plano de bug com base nas orientações do usuário.

    Args:
        current_plan: Especificação atual do defeito.
        refinement_instruction: Instruções ou detalhes adicionais do usuário.
        manifest_repos: Lista opcional de repositórios conhecidos.
        cloud_log: Evidência opcional de log coletada do Cloud Logging.
        base_url: URL base opcional da API OpenAI.
        api_key: Chave opcional da API.
        model_name: Modelo LLM opcional.
        stream: Habilita streaming dos tokens no terminal.
        agent: Instância opcional de DetectedAgent para execução via CLI.
        continue_session: Se True, retoma a sessão. Padrão None (ativado).

    Returns:
        Nova instância de BugPlan com os refinamentos aplicados.
    """
    resolved_continue = bool(continue_session) if continue_session is not None else True
    repos_context = manifest_repos or []
    current_markdown = compile_bug_issue_markdown(current_plan)

    system_instruction = (
        "You are a Software Architect and QA Engineer specialized in "
        "Spec-Driven Development (SDD) and Domain-Driven Design (DDD).\n"
        "Your mission is to refine an existing bug specification based on "
        "user feedback.\n\n"
        "MANDATORY INSTRUCTIONS:\n"
        "1. Review the current specification and user feedback.\n"
        "2. Enrich summary, expected behavior, reproduction steps, and business rules.\n"
        "3. Preserve the affected spoke if accurate, or adjust if requested.\n"
        "4. Respond STRICTLY in raw JSON format with keys:\n"
        "{\n"
        '  "title": "[Bug] Refined title",\n'
        '  "summary": "Detailed summary",\n'
        '  "observed_behavior": "Anomalous behavior",\n'
        '  "expected_behavior": "Expected business behavior",\n'
        '  "affected_spoke": "spoke-name",\n'
        '  "affected_capability": "DDD capability",\n'
        '  "runtime_contract": "Class.method",\n'
        '  "reproduction_steps": ["step 1", "step 2"],\n'
        '  "test_file_path": "tests/unit/test_example.py",\n'
        '  "test_function_name": "test_example",\n'
        '  "business_rule": "Formal rule",\n'
        '  "prompts": ["prompt/identifier"]\n'
        "}"
    )

    user_content = (
        f"Current Defect Specification:\n"
        f"```markdown\n{current_markdown}\n```\n\n"
        f"User Refinement Instructions:\n"
        f'"{refinement_instruction}"'
    )
    if cloud_log:
        user_content += (
            f"\n\nEvidence collected from Cloud Logging:\n```json\n{cloud_log}\n```\n"
        )

    plan_data = request_bug_plan_json(
        system_instruction=system_instruction,
        user_content=user_content,
        task_label="refinamento técnico do defeito",
        agent=agent,
        continue_session=resolved_continue,
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        stream=stream,
    )

    selected_log = cloud_log or current_plan.selected_cloud_log

    if not plan_data:
        return BugPlan(
            title=current_plan.title,
            summary=f"{current_plan.summary} (Refinado: {refinement_instruction})",
            observed_behavior=current_plan.observed_behavior,
            expected_behavior=current_plan.expected_behavior,
            affected_spoke=current_plan.affected_spoke,
            affected_capability=current_plan.affected_capability,
            runtime_contract=current_plan.runtime_contract,
            reproduction_steps=current_plan.reproduction_steps,
            test_file_path=current_plan.test_file_path,
            test_function_name=current_plan.test_function_name,
            business_rule=current_plan.business_rule,
            selected_cloud_log=selected_log,
            intake_prompt=f"{current_plan.intake_prompt} | {refinement_instruction}",
            issue_id=current_plan.issue_id,
            prompts=list(current_plan.prompts),
        )

    refined_plan = build_refined_bug_plan_from_dict(
        plan_data=plan_data,
        current_plan=current_plan,
        refinement_instruction=refinement_instruction,
        repos_context=repos_context,
        selected_log=selected_log,
    )
    return enrich_bug_plan_topology(refined_plan, workspace_root=Path("."))


def build_refined_bug_plan_from_dict(
    plan_data: dict[str, Any],
    current_plan: BugPlan,
    refinement_instruction: str,
    repos_context: list[Any],
    selected_log: str | None,
) -> BugPlan:
    """Constrói um `BugPlan` refinado mesclando campos ausentes do plano atual."""
    raw_spoke = plan_data.get("affected_spoke") or current_plan.affected_spoke
    resolved_spoke = resolve_most_probable_spoke(raw_spoke, repos_context)
    if resolved_spoke == "unknown":
        resolved_spoke = current_plan.affected_spoke

    refined_prompts: list[str] = [
        str(item) for item in (plan_data.get("prompts") or list(current_plan.prompts))
    ]
    return BugPlan(
        title=plan_data.get("title") or current_plan.title,
        summary=plan_data.get("summary") or current_plan.summary,
        observed_behavior=(
            plan_data.get("observed_behavior") or current_plan.observed_behavior
        ),
        expected_behavior=(
            plan_data.get("expected_behavior") or current_plan.expected_behavior
        ),
        affected_spoke=resolved_spoke,
        affected_capability=(
            plan_data.get("affected_capability") or current_plan.affected_capability
        ),
        runtime_contract=(
            plan_data.get("runtime_contract") or current_plan.runtime_contract
        ),
        reproduction_steps=(
            plan_data.get("reproduction_steps") or current_plan.reproduction_steps
        ),
        test_file_path=(plan_data.get("test_file_path") or current_plan.test_file_path),
        test_function_name=(
            plan_data.get("test_function_name") or current_plan.test_function_name
        ),
        business_rule=(plan_data.get("business_rule") or current_plan.business_rule),
        selected_cloud_log=selected_log,
        intake_prompt=(
            f"{current_plan.intake_prompt} | Refinamento: {refinement_instruction}"
        ),
        issue_id=current_plan.issue_id,
        prompts=refined_prompts,
    )


def resolve_github_repo_for_spoke(
    spoke_name: str,
    manifest_repos: list[Any] | None = None,
    default_org: str = "",
) -> str:
    """Resolve o repositório remoto no formato org/repo para o spoke informado.

    Args:
        spoke_name: Nome do spoke ou repositório.
        manifest_repos: Metadados dos repositórios conhecidos no manifest.yaml.
        default_org: Organização padrão no GitHub (fallback: config ativa).

    Returns:
        String no formato 'org/repo' quando houver org resolvida.
    """
    if not isinstance(spoke_name, str):
        return ""
    clean = re.sub(r"\s*\(.*?\)", "", spoke_name).strip()
    if "/" in clean:
        return clean

    for r in manifest_repos or []:
        if isinstance(r, dict) and r.get("name") == clean and r.get("repo"):
            return r["repo"]

    org = default_org or get_active_config().spec_hub.github_org
    if clean and clean != "unknown" and org:
        return f"{org}/{clean}"
    return clean


def create_github_bug_issue(
    plan: BugPlan,
    markdown_body: str,
    target_repo: str | None = None,
    ready: bool = False,
) -> tuple[int | None, str | None]:
    """Cria uma Issue formal no GitHub contendo o plano do defeito e labels canônicas.

    Args:
        plan: Instância do BugPlan com a especificação do defeito.
        markdown_body: Conteúdo formatado da Issue em Markdown.
        target_repo: Identificador 'org/repo' ou None.
        ready: If True, anexa a label 'bug:ready', senão apenas 'bug:planned'.

    Returns:
        Tupla `(issue_number, issue_url)` ou `(None, None)` em caso de falha.
    """
    labels = ["bug:planned"]
    if ready:
        labels.append("bug:ready")

    cmd = [
        "gh",
        "issue",
        "create",
        "--title",
        plan.title,
        "--body",
        markdown_body,
    ]
    for lbl in labels:
        cmd.extend(["--label", lbl])

    if target_repo and target_repo != "unknown":
        cmd.extend(["--repo", target_repo])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 and labels:
        fallback_cmd = [
            "gh",
            "issue",
            "create",
            "--title",
            plan.title,
            "--body",
            markdown_body,
        ]
        if target_repo and target_repo != "unknown":
            fallback_cmd.extend(["--repo", target_repo])
        proc = subprocess.run(fallback_cmd, capture_output=True, text=True, check=False)

    if proc.returncode != 0:
        return None, None

    created_url = proc.stdout.strip()
    match = re.search(r"/issues/(\d+)", created_url)
    created_num = int(match.group(1)) if match else None
    if created_num is not None:
        plan.issue_id = created_num
    return created_num, created_url


def update_github_bug_issue(
    issue_id: int | str,
    plan: BugPlan,
    markdown_body: str,
    target_repo: str | None = None,
) -> bool:
    """Atualiza o título e o corpo de uma Issue existente no GitHub.

    Args:
        issue_id: Identificador numérico da Issue.
        plan: Instância do BugPlan com os dados atualizados.
        markdown_body: Novo corpo em Markdown da Issue.
        target_repo: Identificador 'org/repo' opcional.

    Returns:
        True se a atualização foi bem-sucedida, senão False.
    """
    clean_id = str(issue_id).lstrip("#")
    cmd = [
        "gh",
        "issue",
        "edit",
        clean_id,
        "--title",
        plan.title,
        "--body",
        markdown_body,
    ]
    if target_repo and target_repo != "unknown":
        cmd.extend(["--repo", target_repo])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc.returncode == 0


class StateBackendUnavailableError(RuntimeError):
    """Erro lançado quando Redis ou Elasticsearch obrigatórios estão inacessíveis."""


def resolve_redis_endpoint() -> tuple[str, int]:
    """Resolve host e porta do Redis a partir do ambiente e da config ativa.

    Returns:
        Tupla `(host, port)` do Redis central do harness.
    """
    cfg = get_active_config()
    host = (
        os.environ.get("HARNESS_REDIS_HOST", "")
        or cfg.redis.internal_host
        or cfg.redis.external_host
        or "127.0.0.1"
    )
    port = int(
        os.environ.get("HARNESS_REDIS_PORT", "0")
        or cfg.redis.internal_port
        or cfg.redis.external_port
        or 6379
    )
    return host, port


def resolve_elasticsearch_base_url() -> str:
    """Resolve a URL base do Elasticsearch a partir do ambiente e da config.

    Returns:
        URL base sem barra final, ou string vazia se não configurada.
    """
    cfg = get_active_config()
    return (
        os.environ.get("ES_URL", "").rstrip("/")
        or cfg.elasticsearch.external_url.rstrip("/")
        or cfg.elasticsearch.internal_url.rstrip("/")
    )


def check_redis_reachable() -> str | None:
    """Testa o Redis com `PING`.

    Returns:
        None se acessível; caso contrário, descrição da falha.
    """
    host, port = resolve_redis_endpoint()
    try:
        client = redis.Redis(host=host, port=port, socket_timeout=3)
        client.ping()
    except Exception as exc:  # noqa: BLE001
        return f"Redis indisponível em {host}:{port} ({exc})"
    return None


def check_elasticsearch_reachable() -> str | None:
    """Testa o Elasticsearch com uma requisição GET na URL base.

    Returns:
        None se acessível; caso contrário, descrição da falha.
    """
    base_es = resolve_elasticsearch_base_url()
    if not base_es:
        return "Elasticsearch não configurado (ES_URL ausente)"
    req = urllib.request.Request(base_es)
    es_token = os.environ.get("ES_TOKEN", "").strip()
    if es_token:
        req.add_header("Authorization", f"Bearer {es_token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                return None
            return f"Elasticsearch respondeu HTTP {resp.status} em {base_es}"
    except Exception as exc:  # noqa: BLE001
        return f"Elasticsearch indisponível em {base_es} ({exc})"


def ensure_state_backends_available() -> None:
    """Exige que Redis e Elasticsearch estejam acessíveis antes do bug flow.

    Raises:
        StateBackendUnavailableError: Se qualquer backend estiver inacessível,
            listando todos os que falharam.
    """
    failures = [
        failure
        for failure in (check_redis_reachable(), check_elasticsearch_reachable())
        if failure
    ]
    if failures:
        raise StateBackendUnavailableError("; ".join(failures))


def record_bug_state_in_redis(
    plan: BugPlan,
    stage: str,
    pr_number: int | None = None,
    pr_url: str | None = None,
    max_retries: int = 3,
    ecosystem: str = "",
) -> bool:
    """Registra ou atualiza o estado transacional do defeito no Redis central.

    Args:
        plan: Instância do BugPlan com os dados formais do defeito.
        stage: Estado atual da máquina de estados (ex: REPRODUCING, REPRODUCED,
            FIXING, RESOLVED, CLOSED).
        pr_number: Número opcional do Pull Request associado à correção.
        pr_url: URL opcional do Pull Request no GitHub.
        max_retries: Quantidade máxima de tentativas em caso de erro de conexão.
        ecosystem: Namespace opcional do spec-hub (`bug:<ecosystem>:<spoke>:<issue>`).

    Returns:
        True se o registro foi salvo com sucesso no Redis, False caso contrário.
    """

    host, port = resolve_redis_endpoint()

    issue_ref = str(plan.issue_id) if plan.issue_id else "unassigned"
    key = redis_bug_key(ecosystem, plan.affected_spoke, issue_ref)
    now_str = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    payload = {
        "issue_id": plan.issue_id,
        "spoke": plan.affected_spoke,
        "capability": plan.affected_capability,
        "runtime_contract": plan.runtime_contract,
        "title": plan.title,
        "stage": stage,
        "test_file_path": plan.test_file_path,
        "test_function_name": plan.test_function_name,
        "business_rule": plan.business_rule,
        "linked_spec": plan.linked_spec,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "updated_at": now_str,
    }

    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            client = redis.Redis(
                host=host, port=port, decode_responses=True, socket_timeout=3
            )
            client.set(key, json.dumps(payload))
            if stage == "CLOSED":
                client.srem("bugs:active", key)
                client.sadd("bugs:archived", key)
            else:
                client.sadd("bugs:active", key)
            return True
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < max_retries:
                time.sleep(0.5 * attempt)

    print(
        f"[State Tracker] Aviso ao persistir bug no Redis após "
        f"{max_retries} tentativas: {last_exc}",
        file=sys.stderr,
    )
    return False


def send_bug_telemetry_to_es(
    plan: BugPlan,
    stage: str,
    pr_number: int | None = None,
    pr_url: str | None = None,
    test_passed: bool = True,
    agent_id: str | None = None,
    execution_duration_sec: float | None = None,
    bug_classification: str = "",
    escape_stage: str = "",
    ishikawa_axis: str = "",
    root_cause_category: str = "",
    proposed_prevention: str = "",
) -> bool:
    """Envia payload de telemetria do ciclo de bugfix para o cluster Elasticsearch.

    Args:
        plan: Instância do BugPlan com a especificação do defeito.
        stage: Fase concluída no ciclo (ex: REPRODUCED, RESOLVED, CLOSED).
        pr_number: Número do Pull Request se aberto.
        pr_url: URL do Pull Request no GitHub se aberto.
        test_passed: Indica se a asserção do teste atendeu à fase.
        agent_id: Identificador opcional do agente executor da tarefa.
        execution_duration_sec: Tempo de execução decorrido em segundos.
        bug_classification: Classificação formal (`type_a_violation` | `type_b_spec_gap`).
        escape_stage: Barreira que falhou na análise RCA.
        ishikawa_axis: Eixo principal do Diagrama de Ishikawa.
        root_cause_category: Categoria resumida da causa raiz.
        proposed_prevention: Ação preventiva recomendada para o learner.

    Returns:
        True se a telemetria foi enviada com sucesso, False caso contrário.
    """
    cfg = get_active_config()
    base_es = (
        os.environ.get("ES_URL", "").rstrip("/")
        or cfg.elasticsearch.external_url.rstrip("/")
        or cfg.elasticsearch.internal_url.rstrip("/")
    )
    es_idx = os.environ.get("ES_INDEX", "") or "harness-sensor-telemetry"
    if not base_es:
        return False

    resolved_url = f"{base_es}/{es_idx}/_doc"
    headers = {"Content-Type": "application/json"}
    es_token = os.environ.get("ES_TOKEN", "").strip()
    if es_token:
        headers["Authorization"] = f"Bearer {es_token}"

    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "@timestamp": now,
        "event_type": "bug_lifecycle",
        "issue_id": plan.issue_id,
        "spoke": plan.affected_spoke,
        "capability": plan.affected_capability,
        "runtime_contract": plan.runtime_contract,
        "title": plan.title,
        "stage": stage,
        "test_file_path": plan.test_file_path,
        "test_function_name": plan.test_function_name,
        "business_rule": plan.business_rule,
        "linked_spec": plan.linked_spec,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "test_passed": test_passed,
        "agent_id": agent_id,
        "runtime": agent_id or "default",
        "execution_duration_sec": execution_duration_sec,
        "bug_classification": bug_classification,
        "escape_stage": escape_stage,
        "ishikawa_axis": ishikawa_axis,
        "root_cause_category": root_cause_category,
        "proposed_prevention": proposed_prevention,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        resolved_url,
        data=data,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            return resp.status in (200, 201)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[Telemetry] Aviso ao despachar telemetria para o Elasticsearch: {exc}",
            file=sys.stderr,
        )
        return False


def update_github_issue_status_label(
    plan: BugPlan,
    new_status: str,
    remove_status: str | None = None,
    target_repo: str | None = None,
) -> bool:
    """Atualiza as labels de status da Issue do defeito no GitHub.

    Args:
        plan: Instância do BugPlan associado à Issue.
        new_status: Novo rótulo de status (ex: reproducing, reproduced,
            fixing, resolved).
        remove_status: Rótulo anterior a ser removido (opcional).
        target_repo: Repositório GitHub de destino opcional (owner/repo).

    Returns:
        True se a atualização foi executada com sucesso, False caso contrário.
    """

    if not plan.issue_id:
        return False

    repo = target_repo or resolve_github_repo_for_spoke(plan.affected_spoke)
    cmd = [
        "gh",
        "issue",
        "edit",
        str(plan.issue_id),
        "--add-label",
        normalize_bug_label(new_status),
    ]
    if repo and repo != "unknown":
        cmd.extend(["--repo", repo])
    if remove_status:
        cmd.extend(["--remove-label", normalize_bug_label(remove_status)])

    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return res.returncode == 0


def ensure_pr_links_issue(
    repo_dir: Path,
    pr_number: int | None,
    pr_body: str,
    issue_id: int | str | None,
) -> bool:
    """Garante que o corpo do PR referencie a issue com `Fixes #N`.

    O workflow `bug-post-merge` identifica a issue exclusivamente pelo corpo do
    PR (ou pelo nome da branch). PRs abertos previamente pelo agente de IA podem
    não conter a referência, o que impede o fechamento transacional.

    Args:
        repo_dir: Diretório do repositório local do spoke.
        pr_number: Número do Pull Request existente.
        pr_body: Corpo atual do Pull Request.
        issue_id: Número da issue associada ao defeito.

    Returns:
        True se o corpo foi atualizado com a referência, False se nada mudou.
    """
    if not issue_id or pr_number is None:
        return False
    closing_ref = re.compile(
        rf"(fixes|closes|resolves)\s+#{issue_id}\b", flags=re.IGNORECASE
    )
    if closing_ref.search(pr_body):
        return False
    new_body = f"{pr_body.rstrip()}\n\nFixes #{issue_id}\n"
    edit_proc = subprocess.run(
        ["gh", "pr", "edit", str(pr_number), "--body", new_body],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return edit_proc.returncode == 0


def build_bug_pr_body(plan: BugPlan) -> str:
    """Monta o corpo Markdown padronizado para PR de correção de bug."""
    body_lines = [
        "## 🛠️ Correção Automatizada de Bugfix (TDD Fail-First)\n",
        f"- **Defeito:** {plan.title}",
        f"- **Spoke Alvo:** `{plan.affected_spoke}`",
        f"- **Capacidade DDD:** `{plan.affected_capability}`",
        f"- **Teste TDD:** `{plan.test_file_path}` (`{plan.test_function_name}`)",
        f"- **Regra de Negócio:** `{plan.business_rule}`\n",
        "### 🧪 Ciclo de Validação",
        "- **Fase Red:** Teste de reprodução comprovado e documentado.",
        "- **Fase Green:** Teste unitário e sensores aprovados com sucesso.\n",
    ]
    if plan.issue_id:
        body_lines.append(f"Fixes #{plan.issue_id}\n")
    return "\n".join(body_lines)


def commit_pending_bug_changes(repo_dir: Path, plan: BugPlan) -> None:
    """Adiciona e comita alterações pendentes do fix no repositório spoke."""
    status_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if not status_proc.stdout.strip():
        return
    subprocess.run(
        ["git", "add", "-A"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    issue_suffix = f" (fixes #{plan.issue_id})" if plan.issue_id else ""
    commit_msg = f"fix({plan.affected_spoke}): {plan.title}{issue_suffix}"
    subprocess.run(
        ["git", "commit", "-m", commit_msg],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )


def resolve_bug_branch_name(plan: BugPlan) -> str:
    """Resolve o nome canônico da branch de bug (inclui `-w{W}-` quando multi-onda)."""
    slug = re.sub(r"[^a-z0-9\-]+", "-", plan.title.lower()).strip("-")[:30]
    issue_tag = f"issue-{plan.issue_id}" if plan.issue_id else "repro"
    if plan.wave > 1 or plan.depends_on:
        return f"agent/bug-{issue_tag}-w{plan.wave}-{slug}"
    return f"agent/bug-{issue_tag}-{slug}"


def publish_bug_pr(
    repo_dir: Path,
    plan: BugPlan,
) -> tuple[int | None, str | None, str]:
    """Prepara a branch, comita alterações pendentes e abre ou obtém o Pull Request.

    Args:
        repo_dir: Diretório do repositório local do spoke.
        plan: Instância do BugPlan com a especificação do defeito.

    Returns:
        Tupla contendo `(pr_number, pr_url, status_message)`.
    """
    branch_proc = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    current_branch = branch_proc.stdout.strip()

    if not current_branch or current_branch == "main":
        current_branch = resolve_bug_branch_name(plan)
        subprocess.run(
            ["git", "checkout", "-b", current_branch],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=False,
        )

    commit_pending_bug_changes(repo_dir, plan)

    push_proc = subprocess.run(
        ["git", "push", "-u", "origin", current_branch],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if push_proc.returncode != 0:
        err = push_proc.stderr.strip()
        return None, None, f"Falha no push da branch {current_branch}: {err}"

    pr_view_proc = subprocess.run(
        ["gh", "pr", "view", "--json", "number,url,body"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if pr_view_proc.returncode == 0 and pr_view_proc.stdout.strip():
        try:
            view_data = json.loads(pr_view_proc.stdout.strip())
            pr_num = view_data.get("number")
            pr_url = view_data.get("url")
            ensure_pr_links_issue(
                repo_dir=repo_dir,
                pr_number=pr_num,
                pr_body=view_data.get("body") or "",
                issue_id=plan.issue_id,
            )
            return (
                pr_num,
                pr_url,
                f"Pull Request #{pr_num} já ativo para a branch {current_branch}.",
            )
        except json.JSONDecodeError:
            pass

    pr_title = f"fix({plan.affected_spoke}): {plan.title}"
    create_proc = subprocess.run(
        ["gh", "pr", "create", "--title", pr_title, "--body", build_bug_pr_body(plan)],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if create_proc.returncode != 0:
        err = create_proc.stderr.strip()
        return None, None, f"Falha ao abrir Pull Request via GitHub CLI: {err}"

    out_url = create_proc.stdout.strip()
    match_num = re.search(r"/pull/(\d+)", out_url)
    num = int(match_num.group(1)) if match_num else None
    return num, out_url, "Pull Request criado com sucesso."


def merge_bug_pr_and_close_issue(
    repo_dir: Path,
    plan: BugPlan,
    pr_number: int,
) -> tuple[bool, str]:
    """Aprova e mescla o Pull Request e encerra transacionalmente a Issue vinculada.

    Args:
        repo_dir: Diretório do spoke onde o PR reside.
        plan: Instância do BugPlan associado.
        pr_number: Número do Pull Request no GitHub.

    Returns:
        Tupla contendo `(success, message)`.
    """
    merge_proc = subprocess.run(
        ["gh", "pr", "merge", str(pr_number), "--merge", "--auto"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if merge_proc.returncode != 0:
        merge_proc = subprocess.run(
            ["gh", "pr", "merge", str(pr_number), "--merge"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    if merge_proc.returncode != 0:
        err = merge_proc.stderr.strip()
        return False, f"Falha ao mesclar PR #{pr_number}: {err}"

    if plan.issue_id:
        close_comment = (
            f"Defeito formalmente resolvido e validado via ciclo TDD pelo "
            f"Pull Request #{pr_number} (Aprovado no Gate 3)."
        )
        repo = resolve_github_repo_for_spoke(plan.affected_spoke)
        cmd_close = [
            "gh",
            "issue",
            "close",
            str(plan.issue_id),
            "--comment",
            close_comment,
        ]
        if repo and repo != "unknown":
            cmd_close.extend(["--repo", repo])
        subprocess.run(cmd_close, capture_output=True, text=True, check=False)

    record_bug_state_in_redis(plan=plan, stage="CLOSED", pr_number=pr_number)
    send_bug_telemetry_to_es(plan=plan, stage="CLOSED", pr_number=pr_number)
    return (
        True,
        f"Pull Request #{pr_number} mesclado e Issue #{plan.issue_id} encerrada.",
    )


class BugGateBlockedError(ValueError):
    """Exceção disparada quando um bug viola o bloqueio anti-drift ou Gate 2."""


def validate_bug_proposal_gate(
    bug_path: Path,
    repo_dir: Path,
    capabilities: list[CapabilityNode],
) -> tuple[bool, str]:
    """Valida trava de Gate 2 (Tipo B) e bloqueio anti-drift (Tipo A → Tipo B)."""
    proposal = load_change_proposal(bug_path)
    if proposal.bug_classification == BugClassification.TYPE_B_SPEC_GAP:
        if proposal.status.upper() not in {"APPROVED", "IN_PROGRESS", "CONSOLIDATED"}:
            return (
                False,
                (
                    f"Bug {proposal.change_id} (type_b_spec_gap) requer aprovação humana "
                    "no Gate 2 antes de iniciar ou concluir o fix."
                ),
            )
        return True, "OK"

    if proposal.bug_classification == BugClassification.TYPE_A_VIOLATION:
        drift = check_spec_code_drift(repo_dir, capabilities, active_change=None)
        if drift.contract_drifts:
            details = "; ".join(drift.contract_drifts)
            return (
                False,
                (
                    f"Bloqueio anti-drift para {proposal.change_id}: contrato público "
                    f"alterado durante fix Tipo A ({details}). Promova para "
                    "type_b_spec_gap com aprovação no Gate 2."
                ),
            )
    return True, "OK"


def append_regression_scenario_to_req(
    req_file: Path,
    change_id: str,
    scenario_text: str,
) -> bool:
    """Acrescenta um cenário de regressão ao `REQ-*.md` sem apagar histórico."""
    if not scenario_text.strip() or not req_file.is_file():
        return False
    frontmatter, body = extract_yaml_frontmatter(req_file.read_text(encoding="utf-8"))
    if not frontmatter:
        return False
    entry = f"- **{change_id}:** {scenario_text.strip()}"
    if entry in body:
        return False
    if "## Cenários de Regressão" in body:
        updated_body = f"{body.rstrip()}\n{entry}\n"
    else:
        updated_body = f"{body.rstrip()}\n\n## Cenários de Regressão\n\n{entry}\n"
    req_file.write_text(
        render_markdown_with_frontmatter(frontmatter, updated_body),
        encoding="utf-8",
    )
    return True


def collect_bug_req_ids(bug_path: Path) -> list[str]:
    """Coleta lista deduplicada de `REQ-IDs` vinculados ao Change Proposal do bug."""
    proposal = load_change_proposal(bug_path)
    req_ids: list[str] = []
    for affected in proposal.affected_capabilities:
        for req in affected.requirements:
            cleaned = strip_wikilink(req)
            if cleaned and cleaned not in req_ids:
                req_ids.append(cleaned)
    return req_ids


def persist_bug_rca_and_freeze_waves(
    bug_path: Path,
    escape_stage: EscapeStage,
    ishikawa_axis: str,
    root_cause_category: str,
    proposed_prevention: str,
) -> None:
    """Grava metadados RCA no frontmatter do bug e congela ondas pendentes."""
    frontmatter, body = extract_yaml_frontmatter(bug_path.read_text(encoding="utf-8"))
    frontmatter["escape_stage"] = escape_stage.value
    frontmatter["ishikawa_axis"] = ishikawa_axis
    frontmatter["root_cause_category"] = root_cause_category
    frontmatter["proposed_prevention"] = proposed_prevention
    frontmatter["finished_at"] = datetime.now(UTC).isoformat()
    waves_raw = frontmatter.get("execution_waves", [])
    if isinstance(waves_raw, list):
        for wave in waves_raw:
            if (
                isinstance(wave, dict)
                and str(wave.get("status", "")).upper() not in COMPLETED_WAVE_STATES
            ):
                wave["status"] = "FROZEN"
        frontmatter["execution_waves"] = waves_raw
    bug_path.write_text(
        render_markdown_with_frontmatter(frontmatter, body),
        encoding="utf-8",
    )


def promote_bug_prompts_atomically(
    proposal_prompts: list[str],
    extra_prompts: list[str] | None,
    change_id: str,
) -> tuple[list[str], list[str]]:
    """Promove prompts declarados no Langfuse de forma atômica."""
    active_prompts: list[str] = list(
        dict.fromkeys([*proposal_prompts, *(extra_prompts or [])])
    )
    if not active_prompts:
        return active_prompts, []

    promo_outcome = prompt_promotion.promote_prompts_to_production(active_prompts)
    if promo_outcome.blocked:
        details = "; ".join(promo_outcome.errors) or "erro na promoção atômica"
        raise BugGateBlockedError(
            f"Promoção atômica de prompts no Langfuse bloqueou fechamento de "
            f"{change_id}: {details}"
        )
    return active_prompts, list(promo_outcome.promoted)


def emit_bug_finish_es_telemetry(
    change_id: str,
    primary_capability: str,
    origin_spoke: str,
    issue_id: int | None,
    pr_number: int | None,
    bug_classification: str,
    escape_stage: EscapeStage,
    ishikawa_axis: str,
    root_cause_category: str,
    proposed_prevention: str,
    active_prompts: list[str],
) -> None:
    """Despacha telemetria estruturada do fechamento do bug ao Elasticsearch."""
    es_plan = BugPlan(
        title=change_id,
        summary=proposed_prevention,
        observed_behavior="",
        expected_behavior="",
        affected_spoke=origin_spoke,
        affected_capability=primary_capability,
        runtime_contract="",
        issue_id=issue_id,
        linked_spec=change_id,
        prompts=active_prompts,
    )
    send_bug_telemetry_to_es(
        plan=es_plan,
        stage="CLOSED",
        pr_number=pr_number,
        bug_classification=bug_classification,
        escape_stage=escape_stage.value,
        ishikawa_axis=ishikawa_axis,
        root_cause_category=root_cause_category,
        proposed_prevention=proposed_prevention,
    )


def handle_multi_wave_bug_completion(
    bug_path: Path,
    spec_hub_dir: Path,
    wave_number: int,
    escape_stage: EscapeStage,
    ishikawa_axis: str,
    root_cause_category: str,
    proposed_prevention: str,
) -> tuple[dict[str, Any] | None, list[Path]]:
    """Avança onda em bugs multi-onda preservando FROZEN em ondas intermediárias."""
    outcome = record_wave_completion(bug_path, wave_number, spec_hub_dir)
    if not outcome.consolidated:
        return (
            {
                "consolidated": False,
                "should_close_origin_issue": False,
                "wave": wave_number,
                "wave_status": outcome.wave_status,
                "lifecycle_event": outcome.lifecycle_event,
                "archived_path": None,
                "updated_paths": [str(path) for path in outcome.updated_paths],
                "prompts_promoted": [],
                "telemetry_event": None,
            },
            [],
        )
    archived_candidate = spec_hub_dir / "changes" / "archive" / bug_path.name
    rca_target = archived_candidate if archived_candidate.is_file() else bug_path
    persist_bug_rca_and_freeze_waves(
        bug_path=rca_target,
        escape_stage=escape_stage,
        ishikawa_axis=ishikawa_axis,
        root_cause_category=root_cause_category,
        proposed_prevention=proposed_prevention,
    )
    return None, list(outcome.updated_paths)


def apply_bug_regression_scenario(
    spec_hub_dir: Path,
    primary_capability: str,
    change_id: str,
    req_ids: list[str],
    regression_scenario: str,
) -> None:
    """Acrescenta cenário de regressão aos REQs vinculados em bugs Tipo A."""
    cap_dir = spec_hub_dir / "capabilities" / primary_capability
    for req_id in req_ids:
        append_regression_scenario_to_req(
            cap_dir / f"{req_id}.md",
            change_id,
            regression_scenario,
        )


def validate_bug_finish_gates(
    bug_path: Path,
    spec_hub_dir: Path,
    repo_dir: Path,
) -> list[str]:
    """Valida gates anti-drift, Gate 2 e rastreabilidade antes de finalizar bug."""
    capabilities = [cap for cap, _ in load_all_capability_nodes(spec_hub_dir)]
    allowed, reason = validate_bug_proposal_gate(bug_path, repo_dir, capabilities)
    if not allowed:
        raise BugGateBlockedError(reason)

    req_ids = collect_bug_req_ids(bug_path)
    if not req_ids:
        return req_ids
    trace_report = check_traceability(req_ids, repo_dir)
    if not trace_report.passed:
        raise BugGateBlockedError(
            "Traceability Gate reprovado ao finalizar bug: "
            f"faltam testes @pytest.mark.spec para {', '.join(trace_report.missing_reqs)}."
        )
    return req_ids


def ensure_multi_wave_finish_order(
    proposal: Any,
    bug_path: Path,
    wave_number: int | None,
) -> None:
    """Bloqueia fechamento sem `wave_number` quando houver ondas pendentes."""
    if len(proposal.execution_waves) <= 1 or wave_number is not None:
        return
    pending_deps = collect_unsatisfied_wave_dependencies(proposal.execution_waves)
    if pending_deps:
        raise ValueError(
            f"Fechamento recusado para {bug_path.name}: bug multi-onda exige "
            "`wave_number` explícito enquanto houver predecessores não "
            f"congelados {pending_deps} (ordem topológica do DAG composto)."
        )


def finish_bug_proposal(
    bug_path: Path,
    spec_hub_dir: Path,
    repo_dir: Path,
    escape_stage: EscapeStage,
    ishikawa_axis: str,
    root_cause_category: str,
    proposed_prevention: str,
    regression_scenario: str = "",
    issue_id: int | None = None,
    telemetry_sink: Callable[[dict[str, Any]], None] | None = None,
    wave_number: int | None = None,
    prompts: list[str] | None = None,
    promote_prompts: bool = True,
    emit_es_telemetry: bool = True,
    pr_number: int | None = None,
) -> dict[str, Any]:
    """Finaliza um `BUG-XXX.md` com proteção multi-onda, Langfuse, consolidação e ES.

    Args:
        bug_path: Caminho do arquivo `changes/active/BUG-XXX-*.md`.
        spec_hub_dir: Raiz do `<project>-spec-hub`.
        repo_dir: Raiz do repositório onde o fix foi implementado.
        escape_stage: Barreira que falhou na análise RCA.
        ishikawa_axis: Eixo principal do Diagrama de Ishikawa.
        root_cause_category: Categoria resumida da causa raiz.
        proposed_prevention: Ação preventiva recomendada para o learner.
        regression_scenario: Cenário Gherkin de regressão (Tipo A).
        issue_id: Número opcional da Issue vinculada.
        telemetry_sink: Callback opcional para receber o evento estruturado.
        wave_number: Número da onda concluída em bugs multi-onda.
        prompts: Lista explícita de prompts a promover (somada a `proposal.prompts`).
        promote_prompts: Promove prompts declarados no Langfuse na onda final.
        emit_es_telemetry: Envia evento estruturado ao Elasticsearch na onda final.
        pr_number: Número opcional do Pull Request mesclado.

    Returns:
        Dicionário com `consolidated`, `should_close_origin_issue`, `archived_path`,
        `updated_paths`, `prompts_promoted` e `telemetry_event`.

    Raises:
        BugGateBlockedError: Se anti-drift, Gate 2, rastreabilidade ou Langfuse falharem.
        ValueError: Se o fechamento multi-onda ocorrer fora da ordem topológica do
            DAG composto (predecessores ainda não congelados).
    """
    req_ids = validate_bug_finish_gates(bug_path, spec_hub_dir, repo_dir)

    proposal = load_change_proposal(bug_path)
    ensure_multi_wave_finish_order(proposal, bug_path, wave_number)
    if (
        proposal.bug_classification == BugClassification.TYPE_A_VIOLATION
        and regression_scenario.strip()
    ):
        apply_bug_regression_scenario(
            spec_hub_dir,
            proposal.primary_capability,
            proposal.change_id,
            req_ids,
            regression_scenario,
        )

    final_updated_paths: list[Path] = []
    if wave_number is not None and len(proposal.execution_waves) > 1:
        intermediate, final_updated_paths = handle_multi_wave_bug_completion(
            bug_path,
            spec_hub_dir,
            wave_number,
            escape_stage,
            ishikawa_axis,
            root_cause_category,
            proposed_prevention,
        )
        if intermediate is not None:
            return intermediate

    active_prompts: list[str] = list(
        dict.fromkeys([*proposal.prompts, *(prompts or [])])
    )
    promoted_prompts: list[str] = []
    if promote_prompts:
        active_prompts, promoted_prompts = promote_bug_prompts_atomically(
            proposal.prompts, prompts, proposal.change_id
        )

    if not final_updated_paths:
        persist_bug_rca_and_freeze_waves(
            bug_path=bug_path,
            escape_stage=escape_stage,
            ishikawa_axis=ishikawa_axis,
            root_cause_category=root_cause_category,
            proposed_prevention=proposed_prevention,
        )
        final_updated_paths = consolidate_change_proposal(bug_path, spec_hub_dir)

    classification_value = (
        proposal.bug_classification.value if proposal.bug_classification else ""
    )
    telemetry_event: dict[str, Any] = {
        "event_type": "bug_finished",
        "change_id": proposal.change_id,
        "issue_id": issue_id,
        "pr_number": pr_number,
        "primary_capability": proposal.primary_capability,
        "bug_classification": classification_value,
        "escape_stage": escape_stage.value,
        "ishikawa_axis": ishikawa_axis,
        "root_cause_category": root_cause_category,
        "proposed_prevention": proposed_prevention,
    }
    if emit_es_telemetry:
        emit_bug_finish_es_telemetry(
            change_id=proposal.change_id,
            primary_capability=proposal.primary_capability,
            origin_spoke=proposal.origin_spoke or repo_dir.name,
            issue_id=issue_id,
            pr_number=pr_number,
            bug_classification=classification_value,
            escape_stage=escape_stage,
            ishikawa_axis=ishikawa_axis,
            root_cause_category=root_cause_category,
            proposed_prevention=proposed_prevention,
            active_prompts=active_prompts,
        )
    if telemetry_sink is not None:
        telemetry_sink(telemetry_event)

    archived_path = spec_hub_dir / "changes" / "archive" / bug_path.name
    return {
        "consolidated": True,
        "should_close_origin_issue": True,
        "wave": wave_number,
        "wave_status": "CONSOLIDATED",
        "lifecycle_event": "CONSOLIDATED",
        "archived_path": str(archived_path),
        "updated_paths": [str(path) for path in final_updated_paths],
        "prompts_promoted": promoted_prompts,
        "telemetry_event": telemetry_event,
    }


def classify_bug_against_capability(
    symptom: str,
    stack_or_log: str,
    capabilities: list[CapabilityNode],
) -> tuple[str, list[str], BugClassification]:
    """Classifica um sintoma/stack de bug contra o catálogo de Living Capabilities."""
    return bug_classification.classify_bug_against_capability(
        symptom, stack_or_log, capabilities
    )
