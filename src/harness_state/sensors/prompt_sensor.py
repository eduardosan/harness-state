"""Sensor determinístico de governança de prompts (SPEC-PROMPT-01).

Bloqueia terminantemente:
* ``PRM001``: Alteração de arquivos de prompt sem declaração na spec.
* ``PRM002``: Prompts declarados ausentes no Langfuse como draft.

A saída segue o formato padronizado (arquivo:linha:coluna: CODIGO mensagem).
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness_state.prompt_manager import (
    LangfusePromptManager,
    PromptManagementError,
)
from harness_state.sensors.prompt_discovery import (
    IGNORED_PROMPT_PARTS,
    PROMPT_FILE_PATTERNS,
    collect_prompt_ids_from_text,
    detect_prompt_files_in_diff,
    discover_prompts_in_repository,
    extract_instruction_from_python_source,
    extract_prompt_text_from_file,
    extract_text_for_declared_prompt,
    find_local_prompt_file_for_name,
    find_prompt_file_in_subfolder,
    is_ignored_prompt_scan_path,
    is_prompt_file,
    is_sdd_spec_markdown,
    is_subfolder_matching_project,
    match_single_prompt_item,
    resolve_prompts_for_file,
    scan_for_prompt_file_in_tree,
)
from harness_state.sensors.prompt_ssot_pull import (
    fetch_prompt_from_manager,
    pull_prompts_from_langfuse_ssot,
    write_pulled_prompt_to_local_file,
)

__all__ = [
    "IGNORED_PROMPT_PARTS",
    "PROMPT_FILE_PATTERNS",
    "PROMPT_RULES",
    "PromptGovernanceSensor",
    "PromptViolation",
    "collect_prompt_ids_from_text",
    "detect_prompt_files_in_diff",
    "discover_prompts_in_repository",
    "extract_instruction_from_python_source",
    "extract_prompt_text_from_file",
    "extract_text_for_declared_prompt",
    "fetch_prompt_from_manager",
    "filter_prompts_for_repo",
    "find_local_prompt_file_for_name",
    "find_prompt_file_in_subfolder",
    "is_ignored_prompt_scan_path",
    "is_prompt_file",
    "is_sdd_spec_markdown",
    "is_subfolder_matching_project",
    "match_single_prompt_item",
    "prompt_belongs_to_repo",
    "pull_prompts_from_langfuse_ssot",
    "resolve_local_prompt_file",
    "resolve_prompts_for_file",
    "scan_for_prompt_file_in_tree",
    "sync_missing_declared_prompts",
    "sync_modified_prompts_as_draft",
    "sync_single_missing_prompt",
    "write_pulled_prompt_to_local_file",
]

PROMPT_RULES = {
    "PRM001": "Prompt file changed without declaration in spec",
    "PRM002": "Prompt declared in spec but not found in Langfuse as draft",
}

@dataclass(slots=True)
class PromptViolation:
    """Representa uma violação de governança de prompts detectada pelo sensor.

    Attributes:
        file_path: Caminho do arquivo analisado.
        line_number: Linha onde a violação foi detectada.
        col_number: Coluna aproximada da violação.
        code: Código identificador da regra (PRM001, PRM002).
        message: Mensagem explicativa da violação.
    """

    file_path: str
    line_number: int
    col_number: int
    code: str
    message: str

    def format_output(self) -> str:
        """Formata a violação no padrão consumível por format_feedback.sh.

        Returns:
            String no formato 'arquivo:linha:coluna: CODIGO mensagem'.
        """
        return (
            f"{self.file_path}:{self.line_number}:{self.col_number}: "
            f"{self.code} {self.message}"
        )

class PromptGovernanceSensor:
    """Validador e sensor de integridade para o ciclo de vida de prompts."""

    def __init__(
        self,
        project_root: Path,
        prompt_manager: Any | None = None,
    ) -> None:
        """Inicializa o sensor com o diretório raiz do projeto.

        Args:
            project_root: Raiz do repositório a ser inspecionado.
            prompt_manager: Instância opcional de LangfusePromptManager (mockable).
        """
        self.project_root = project_root.resolve()
        self.prompt_manager = prompt_manager or LangfusePromptManager()

    def get_changed_files(self) -> list[str]:
        """Obtém a lista de arquivos alterados ou não rastreados no Git local.

        Returns:
            Lista de caminhos de arquivos modificados no workspace.
        """
        git_dir = self.project_root / ".git"
        if not git_dir.is_dir():
            return []

        changed: set[str] = set()
        status_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=self.project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if status_proc.returncode == 0:
            for line in status_proc.stdout.splitlines():
                parts = line.strip().split(maxsplit=1)
                if len(parts) == 2:
                    changed.add(parts[1].strip())

        diff_proc = subprocess.run(
            ["git", "diff", "--name-only", "HEAD~1"],
            cwd=self.project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if diff_proc.returncode == 0:
            for line in diff_proc.stdout.splitlines():
                stripped = line.strip()
                if stripped:
                    changed.add(stripped)

        return sorted(changed)

    def validate(self, declared_prompts: list[Any]) -> list[PromptViolation]:
        """Valida conformidade das alterações contra as specs e o Langfuse.

        Args:
            declared_prompts: Nomes de prompts formalmente declarados na spec.

        Returns:
            Lista de violações detectadas pelo sensor.
        """
        violations: list[PromptViolation] = []
        changed_files = self.get_changed_files()
        prompt_files = detect_prompt_files_in_diff(changed_files)

        repo_prompts = filter_prompts_for_repo(declared_prompts, self.project_root.name)
        normalized_prompts = [
            p["name"] if isinstance(p, dict) else str(p) for p in repo_prompts if p
        ]

        if prompt_files and not normalized_prompts:
            for p_file in prompt_files:
                violations.append(
                    PromptViolation(
                        file_path=p_file,
                        line_number=1,
                        col_number=1,
                        code="PRM001",
                        message=(
                            f"Arquivo de prompt alterado '{p_file}' sem declaração "
                            "no campo 'prompts' da spec. "
                            "Declare os prompts na spec para governança Langfuse."
                        ),
                    )
                )

        if normalized_prompts and self.prompt_manager.is_configured:
            for prompt_name in normalized_prompts:
                self._check_langfuse_draft(prompt_name, violations)

        return violations

    def _check_langfuse_draft(
        self, prompt_name: str, violations: list[PromptViolation]
    ) -> None:
        """Verifica presença do prompt no Langfuse tratando exceções em flat chain.

        Args:
            prompt_name: Nome do prompt declarado na spec.
            violations: Lista acumuladora onde PRM002 é registrada.
        """
        found = False
        error_msg = ""
        try:
            self.prompt_manager.fetch_prompt(prompt_name)
            found = True
        except PromptManagementError as exc:
            error_msg = str(exc)

        if not found:
            try:
                self.prompt_manager.fetch_prompt(prompt_name, label="draft")
                found = True
            except PromptManagementError as exc:
                error_msg = str(exc)

        if not found:
            try:
                self.prompt_manager.fetch_prompt(prompt_name, label="latest")
                found = True
            except PromptManagementError as exc:
                error_msg = str(exc)

        if not found:
            violations.append(
                PromptViolation(
                    file_path="specs",
                    line_number=1,
                    col_number=1,
                    code="PRM002",
                    message=(
                        f"Prompt '{prompt_name}' declarado na especificação não foi "
                        f"localizado no Langfuse: {error_msg}. "
                        "Declare o prompt no frontmatter da task (campo `prompts:`) "
                        "e execute `harness bug run` ou o fechamento da spec para "
                        "que o ciclo sincronize automaticamente o draft no Langfuse "
                        "(governança SPEC-PROMPT-01)."
                    ),
                )
            )

def prompt_belongs_to_repo(p: Any, repo_name: str, clean_repo: str) -> bool:
    """Verifica se um item de prompt pertence ao repositório alvo."""
    if isinstance(p, dict):
        p_repo = str(p.get("target_repo", ""))
        p_repo_short = p_repo.split("/")[-1] if p_repo else ""
        return not p_repo or p_repo == repo_name or p_repo_short == repo_name

    p_str = str(p)
    p_prefix = p_str.split("/")[0]
    return p_prefix == clean_repo or p_prefix in repo_name or repo_name in p_prefix

def filter_prompts_for_repo(prompts: list[Any], repo_name: str) -> list[Any]:
    """Filtra prompts declarados mantendo apenas os atribuídos ao repositório alvo."""
    has_target_repo = any(isinstance(p, dict) and p.get("target_repo") for p in prompts)
    if not has_target_repo:
        return list(prompts)

    clean_repo = repo_name.replace("-", "_")
    return [p for p in prompts if prompt_belongs_to_repo(p, repo_name, clean_repo)]

def resolve_local_prompt_file(
    project_root: Path,
    p_item: Any,
    p_name: str,
) -> Path | None:
    """Localiza o arquivo físico de prompt a partir do item ou por varredura."""
    if isinstance(p_item, dict) and p_item.get("file"):
        cand = project_root / str(p_item["file"])
        if cand.is_file():
            return cand
    return find_local_prompt_file_for_name(project_root, p_name)

def sync_single_missing_prompt(
    project_root: Path,
    manager: LangfusePromptManager,
    p_item: Any,
) -> tuple[str, int] | None:
    """Sincroniza um único prompt ausente no Langfuse como draft."""
    p_name = p_item["name"] if isinstance(p_item, dict) else str(p_item)
    _, _, exists = fetch_prompt_from_manager(manager, p_name)
    if exists:
        return None

    local_file = resolve_local_prompt_file(project_root, p_item, p_name)
    if not local_file:
        return None

    text = extract_text_for_declared_prompt(local_file, p_item)
    if not text:
        return None

    version = manager.push_draft(p_name, text, label="draft")
    return (p_name, version)

def sync_missing_declared_prompts(
    project_root: Path,
    manager: LangfusePromptManager,
    prompts_to_sync: list[Any],
) -> list[tuple[str, int]]:
    """Sincroniza prompts declarados ausentes no Langfuse a partir dos arquivos locais.

    Args:
        project_root: Raiz do diretório do projeto ou spoke.
        manager: Gerenciador de prompts do Langfuse.
        prompts_to_sync: Lista de prompts que devem estar registrados no Langfuse.

    Returns:
        Lista de tuplas contendo (nome_do_prompt, versao_criada).
    """
    synced: list[tuple[str, int]] = []
    repo_prompts = filter_prompts_for_repo(prompts_to_sync, project_root.name)
    for p_item in repo_prompts:
        result = sync_single_missing_prompt(project_root, manager, p_item)
        if result is not None:
            synced.append(result)
    return synced

def sync_modified_prompts_as_draft(
    project_root: Path,
    prompt_manager: Any | None = None,
    target_prompts: list[Any] | None = None,
) -> list[tuple[str, int]]:
    """Sincroniza arquivos de prompt modificados como novas versões draft no Langfuse."""
    manager = prompt_manager
    if not manager or not getattr(manager, "is_configured", False):
        return []

    sensor = PromptGovernanceSensor(project_root=project_root, prompt_manager=manager)
    changed_files = sensor.get_changed_files()
    prompt_files = detect_prompt_files_in_diff(changed_files)

    raw_prompts = (
        target_prompts
        if target_prompts
        else discover_prompts_in_repository(project_root)
    )
    if not raw_prompts:
        return []

    prompts_to_sync = filter_prompts_for_repo(raw_prompts, project_root.name)
    if not prompts_to_sync:
        return []

    if not prompt_files:
        return sync_missing_declared_prompts(project_root, manager, prompts_to_sync)

    synced: list[tuple[str, int]] = []
    for p_file in prompt_files:
        full_path = project_root / p_file
        text = extract_prompt_text_from_file(full_path)
        if not text:
            continue

        matching_prompts = resolve_prompts_for_file(p_file, prompts_to_sync)
        for p_name in matching_prompts:
            version = manager.push_draft(p_name, text, label="draft")
            synced.append((p_name, version))

    return synced

