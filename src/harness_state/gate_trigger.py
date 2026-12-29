"""Sincronização Redis, checagem de prontidão e disparo cross-repo de gates."""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable

import redis

from harness_state.client import parse_spec_reference, redis_spec_key

LOGGER = logging.getLogger(__name__)

__all__ = [
    "dispatch_cross_repo_gate",
    "is_spec_ready_for_gate",
    "resolve_default_flywheel_repo",
    "resolve_default_spec_hub_repo",
    "resolve_redis_host",
    "resolve_redis_port",
    "run_trigger_if_ready_cli",
    "sync_task_to_state_tracker",
    "trigger_gate_if_ready",
]


def resolve_redis_host(provided_host: str = "") -> str:
    """Resolve o host Redis considerando env vars e fallback local."""
    return (
        provided_host
        or os.environ.get("HARNESS_REDIS_HOST", "")
        or os.environ.get("REDIS_HOST", "")
        or "127.0.0.1"
    )

def resolve_redis_port(provided_port: int = 0) -> int:
    """Resolve a porta do Redis considerando env vars e fallback 6379."""
    if provided_port:
        return provided_port
    env_port = os.environ.get("HARNESS_REDIS_PORT") or os.environ.get("REDIS_PORT")
    if env_port:
        try:
            return int(env_port)
        except ValueError:
            LOGGER.warning("Porta de Redis inválida em env var: %s", env_port)
    return 6379

def resolve_default_spec_hub_repo(provided_repo: str = "") -> str:
    """Resolve o repositório padrão do spec-hub considerando env vars."""
    return (
        provided_repo
        or os.environ.get("HARNESS_SPEC_HUB_REPO", "")
        or os.environ.get("SPEC_HUB_REPO", "")
        or ""
    )

def resolve_default_flywheel_repo(provided_repo: str = "") -> str:
    """Resolve o repositório padrão do flywheel considerando env vars."""
    return (
        provided_repo
        or os.environ.get("HARNESS_FLYWHEEL_REPO", "")
        or os.environ.get("FLYWHEEL_REPO", "")
        or ""
    )

def sync_task_to_state_tracker(
    spec_id: str,
    task_id: str,
    status: str,
    pr_number: int | None = None,
    worker: str = "cross-repo-gate",
    ecosystem: str = "",
) -> None:
    """Atualiza o estado de uma subtarefa no State Tracker remoto.

    Args:
        spec_id: Identificador da especificação.
        task_id: Identificador da tarefa.
        status: Novo estado (ex: APPROVED, FAILED).
        pr_number: Número do PR associado.
        worker: Nome do worker responsável.
        ecosystem: Namespace do ecossistema (hub); com valor, a referência
            enviada ao CLI é `{ecosistema}/{spec_id}` (SPEC-005 C1).
    """
    harness_state_bin = shutil.which("harness")
    if harness_state_bin:
        reference = f"{ecosystem}/{spec_id}" if ecosystem else spec_id
        cmd = [
            harness_state_bin,
            "update",
            reference,
            task_id,
            status,
            "--worker",
            worker,
        ]
        if pr_number is not None:
            cmd.extend(["--pr", str(pr_number)])
        subprocess.run(cmd, capture_output=True, text=True, check=False)
        return

    # Fallback: persistencia direta no Redis
    host = resolve_redis_host()
    port = resolve_redis_port()
    try:
        client = redis.Redis(
            host=host, port=port, decode_responses=True, socket_timeout=5
        )
        ecosystem, parsed_id = parse_spec_reference(spec_id)
        key = redis_spec_key(ecosystem, parsed_id)
        raw_data = client.get(key)
        if raw_data:
            spec_data = json.loads(raw_data)
            tasks = spec_data.get("tasks", {})
            if task_id in tasks:
                tasks[task_id]["status"] = status
                tasks[task_id]["last_worker"] = worker
                if pr_number is not None:
                    tasks[task_id]["pr_number"] = pr_number
                client.set(key, json.dumps(spec_data))
    except (redis.RedisError, json.JSONDecodeError, OSError) as exc:
        LOGGER.debug("Erro ao persistir status no Redis: %s", exc)

def is_spec_ready_for_gate(
    spec_id: str,
    redis_host: str = "",
    redis_port: int = 0,
) -> bool:
    """Verifica se uma especificação está pronta para ser avaliada pelo Gate.

    Args:
        spec_id: Identificador da especificação (ex: SPEC-001).
        redis_host: Endereço do host Redis.
        redis_port: Porta do serviço Redis.

    Returns:
        True se a especificação estiver pronta ou for tarefa avulsa,
        False se houver tarefas ativas.
    """
    if not spec_id:
        return False

    host = resolve_redis_host(redis_host or "")
    port = resolve_redis_port(redis_port)
    try:
        client = redis.Redis(
            host=host,
            port=port,
            decode_responses=True,
            socket_timeout=3,
        )
        ecosystem, parsed_id = parse_spec_reference(spec_id)
        data = client.get(redis_spec_key(ecosystem, parsed_id))
        if data:
            spec_info = json.loads(data)
            status = spec_info.get("status", "")
            if status in ("READY", "APPROVED"):
                return True
            tasks = spec_info.get("tasks", {})
            if tasks:
                return all(
                    t.get("status") in ("READY", "APPROVED") for t in tasks.values()
                )
    except (redis.RedisError, json.JSONDecodeError, OSError) as exc:
        LOGGER.warning("[Gate] Aviso ao consultar Redis para prontidão: %s", exc)
        return True

    return True

