"""Identidade, resolução de colisão/renomeação e persistência de slices de spec por spoke."""

import re
from pathlib import Path
from typing import Any

import yaml

from harness_state.spec.lifecycle import extract_yaml_frontmatter, get_next_spec_id

__all__ = [
    "build_collision_filename",
    "collect_owned_specs",
    "find_renamed_slice",
    "find_same_slice",
    "find_slice_by_identity",
    "mark_repo_spec_status",
    "resolve_collision_target",
    "resolve_mark_target",
    "resolve_plain_target",
    "resolve_slice_target",
    "save_repo_spec",
]


def collect_owned_specs(
    specs_dir: Path, spec_id: str
) -> list[tuple[Path, dict[str, Any]]]:
    """Coleta candidatos com prefixo cujo frontmatter declara o `spec_id` informado.

    Args:
        specs_dir: Diretório `specs/` do repo-alvo.
        spec_id: Identificador da mestre.

    Returns:
        Lista de `(caminho, frontmatter)` cujo `spec_id` é o informado.
    """
    candidates = sorted(specs_dir.glob(f"{spec_id}*.md"))
    owned: list[tuple[Path, dict[str, Any]]] = []
    for candidate in candidates:
        frontmatter, _ = extract_yaml_frontmatter(candidate.read_text(encoding="utf-8"))
        if str(frontmatter.get("spec_id") or "") == str(spec_id):
            owned.append((candidate, frontmatter))
    return owned

def find_renamed_slice(specs_dir: Path, spec_id: str, task_id: str) -> Path | None:
    """Busca fatia renomeada por identidade (parent_spec + task_id) — critério do B1.

    Args:
        specs_dir: Diretório `specs/` do repo-alvo.
        spec_id: Identificador da mestre (valor em `parent_spec`).
        task_id: Identificador da fatia desejada.

    Returns:
        Path da fatia, ou None quando não encontrada.
    """
    for spec_file in sorted(specs_dir.glob("*.md")):
        frontmatter, _ = extract_yaml_frontmatter(spec_file.read_text(encoding="utf-8"))
        if str(frontmatter.get("task_id") or "") == task_id and str(
            frontmatter.get("parent_spec") or ""
        ) == str(spec_id):
            return spec_file
    return None

def mark_repo_spec_status(
    repo_dir: Path,
    spec_id: str,
    new_status: str = "IMPLEMENTED",
    task_id: str = "",
) -> bool:
    """Atualiza o status no frontmatter da especificação do repo-alvo.

    Sem `task_id`, o alvo é a MESTRE do repo (arquivo `{spec_id}.md` exato
    ou frontmatter `spec_id == spec_id` sem `task_id`) — fatias com o mesmo
    prefixo nunca são tocadas (SPEC-005 D2). Com `task_id`, marca apenas a
    fatia específica (frontmatter idêntico em `spec_id` e `task_id`).
    Exceção de compatibilidade single-file (spoke): quando existe exatamente
    UM candidato com `spec_id == spec_id`, ele é marcado (comportamento
    legado). Sem alvo determinável (zero ou múltiplos) → False honesto,
    nada tocado.

    Args:
        repo_dir: Diretório raiz do repositório alvo.
        spec_id: Identificador da especificação (ex: SPEC-004).
        new_status: Novo status formal (ex: IMPLEMENTED, APPROVED, CLOSED).
        task_id: Identificador da fatia a marcar (vazio = mestre).

    Returns:
        True se a especificação foi localizada e atualizada com sucesso.
    """
    specs_dir = repo_dir / "specs"
    if not specs_dir.is_dir():
        return False
    target_file = resolve_mark_target(specs_dir, spec_id, task_id)
    if target_file is None:
        return False

    content = target_file.read_text(encoding="utf-8")
    frontmatter, body = extract_yaml_frontmatter(content)

    frontmatter["status"] = new_status
    updated_yaml = yaml.safe_dump(
        frontmatter, sort_keys=False, allow_unicode=True
    ).strip()

    new_content = f"---\n{updated_yaml}\n---\n\n{body.strip()}\n"
    target_file.write_text(new_content, encoding="utf-8")
    return True

