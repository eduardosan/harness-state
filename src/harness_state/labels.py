"""Bootstrap idempotente de labels de execução e ciclo de bugs da esteira federada."""

import subprocess
from collections.abc import Callable

BUG_STATUS_LABELS: tuple[str, ...] = (
    "bug:planned",
    "bug:triage-needed",
    "bug:ready",
    "bug:reproducing",
    "bug:reproduced",
    "bug:repro-failed",
    "bug:spec-approval-needed",
    "bug:fixing",
    "bug:wave-merged",
    "bug:frozen",
    "bug:resolved",
)

LABEL_COLORS = {
    "agent-run": "1D76DB",
    "agent-spec": "0E8A16",
    "agent-local": "BFDADC",
    "bug:planned": "C5DEF5",
    "bug:triage-needed": "FBCA04",
    "bug:ready": "0E8A16",
    "bug:reproducing": "5319E7",
    "bug:reproduced": "D93F0B",
    "bug:repro-failed": "B60205",
    "bug:spec-approval-needed": "E99695",
    "bug:fixing": "1D76DB",
    "bug:wave-merged": "006B75",
    "bug:frozen": "BFD4F2",
    "bug:resolved": "0E8A16",
}


def normalize_bug_label(status: str) -> str:
    """Normaliza um status de bug para a convenção canônica `bug:<status>`.

    Args:
        status: Nome do status com ou sem prefixo legado `status:bug/` ou `bug:`.

    Returns:
        Label canônica no formato `bug:<status>`.
    """
    cleaned = status.strip()
    if cleaned.startswith("bug:"):
        return cleaned
    cleaned = cleaned.removeprefix("status:bug/")
    return f"bug:{cleaned}"


def ensure_labels_exist(
    labels: list[str],
    run_gh: Callable[[list[str]], subprocess.CompletedProcess],
    repo: str | None = None,
) -> None:
    """Garante que as labels de execução existam no repo (`label create --force`).

    Args:
        labels: Nomes das labels a garantir.
        run_gh: Callable que executa a CLI gh recebendo a lista de argumentos
            SEM o binário (`gh`) e retornando `CompletedProcess`.
        repo: Slug `owner/name` do repositório (usado via `-R`). Quando None,
            o gh resolve o repositório pelo diretório corrente do runner.

    Raises:
        RuntimeError: Quando o bootstrap falha (permissão/rede).
    """
    desc = "Execução da esteira federada via Agentic Flywheel (SDD)"
    for name in labels:
        args = ["label", "create", name]
        if repo:
            args.extend(["-R", repo])
        args.extend(
            [
                "--color",
                LABEL_COLORS.get(name, "D4C5F9"),
                "--description",
                desc,
                "--force",
            ]
        )
        result = run_gh(args)
        if result.returncode != 0:
            err_msg = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"gh label create '{name}' falhou"
                f"{f' em {repo}' if repo else ''}: "
                f"{err_msg} — as labels "
                f"{', '.join(labels)} são obrigatórias para a esteira; reveja as "
                "permissões da App/PAT (Issues) ou crie-as manualmente."
            )
