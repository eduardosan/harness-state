"""Descoberta local de prompts, heurísticas de caminhos/diffs e extração de texto."""

import logging
import re
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

__all__ = [
    "IGNORED_PROMPT_PARTS",
    "PROMPT_FILE_PATTERNS",
    "collect_prompt_ids_from_text",
    "detect_prompt_files_in_diff",
    "discover_prompts_in_repository",
    "extract_instruction_from_python_source",
    "extract_prompt_text_from_file",
    "extract_text_for_declared_prompt",
    "find_local_prompt_file_for_name",
    "find_prompt_file_in_subfolder",
    "is_ignored_prompt_scan_path",
    "is_prompt_file",
    "is_sdd_spec_markdown",
    "is_subfolder_matching_project",
    "match_single_prompt_item",
    "resolve_prompts_for_file",
    "scan_for_prompt_file_in_tree",
]


PROMPT_FILE_PATTERNS = [
    re.compile(
        r"(?:^|/)(?:[a-zA-Z0-9_-]*prompt[a-zA-Z0-9_-]*)\.(?:py|txt|json|yaml|yml)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|/)prompts/.*\.(?:py|txt|md|json|yaml|yml)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|/)templates/.*prompt.*\.(?:py|txt|md|json|yaml|yml)$",
        re.IGNORECASE,
    ),
]

IGNORED_PROMPT_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "tests",
    ".harness",
    "specs",
    ".github",
}

def extract_instruction_from_python_source(
    content: str,
    variable_name: str,
) -> str | None:
    """Busca o valor atribuído a uma constante de instrução em código Python."""
    candidate_vars = [variable_name]
    for alt in ("INSTRUCTION", "SYSTEM_PROMPT", "PROMPT", "AGENT_INSTRUCTION"):
        if alt not in candidate_vars:
            candidate_vars.append(alt)

    for var in candidate_vars:
        triple_pattern = re.compile(
            rf'(?:^{var}\s*=\s*)(?:"""([\s\S]*?)"""|\'\'\'([\s\S]*?)\'\'\')',
            re.MULTILINE,
        )
        match = triple_pattern.search(content)
        if match:
            text = match.group(1) if match.group(1) is not None else match.group(2)
            return text.strip()

        single_pattern = re.compile(
            rf'(?:^{var}\s*=\s*)(["\'])([\s\S]*?)\1',
            re.MULTILINE,
        )
        single_match = single_pattern.search(content)
        if single_match:
            return single_match.group(2).strip()

    return None

def extract_prompt_text_from_file(
    file_path: Path,
    variable_name: str = "INSTRUCTION",
) -> str:
    """Extrai o conteúdo textual de prompt de um arquivo de código ou texto."""
    if not file_path.is_file():
        return ""

    try:
        content = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        LOGGER.debug("Skipping unreadable prompt file %s: %s", file_path, exc)
        return ""

    if file_path.suffix.lower() not in (".py",):
        if is_sdd_spec_markdown(content):
            return ""
        return content.strip()

    extracted = extract_instruction_from_python_source(content, variable_name)
    if extracted is not None:
        return extracted

    return content.strip()

def extract_text_for_declared_prompt(
    local_file: Path,
    p_item: Any,
) -> str:
    """Extrai texto do arquivo local respeitando o símbolo declarado se presente."""
    var_name = (
        str(p_item["symbol"])
        if isinstance(p_item, dict) and p_item.get("symbol")
        else "INSTRUCTION"
    )
    return extract_prompt_text_from_file(local_file, variable_name=var_name)

def is_sdd_spec_markdown(content: str) -> bool:
    """Verifica se o conteúdo de um arquivo markdown é uma especificação SDD."""
    stripped = content.strip()
    return (
        stripped.startswith(("---", "# SPEC-"))
        or "# Task:" in stripped
        or "## SDD Specification" in stripped
    )

def collect_prompt_ids_from_text(
    content: str,
    patterns: list[re.Pattern[str]],
    discovered: set[str],
) -> None:
    """Extrai identificadores de prompt do código-fonte e adiciona ao conjunto."""
    for pat in patterns:
        for match in pat.finditer(content):
            prompt_id = match.group(1).strip()
            if "/" in prompt_id or "_" in prompt_id:
                discovered.add(prompt_id)