def resolve_mark_target(specs_dir: Path, spec_id: str, task_id: str) -> Path | None:
    """Resolve o arquivo alvo do mark de status (SPEC-005 D2).

    Alvo padrão é a mestre (frontmatter `spec_id == spec_id` sem `task_id`);
    com `task_id`, a fatia específica (por prefixo ou por identidade de
    fatia renomeada). Exceção de compat single-file (spoke): candidato único
    com `spec_id == spec_id` é marcado (legado). Ambiguidade → None.

    Args:
        specs_dir: Diretório `specs/` do repo-alvo.
        spec_id: Identificador da especificação.
        task_id: Identificador da fatia (vazio = mestre).

    Returns:
        Path do alvo, ou None quando nada determinável.
    """
    owned = collect_owned_specs(specs_dir, spec_id)
    if not owned:
        if task_id:
            return find_renamed_slice(specs_dir, spec_id, task_id)
        return None
    if task_id:
        for candidate, frontmatter in owned:
            if str(frontmatter.get("task_id") or "") == task_id:
                return candidate
        return find_renamed_slice(specs_dir, spec_id, task_id)
    for candidate, frontmatter in owned:
        if not str(frontmatter.get("task_id") or ""):
            return candidate
    if len(owned) == 1:
        return owned[0][0]
    return None

def find_same_slice(candidates: list[Path], task_id: str) -> Path | None:
    """Encontra o candidato que pertence à MESMA fatia (frontmatter com task_id igual).

    Args:
        candidates: Arquivos candidatos com prefixo `{spec_id}`.
        task_id: Identificador da fatia corrente.

    Returns:
        Path do arquivo da mesma fatia, ou None se nenhum casar.
    """
    for candidate in candidates:
        frontmatter, _ = extract_yaml_frontmatter(candidate.read_text(encoding="utf-8"))
        if str(frontmatter.get("task_id") or "") == task_id:
            return candidate
    return None

def find_slice_by_identity(
    specs_dir: Path, spec_id: str, task_id: str
) -> tuple[Path | None, str]:
    """Busca a fatia da tarefa corrente varrendo todo o diretório specs/.

    A identidade do arquivo do spoke é o par `(parent_spec, task_id)` no
    frontmatter — cobre fatias renomeadas em colisões anteriores, cujo nome
    de arquivo não contém mais o `spec_id` da mestre.

    Args:
        specs_dir: Diretório `specs/` do repositório alvo.
        spec_id: Identificador da mestre (valor esperado em `parent_spec`).
        task_id: Identificador da fatia corrente.

    Returns:
        Tupla `(path_da_fatia_ou_None, spec_id_resolvido_do_arquivo)`.
    """
    for spec_file in sorted(specs_dir.glob("*.md")):
        frontmatter, _ = extract_yaml_frontmatter(spec_file.read_text(encoding="utf-8"))
        if str(frontmatter.get("task_id") or "") != task_id:
            continue
        if str(frontmatter.get("parent_spec") or "") != spec_id:
            continue
        return spec_file, str(frontmatter.get("spec_id") or spec_id)
    return None, spec_id

def resolve_slice_target(
    specs_dir: Path, spec_id: str, task_id: str, content: str
) -> tuple[Path, str]:
    """Resolve o destino da fatia com proteção contra colisão (SPEC-004 B1).

    Sobrescreve apenas o arquivo da MESMA fatia — identidade do arquivo é o
    par `(parent_spec, task_id)` no frontmatter: primeiro entre os candidatos
    por prefixo; se nenhum casar (fatia já renomeada em colisão anterior,
    ex: no hub onde um `spec_id` declara mestre como `target_repositories`),
    varre todo o diretório por identidade. Só grava arquivo novo com próximo
    id quando a fatia é genuinamente inédita.

    Args:
        specs_dir: Diretório `specs/` do repositório alvo.
        spec_id: Identificador da especificação.
        task_id: Identificador da fatia corrente.
        content: Conteúdo completo da fatia.

    Returns:
        Tupla `(path_destino, content_final)` — `content_final` tem o
        `spec_id` renomeado apenas em caso de colisão.
    """
    candidates = list(specs_dir.glob(f"{spec_id}*.md"))
    same_slice = find_same_slice(candidates, task_id)
    if same_slice is None:
        same_slice, resolved_id = find_slice_by_identity(specs_dir, spec_id, task_id)
        if same_slice is not None:
            content = re.sub(
                rf"^(spec_id:\s*){re.escape(spec_id)}\b",
                rf"\g<1>{resolved_id}",
                content,
                count=1,
                flags=re.MULTILINE,
            )
            return same_slice, content
    if same_slice is not None:
        return same_slice, content
    if not candidates:
        return specs_dir / f"{spec_id}.md", content
    return resolve_collision_target(specs_dir, spec_id, content)

