"""Carregamento de manifestos, produtos e políticas de repositórios restritos do Spec Hub."""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

LOGGER = logging.getLogger(__name__)

__all__ = [
    "WIKILINK_REGEX",
    "ManifestConfig",
    "ProductModel",
    "RepoMetadata",
    "extract_markdown_frontmatter",
    "find_restricted_repos_in_manifest",
    "find_restricted_wave_repos",
    "is_restricted_repo",
    "load_all_products",
    "load_manifest",
    "load_product",
    "load_product_markdown",
    "repo_matches_target",
    "strip_wikilink",
]


WIKILINK_REGEX = re.compile(r"^\[\[([^\]|#]+)")

def extract_markdown_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extrai o frontmatter YAML de um documento Markdown.

    Args:
        text: Conteúdo completo do arquivo Markdown.

    Returns:
        Tupla `(frontmatter_dict, corpo_markdown)`.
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
    except yaml.YAMLError as exc:
        LOGGER.warning("Invalid YAML frontmatter ignored: %s", exc)
        return {}, text
    if isinstance(parsed, dict):
        return parsed, body
    return {}, body

def strip_wikilink(value: str) -> str:
    """Remove colchetes, aliases e âncoras de um wikilink Obsidian.

    Args:
        value: String possivelmente formatada como `[[Nome|Alias]]`.

    Returns:
        Identificador limpo do alvo.
    """
    match = WIKILINK_REGEX.match(value.strip())
    if match:
        return match.group(1).strip()
    return value.strip()

@dataclass
class RepoMetadata:
    """Metadados de um repositório configurado no manifest.yaml.

    Attributes:
        name: Nome do serviço ou componente.
        repo: Identificador completo do repositório GitHub.
        role: Papel arquitetural (ex: shared-library, sdk, ai-agent).
        language: Linguagem do componente (python, ruby, go).
        depends_on: Lista de dependências declaradas.
        ownership: Propriedade do repositório (`proprietary` ou `upstream-fork`).
        modification_policy: Política de modificação (`standard` ou restrição explícita).
    """

    name: str
    repo: str
    role: str
    language: str
    depends_on: list[str] = field(default_factory=list)
    ownership: str = "proprietary"
    modification_policy: str = "standard"

@dataclass
class ManifestConfig:
    """Configuração geral do ecossistema carregada a partir do manifest.yaml.

    Attributes:
        version: Versão do esquema do manifesto.
        project: Nome do projeto corporativo.
        repositories: Lista de repositórios registrados.
        ecosystem: Namespace explícito do ecossistema (opcional).
    """

    version: str
    project: str
    repositories: list[RepoMetadata]
    ecosystem: str = ""

def load_manifest(manifest_path: Path) -> ManifestConfig:
    """Carrega o manifest.yaml do spec-hub e converte para objetos tipados.

    Args:
        manifest_path: Caminho para o arquivo manifest.yaml.

    Returns:
        Instância de ManifestConfig com a lista de repositórios.

    Raises:
        FileNotFoundError: Se o manifesto não existir.
    """
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifesto não encontrado: {manifest_path}")

    with open(manifest_path, "r", encoding="utf-8") as file:
        data: dict[str, Any] = yaml.safe_load(file) or {}

    repos = []
    for entry in data.get("repositories", []):
        ownership_raw = str(entry.get("ownership") or "proprietary").strip()
        policy_raw = str(entry.get("modification_policy") or "standard").strip()
        repos.append(
            RepoMetadata(
                name=entry.get("name", ""),
                repo=entry.get("repo", ""),
                role=entry.get("role", "unknown"),
                language=entry.get("language", "python"),
                depends_on=entry.get("depends_on", []),
                ownership=ownership_raw or "proprietary",
                modification_policy=policy_raw or "standard",
            )
        )

    return ManifestConfig(
        version=str(data.get("version", "1.0")),
        project=str(data.get("project", "default")),
        repositories=repos,
        ecosystem=str(data.get("ecosystem") or "").strip(),
    )

def is_restricted_repo(repo_meta: RepoMetadata) -> bool:
    """Indica se um repositório possui política de preservação upstream/vendor.

    Args:
        repo_meta: Metadados do repositório carregados do manifest.yaml.

    Returns:
        True quando `ownership` for upstream/vendor ou `modification_policy`
        for diferente de `standard`.
    """
    ownership = repo_meta.ownership.strip().lower()
    policy = repo_meta.modification_policy.strip().lower()
    return ownership in {"upstream-fork", "vendor", "third-party"} or (
        bool(policy) and policy != "standard"
    )

def repo_matches_target(repo_meta: RepoMetadata, target: str) -> bool:
    """Verifica se um identificador alvo corresponde a um `RepoMetadata`.

    Compara `repo_meta.repo` completo, `repo_meta.name` ou último segmento
    após `/` em `repo_meta.repo`.

    Args:
        repo_meta: Metadados do repositório no manifesto.
        target: Nome curto ou slug `org/repo` alvo.

    Returns:
        True quando houver correspondência exata com algum identificador do repositório.
    """
    cleaned = target.strip()
    if not cleaned:
        return False
    short_repo = repo_meta.repo.split("/")[-1] if repo_meta.repo else ""
    candidates = {item for item in (repo_meta.repo, repo_meta.name, short_repo) if item}
    if cleaned in candidates:
        return True
    if "/" in cleaned and not repo_meta.repo:
        return cleaned.split("/")[-1] in candidates
    return False