def discover_prompts_in_repository(project_root: Path) -> list[str]:
    """Descobre nomes de prompts referenciados no repositório por convenção.

    Examina arquivos Python em busca de chamadas Langfuse e atribuições de nomes.

    Args:
        project_root: Raiz do repositório a ser escaneado.

    Returns:
        Lista ordenada e sem duplicatas com os nomes de prompt localizados.
    """
    if not project_root.is_dir():
        return []

    patterns = [
        re.compile(r'prompt_name\s*=\s*["\']([^"\']+)["\']'),
        re.compile(r'get_prompt\(\s*["\']([^"\']+)["\']'),
        re.compile(r'fetch_prompt\(\s*["\']([^"\']+)["\']'),
        re.compile(r'get_prompt\(\s*prompt_name\s*=\s*["\']([^"\']+)["\']'),
    ]

    discovered: set[str] = set()
    ignored_parts = {".git", ".venv", "__pycache__", ".pytest_cache", "tests"}

    for file_path in project_root.rglob("*.py"):
        if is_ignored_prompt_scan_path(file_path, ignored_parts):
            continue

        try:
            content = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            LOGGER.debug("Skipping unreadable prompt file %s: %s", file_path, exc)
            continue

        collect_prompt_ids_from_text(content, patterns, discovered)

    if not discovered:
        for file_path in project_root.rglob("*.py"):
            if is_ignored_prompt_scan_path(file_path, ignored_parts):
                continue
            cand_rel = str(file_path.relative_to(project_root))
            if is_prompt_file(cand_rel):
                clean_repo = project_root.name.replace("-", "_")
                discovered.add(f"{clean_repo}/instruction")
                break

    return sorted(discovered)

def is_ignored_prompt_scan_path(file_path: Path, ignored_parts: set[str]) -> bool:
    """Verifica se o caminho pertence a diretórios ignorados na varredura."""
    return any(part in file_path.parts for part in ignored_parts)

def detect_prompt_files_in_diff(changed_files: list[str]) -> list[str]:
    """Filtra a lista de arquivos alterados retornando apenas os que definem prompts."""
    matched: list[str] = []
    for f in changed_files:
        if is_prompt_file(f):
            matched.append(f)
    return matched

def is_prompt_file(file_path_str: str) -> bool:
    """Verifica se o caminho do arquivo corresponde a padrões canônicos de prompts."""
    normalized = file_path_str.replace("\\", "/")
    parts = set(normalized.split("/"))
    if parts & IGNORED_PROMPT_PARTS:
        return False
    if normalized.endswith(("current_task_prompt.md", "task_prompt.md")):
        return False
    for pattern in PROMPT_FILE_PATTERNS:
        if pattern.search(normalized):
            return True
    return False

def scan_for_prompt_file_in_tree(project_root: Path) -> Path | None:
    """Varre a árvore de arquivos procurando o primeiro arquivo de prompt válido."""
    for candidate in project_root.rglob("*.*"):
        if is_ignored_prompt_scan_path(candidate, IGNORED_PROMPT_PARTS):
            continue
        cand_rel = str(candidate.relative_to(project_root))
        if candidate.is_file() and is_prompt_file(cand_rel):
            return candidate
    return None

def find_local_prompt_file_for_name(
    project_root: Path,
    prompt_name: str,
) -> Path | None:
    """Localiza o arquivo local correspondente ao nome do prompt no Langfuse."""
    if not project_root.is_dir():
        return None

    parts = prompt_name.split("/")
    subfolder = parts[0] if len(parts) > 1 else ""
    if subfolder:
        found_sub = find_prompt_file_in_subfolder(project_root, subfolder)
        if found_sub is not None:
            return found_sub
        if not is_subfolder_matching_project(project_root, subfolder):
            return None

    return scan_for_prompt_file_in_tree(project_root)

def find_prompt_file_in_subfolder(
    project_root: Path,
    subfolder: str,
) -> Path | None:
    """Procura arquivo de prompt diretamente dentro de uma subpasta específica."""
    folder_path = project_root / subfolder
    if not folder_path.is_dir():
        return None
    for child in folder_path.iterdir():
        child_rel = str(child.relative_to(project_root))
        if child.is_file() and is_prompt_file(child_rel):
            return child
    return None

def is_subfolder_matching_project(project_root: Path, subfolder: str) -> bool:
    """Verifica se a subpasta ou prefixo do prompt corresponde ao repositório."""
    clean_repo = project_root.name.replace("-", "_")
    return (
        subfolder in clean_repo
        or clean_repo in subfolder
        or subfolder in project_root.name
    )

def match_single_prompt_item(
    p_item: Any,
    p_file: str,
    is_single: bool,
) -> str | None:
    """Verifica se um item de prompt corresponde ao arquivo modificado."""
    if isinstance(p_item, dict):
        declared_file = p_item.get("file", "")
        p_name = str(p_item.get("name", ""))
        has_matching_file = declared_file and (
            declared_file == p_file or p_file.endswith(declared_file)
        )
        if has_matching_file:
            return p_name
        p_prefix = p_name.split("/")[0]
        if p_prefix and p_prefix in p_file:
            return p_name
        return None

    p_str = str(p_item)
    p_prefix = p_str.split("/")[0]
    if p_prefix and p_prefix in p_file:
        return p_str
    return None

def resolve_prompts_for_file(
    p_file: str,
    prompts_to_sync: list[Any],
) -> list[str]:
    """Identifica quais prompts do repositório correspondem ao arquivo alterado."""
    is_single = len(prompts_to_sync) == 1
    matches: list[str] = []
    for p_item in prompts_to_sync:
        matched_name = match_single_prompt_item(p_item, p_file, is_single)
        if matched_name:
            matches.append(matched_name)

    if not matches and is_single:
        single = prompts_to_sync[0]
        single_name = single["name"] if isinstance(single, dict) else str(single)
        matches.append(single_name)

    return matches