def build_collision_filename(resolved_spec_id: str, content: str) -> str:
    """Deriva o nome `{SPEC-NNN}-{slug}.md` da fatia em colisão (kebab-case, 60 chars).

    Args:
        resolved_spec_id: Identificador novo da fatia (ex: SPEC-003).
        content: Conteúdo da especificação, com frontmatter e título.

    Returns:
        Nome de arquivo seguro para o filesystem.
    """
    title = ""
    frontmatter, body = extract_yaml_frontmatter(content)
    title = str(frontmatter.get("title") or "")
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower(), flags=re.UNICODE).strip("-")
    slug = slug[:60].rstrip("-")
    if not slug:
        slug = "slice"
    return f"{resolved_spec_id}-{slug}.md"

def resolve_collision_target(
    specs_dir: Path, spec_id: str, content: str
) -> tuple[Path, str]:
    """Resolve colisão: próximo id com frontmatter renomeado, parent_spec preservado.

    Args:
        specs_dir: Diretório `specs/` do repositório alvo.
        spec_id: Identificador da especificação original.
        content: Conteúdo completo da fatia.

    Returns:
        Tupla `(path_novo, content_com_spec_id_renomeado)`.
    """
    resolved_spec_id = get_next_spec_id(specs_dir)
    resolved_content = re.sub(
        rf"^(spec_id:\s*){re.escape(spec_id)}\b",
        rf"\g<1>{resolved_spec_id}",
        content,
        count=1,
        flags=re.MULTILINE,
    )
    target = specs_dir / build_collision_filename(resolved_spec_id, resolved_content)
    return target, resolved_content

def resolve_plain_target(specs_dir: Path, spec_id: str) -> Path:
    """Resolve o destino legado (sem task_id): candidato existente ou `{spec_id}.md`.

    Args:
        specs_dir: Diretório `specs/` do repositório alvo.
        spec_id: Identificador da especificação.

    Returns:
        Path de destino do arquivo.
    """
    candidates = list(specs_dir.glob(f"{spec_id}*.md"))
    if candidates:
        return candidates[0]
    return specs_dir / f"{spec_id}.md"

def save_repo_spec(
    repo_dir: Path,
    spec_id: str,
    content: str,
    filename: str | None = None,
    task_id: str = "",
) -> Path:
    """Salva a especificação técnica na pasta `specs/` do repositório spoke.

    Proteção contra colisão (SPEC-004 B1): o arquivo do spoke é identificado
    pelo par `(spec_id, task_id)`. Sobrescreve um candidato existente apenas
    quando o frontmatter dele declara o MESMO `task_id` (idempotência de
    re-run da mesma fatia). Caso contrário — incluindo a mestre do hub, cujo
    frontmatter não tem `task_id` — grava arquivo novo com o próximo
    identificador sequencial disponível, preservando `parent_spec`.

    Args:
        repo_dir: Diretório raiz do repositório spoke local.
        spec_id: Identificador da especificação (ex: SPEC-004).
        content: Conteúdo completo em Markdown da especificação.
        filename: Nome opcional do arquivo; se omitido, busca existente ou usa
            `{spec_id}.md`.
        task_id: Identificador da fatia/subtarefa corrente (ex: task-3).

    Returns:
        Instância de `Path` apontando para o arquivo salvo.
    """
    specs_dir = repo_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)

    target_file: Path
    if filename:
        target_file = specs_dir / filename
    elif task_id:
        target_file, content = resolve_slice_target(
            specs_dir, spec_id, task_id, content
        )
    else:
        target_file = resolve_plain_target(specs_dir, spec_id)

    target_file.write_text(content, encoding="utf-8")
    return target_file
