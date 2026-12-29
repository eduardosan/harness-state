"""Sincronização pull de prompts do Langfuse SSOT para arquivos locais."""

import logging
from pathlib import Path

from harness_state.prompt_manager import LangfusePromptManager, PromptManagementError
from harness_state.sensors.prompt_discovery import (
    discover_prompts_in_repository,
    find_local_prompt_file_for_name,
)

LOGGER = logging.getLogger(__name__)

__all__ = [
    "fetch_prompt_from_manager",
    "pull_prompts_from_langfuse_ssot",
    "write_pulled_prompt_to_local_file",
]


def fetch_prompt_from_manager(
    manager: LangfusePromptManager,
    prompt_name: str,
) -> tuple[str, int, bool]:
    """Busca o prompt no Langfuse priorizando o label 'production' com fallback.

    Args:
        manager: Instância do LangfusePromptManager.
        prompt_name: Nome do prompt no Langfuse.

    Returns:
        Tupla (conteúdo, versão, sucesso).
    """
    for label in ("production", "draft", "latest", None):
        try:
            content, version = (
                manager.fetch_prompt(prompt_name, label=label)
                if label is not None
                else manager.fetch_prompt(prompt_name)
            )
            return content, version, True
        except PromptManagementError as exc:
            LOGGER.debug(
                "Prompt %s unavailable for label=%r: %s", prompt_name, label, exc
            )
    return "", 0, False

def pull_prompts_from_langfuse_ssot(
    project_root: Path,
    prompt_manager: LangfusePromptManager | None = None,
    target_prompts: list[str] | None = None,
) -> list[tuple[str, int, str]]:
    """Garante que os arquivos locais reflitam a versão do Langfuse antes de alterações.

    O Langfuse é a Fonte Única da Verdade (SSOT). Antes de qualquer modificação,
    a versão mais recente aprovada/produtiva é sincronizada no código local.

    Args:
        project_root: Diretório raiz do spoke ou projeto.
        prompt_manager: Instância de LangfusePromptManager configurada.
        target_prompts: Lista opcional de prompts específicos para baixar.

    Returns:
        Lista de tuplas contendo (prompt_name, version_number, local_file_path).
    """
    manager = prompt_manager or LangfusePromptManager()
    if not manager.is_configured:
        return []

    if target_prompts is not None and len(target_prompts) == 0:
        return []

    prompts_to_pull = (
        target_prompts
        if target_prompts is not None
        else discover_prompts_in_repository(project_root)
    )
    if not prompts_to_pull:
        return []

    synced: list[tuple[str, int, str]] = []
    for p_name in prompts_to_pull:
        local_file = find_local_prompt_file_for_name(project_root, p_name)
        if local_file is None:
            continue

        prompt_content, prompt_version, ok = fetch_prompt_from_manager(manager, p_name)
        if not ok or not prompt_content:
            continue

        if write_pulled_prompt_to_local_file(manager, local_file, prompt_content):
            rel_path = str(local_file.relative_to(project_root))
            synced.append((p_name, prompt_version, rel_path))

    return synced

def write_pulled_prompt_to_local_file(
    manager: LangfusePromptManager,
    local_file: Path,
    prompt_content: str,
) -> bool:
    """Atualiza o arquivo local de fallback com o conteúdo baixado do Langfuse.

    Args:
        manager: Instância do LangfusePromptManager.
        local_file: Caminho do arquivo local.
        prompt_content: Conteúdo textual do prompt.

    Returns:
        True se a escrita foi bem-sucedida, False caso contrário.
    """
    if local_file.suffix.lower() == ".py":
        try:
            return manager.update_local_fallback(local_file, prompt_content)
        except PromptManagementError as exc:
            LOGGER.warning(
                "Failed to update Python prompt fallback %s: %s", local_file, exc
            )
            return False

    try:
        local_file.write_text(prompt_content, encoding="utf-8")
        return True
    except OSError as exc:
        LOGGER.warning("Failed to write pulled prompt file %s: %s", local_file, exc)
        return False