def dispatch_cross_repo_gate(
    spec_id: str,
    hub_repo: str = "",
    flywheel_repo: str = "",
    token: str | None = None,
) -> bool:
    """Dispara o evento repository_dispatch para o Cross-Repo Harness Gate.

    Args:
        spec_id: Identificador da especificação a ser validada.
        hub_repo: Repositório central onde residem as especificações SDD.
        flywheel_repo: Repositório central do flywheel orchestrator.
        token: Token de autenticação GitHub (GH_TOKEN ou FLYWHEEL_DISPATCH_TOKEN).

    Returns:
        True se o dispatch foi submetido com êxito, False caso contrário.
    """
    target_hub = resolve_default_spec_hub_repo(hub_repo or "")
    target_flywheel = resolve_default_flywheel_repo(flywheel_repo or "")

    auth_token = (
        token
        or os.environ.get("FLYWHEEL_DISPATCH_TOKEN")
        or os.environ.get("GH_TOKEN")
        or os.environ.get("GITHUB_TOKEN")
    )
    env = os.environ.copy()
    if auth_token:
        env["GH_TOKEN"] = auth_token
        env["GITHUB_TOKEN"] = auth_token

    cmd = [
        "gh",
        "api",
        f"repos/{target_flywheel}/dispatches",
        "-f",
        "event_type=cross-repo-gate",
        "-f",
        f"client_payload[spec_id]={spec_id}",
        "-f",
        f"client_payload[spec_repo]={target_hub}",
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if res.returncode == 0:
        print(
            f"[Gate] 🚀 repository_dispatch 'cross-repo-gate' enviado para "
            f"{target_flywheel} (spec: {spec_id})."
        )
        return True

    err_msg = res.stderr.strip()
    print(
        f"[Gate] ⚠️ Falha ao enviar repository_dispatch ({res.returncode}): {err_msg}",
        file=sys.stderr,
    )
    return False

def trigger_gate_if_ready(
    spec_id: str,
    hub_repo: str = "",
    flywheel_repo: str = "",
    redis_host: str = "",
    redis_port: int = 0,
    token: str | None = None,
    readiness_checker: Callable[..., bool] | None = None,
    dispatcher: Callable[..., bool] | None = None,
) -> bool:
    """Verifica a prontidão da especificação e dispara o gate se pronta.

    Args:
        spec_id: Identificador da especificação.
        hub_repo: Repositório do spec hub.
        flywheel_repo: Repositório central do flywheel.
        redis_host: Host do servidor Redis.
        redis_port: Porta do servidor Redis.
        token: Token opcional de autenticação.

    Returns:
        True se o gate foi disparado, False caso ainda existam pendências.
    """
    if not (readiness_checker or is_spec_ready_for_gate)(spec_id, redis_host, redis_port):
        print(
            f"[Gate] Spec {spec_id} ainda possui tarefas em andamento. "
            "O Gate será acionado após a conclusão das demais."
        )
        return False

    return (dispatcher or dispatch_cross_repo_gate)(
        spec_id=spec_id,
        hub_repo=hub_repo,
        flywheel_repo=flywheel_repo,
        token=token,
    )

def run_trigger_if_ready_cli(
    args_list: list[str],
    default_hub: str,
    default_flywheel: str,
    trigger_fn: Callable[..., bool] | None = None,
) -> None:
    """Executa o subcomando `trigger-if-ready` da CLI do Gate.

    Args:
        args_list: Argumentos subsequentes a `trigger-if-ready`.
        default_hub: Repositório padrão do spec-hub.
        default_flywheel: Repositório padrão do flywheel.
    """
    parser = argparse.ArgumentParser(
        description="Verifica e dispara o Gate se a spec estiver pronta"
    )
    parser.add_argument("--spec-id", required=True, help="ID da especificação")
    parser.add_argument(
        "--hub-repo",
        default=default_hub,
        help="Repositório central do spec hub",
    )
    parser.add_argument(
        "--flywheel-repo",
        default=default_flywheel,
        help="Repositório do orquestrador",
    )
    parsed = parser.parse_args(args_list)
    triggered = (trigger_fn or trigger_gate_if_ready)(
        spec_id=parsed.spec_id,
        hub_repo=parsed.hub_repo,
        flywheel_repo=parsed.flywheel_repo,
    )
    if not triggered:
        print(f"[Gate] Gatilho não disparado para spec {parsed.spec_id}.")
