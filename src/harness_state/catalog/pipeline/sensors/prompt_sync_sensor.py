"""Sensor determinístico de governança de prompts (Langfuse SSOT — SPEC-PROMPT-01).

Garante que nenhuma alteração em arquivos locais de prompts (`prompts.py`,
`*_prompts.py` ou `prompts/*.py`) seja commitada ou aprovada no `just verify`
sem recibo de sincronização com o Langfuse em `.harness/prompt_sync.json`
correspondente ao SHA-256 atual do arquivo.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

RECEIPT_RELPATH = Path(".harness") / "prompt_sync.json"


def is_prompt_source_file(relpath: str) -> bool:
    """Identifica se o caminho relativo corresponde a um arquivo de prompt de produção.

    Args:
        relpath: Caminho relativo ao root do repositório.

    Returns:
        True se for arquivo de prompt fora de `tests/`, False caso contrário.
    """
    normalized = relpath.replace("\\", "/")
    parts = normalized.split("/")
    if not normalized.endswith(".py") or "tests" in parts:
        return False
    filename = parts[-1]
    if filename == "prompts.py" or filename.endswith("_prompts.py"):
        return True
    return "prompts" in parts[:-1]


def compute_file_sha256(file_path: Path) -> str:
    """Calcula o digest SHA-256 hexadecimal de um arquivo.

    Args:
        file_path: Caminho absoluto do arquivo.

    Returns:
        String hexadecimal SHA-256.
    """
    return hashlib.sha256(file_path.read_bytes()).hexdigest()


def load_sync_receipts(repo_root: Path) -> dict[str, dict[str, str]]:
    """Carrega os recibos de sincronização de `.harness/prompt_sync.json`.

    Args:
        repo_root: Diretório raiz do repositório.

    Returns:
        Dicionário mapeando caminho relativo para metadados (`sha256`, `langfuse_status`).
    """
    receipt_file = repo_root / RECEIPT_RELPATH
    if not receipt_file.is_file():
        return {}
    raw = json.loads(receipt_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return raw


def check_prompt_files(repo_root: Path, changed_files: list[str]) -> list[str]:
    """Valida se todos os arquivos de prompt modificados possuem recibo Langfuse atualizado.

    Args:
        repo_root: Diretório raiz do repositório.
        changed_files: Lista de caminhos relativos alterados no git.

    Returns:
        Lista de violações prescritivas (`[PROMPT001]`). Vazia se conforme.
    """
    prompt_files = [path for path in changed_files if is_prompt_source_file(path)]
    if not prompt_files:
        return []

    receipts = load_sync_receipts(repo_root)
    violations: list[str] = []
    for relpath in prompt_files:
        normalized = relpath.replace("\\", "/")
        abs_path = repo_root / normalized
        if not abs_path.is_file():
            continue
        expected_sha = compute_file_sha256(abs_path)
        entry = receipts.get(normalized)
        recorded_sha = entry.get("sha256") if isinstance(entry, dict) else None
        if recorded_sha != expected_sha:
            violations.append(
                f"[PROMPT001] Prompt local '{normalized}' alterado sem sincronização "
                "com o Langfuse SSOT. Puxe a versão vigente do Langfuse antes de editar "
                "e sincronize o rascunho ('draft') via 'harness spec sync-prompts --draft' "
                "(registrando o recibo em .harness/prompt_sync.json)."
            )
    return violations


def collect_git_changed_files(repo_root: Path, staged_only: bool) -> list[str]:
    """Coleta arquivos modificados no git (staged ou working tree).

    Args:
        repo_root: Diretório raiz do repositório.
        staged_only: Quando True, inspeciona apenas o índice staged (`--cached`).

    Returns:
        Lista de caminhos relativos modificados.
    """
    cmd = ["git", "diff", "--name-only", "--diff-filter=ACM"]
    if staged_only:
        cmd.insert(2, "--cached")
    result = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI do sensor determinístico de prompts.

    Args:
        argv: Argumentos de linha de comando opcionais.

    Returns:
        0 quando conforme, 1 quando houver violações `[PROMPT001]`.
    """
    args = argv if argv is not None else sys.argv[1:]
    staged_only = "--staged" in args
    positional = [arg for arg in args if not arg.startswith("-")]
    repo_root = Path(positional[0]).resolve() if positional else Path.cwd().resolve()

    changed_files = collect_git_changed_files(repo_root, staged_only=staged_only)
    violations = check_prompt_files(repo_root, changed_files)
    if not violations:
        return 0

    for violation in violations:
        print(violation, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
