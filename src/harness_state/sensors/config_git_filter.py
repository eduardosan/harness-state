"""Filtragem Git (arquivos rastreados, git check-ignore e regras .gitignore) para config_sensor."""

import fnmatch
import logging
import struct
from pathlib import Path

LOGGER = logging.getLogger(__name__)

__all__ = [
    "get_git_tracked_files",
    "is_ignored_by_git",
    "is_tracked_by_git",
    "parse_gitignore_rules",
    "read_ignore_file_rules",
    "should_skip_git_ignored_file",
]


def read_ignore_file_rules(ignore_file: Path) -> list[str]:
    """Lê regras não vazias e não comentadas de um arquivo ignore do Git."""
    if not ignore_file.is_file():
        return []
    rules: list[str] = []
    try:
        for line in ignore_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                rules.append(stripped)
    except OSError as exc:
        LOGGER.debug("Skipping unreadable ignore file %s: %s", ignore_file, exc)
        return []
    return rules

def parse_gitignore_rules(root_dir: Path) -> list[str]:
    """Lê e compila regras ativas de `.gitignore` e `.git/info/exclude`."""
    rules = read_ignore_file_rules(root_dir / ".gitignore")
    rules.extend(read_ignore_file_rules(root_dir / ".git" / "info" / "exclude"))
    return rules

def get_git_tracked_files(root_dir: Path) -> set[str]:
    """Obtém caminhos relativos rastreados lendo o índice do Git de forma pura."""
    index_path = root_dir / ".git" / "index"
    if not index_path.is_file():
        return set()
    try:
        data = index_path.read_bytes()
        if len(data) < 12 or data[:4] != b"DIRC":
            return set()
        _, num_entries = struct.unpack(">II", data[4:12])
        pos = 12
        files: set[str] = set()
        for _ in range(num_entries):
            if pos + 62 > len(data):
                break
            pos += 62
            null_pos = data.find(b"\x00", pos)
            if null_pos == -1:
                break
            path_bytes = data[pos:null_pos]
            files.add(path_bytes.decode("utf-8", errors="replace"))
            entry_len = 62 + len(path_bytes) + 1
            padding = (8 - (entry_len % 8)) % 8
            pos = null_pos + 1 + padding
        return files
    except (OSError, struct.error, ValueError) as exc:
        LOGGER.debug("Failed to parse git index at %s: %s", index_path, exc)
        return set()

def is_tracked_by_git(file_path: Path, root_dir: Path) -> bool:
    """Verifica se o arquivo está rastreado no repositório Git."""
    try:
        rel_str = file_path.relative_to(root_dir).as_posix()
        tracked = get_git_tracked_files(root_dir)
        return rel_str in tracked
    except (ValueError, OSError) as exc:
        LOGGER.debug(
            "Unable to check git tracking for %s relative to %s: %s",
            file_path,
            root_dir,
            exc,
        )
        return False

def is_ignored_by_git(file_path: Path, root_dir: Path) -> bool:
    """Verifica se o arquivo está adequadamente ignorado no .gitignore."""
    try:
        rel_path = file_path.relative_to(root_dir)
    except ValueError as exc:
        LOGGER.debug(
            "Path %s is outside root_dir %s: %s", file_path, root_dir, exc
        )
        return False

    rules = parse_gitignore_rules(root_dir)
    if not rules:
        return False

    path_str = rel_path.as_posix()
    file_name = file_path.name

    for rule in rules:
        clean_rule = rule.lstrip("/")
        if rule.endswith("/"):
            dir_name = clean_rule.rstrip("/")
            if dir_name in rel_path.parts:
                return True
        elif (
            fnmatch.fnmatch(path_str, clean_rule)
            or fnmatch.fnmatch(file_name, clean_rule)
            or (clean_rule.startswith("*") and fnmatch.fnmatch(file_name, clean_rule))
        ):
            return True

    return False

def should_skip_git_ignored_file(
    file_path: Path,
    root_dir: Path,
    tracked_files: set[str],
    git_present: bool,
) -> bool:
    """Indica se um arquivo não rastreado deve ser pulado por estar ignorado pelo Git."""
    if not git_present:
        return False
    try:
        rel_str = file_path.relative_to(root_dir).as_posix()
    except ValueError as exc:
        LOGGER.debug(
            "Path %s is outside root_dir %s: %s", file_path, root_dir, exc
        )
        return False
    if rel_str in tracked_files:
        return False
    return is_ignored_by_git(file_path, root_dir)