def find_restricted_repos_in_manifest(
    manifest: ManifestConfig,
) -> list[RepoMetadata]:
    """Lista os repositórios restritos declarados no manifest.yaml.

    Args:
        manifest: Configuração de manifesto carregada do spec-hub.

    Returns:
        Lista de `RepoMetadata` que exigem proteção contra alterações arbitrárias.
    """
    return [repo for repo in manifest.repositories if is_restricted_repo(repo)]

def find_restricted_wave_repos(
    target_repos: list[str],
    manifest: ManifestConfig,
) -> list[RepoMetadata]:
    """Filtra repositórios restritos do manifesto correspondentes aos alvos informados.

    Args:
        target_repos: Lista de repositórios (`org/repo` ou nome) avaliados.
        manifest: Configuração do manifesto carregada do spec-hub.

    Returns:
        Lista de `RepoMetadata` restritos que correspondem a `target_repos`.
    """
    restricted = find_restricted_repos_in_manifest(manifest)
    return [
        repo_meta
        for repo_meta in restricted
        if any(repo_matches_target(repo_meta, target) for target in target_repos)
    ]

@dataclass
class ProductModel:
    """Modelo de domínio para um Produto ou Domínio de Cliente no ecossistema.

    Attributes:
        version: Versão do esquema do produto.
        product_id: Identificador único do produto.
        name: Nome amigável do produto.
        client_segment: Segmento de negócio ou público-alvo atendido.
        description: Proposta de valor e finalidade do produto.
        repositories: Lista de repositórios que compõem a solução deste produto.
        capabilities: Lista de Business Capabilities consumidas ou orquestradas.
    """

    version: str = "1.0"
    product_id: str = ""
    name: str = ""
    client_segment: str = ""
    description: str = ""
    repositories: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)

def load_product_markdown(path: Path) -> ProductModel:
    """Carrega um arquivo `products/*.md` com YAML frontmatter e wikilinks.

    Args:
        path: Caminho do arquivo Markdown de produto.

    Returns:
        Instância tipada de ProductModel.

    Raises:
        FileNotFoundError: Se o arquivo não existir.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo de produto não encontrado: {path}")

    data, _body = extract_markdown_frontmatter(path.read_text(encoding="utf-8"))
    raw_caps = data.get("capabilities", [])
    clean_caps = [
        strip_wikilink(str(item))
        for item in (raw_caps if isinstance(raw_caps, list) else [])
        if str(item).strip()
    ]
    raw_repos = data.get("repositories", [])
    clean_repos = [
        str(item).strip()
        for item in (raw_repos if isinstance(raw_repos, list) else [])
        if str(item).strip()
    ]
    return ProductModel(
        version=str(data.get("version", "1.0")),
        product_id=str(data.get("product_id", "") or path.stem),
        name=str(data.get("name", "") or path.stem),
        client_segment=str(data.get("client_segment", "")),
        description=str(data.get("description", "")).strip(),
        repositories=clean_repos,
        capabilities=clean_caps,
    )

def load_product(path: Path) -> ProductModel:
    """Carrega um arquivo de produto YAML do spec-hub.

    Args:
        path: Caminho para o arquivo do produto.

    Returns:
        Instância tipada de ProductModel.

    Raises:
        FileNotFoundError: Se o arquivo não existir.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo de produto não encontrado: {path}")

    with open(path, "r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    return ProductModel(
        version=str(data.get("version", "1.0")),
        product_id=str(data.get("product_id", "")),
        name=str(data.get("name", "")),
        client_segment=str(data.get("client_segment", "")),
        description=str(data.get("description", "")).strip(),
        repositories=data.get("repositories", []),
        capabilities=data.get("capabilities", []),
    )

def load_all_products(spec_hub_dir: Path) -> list[tuple[ProductModel, Path]]:
    """Carrega todos os produtos em `spec_hub_dir/products/` (`.md` tem prioridade sobre `.yaml`).

    Args:
        spec_hub_dir: Diretório raiz do spec-hub.

    Returns:
        Lista de tuplas (ProductModel, Path).
    """
    products_root = spec_hub_dir / "products"
    if not products_root.is_dir():
        return []

    by_id: dict[str, tuple[ProductModel, Path]] = {}
    for prod_path in sorted(products_root.glob("*.yaml")):
        prod = load_product(prod_path)
        key = prod.product_id or prod_path.stem
        by_id[key] = (prod, prod_path)

    for prod_path in sorted(products_root.glob("*.md")):
        prod = load_product_markdown(prod_path)
        key = prod.product_id or prod_path.stem
        by_id[key] = (prod, prod_path)

    return [by_id[key] for key in sorted(by_id)]
