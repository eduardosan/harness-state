"""Remediação determinística rápida para alertas Dependabot (`harness deps fix-alert`)."""

import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml

from harness_state.capabilities import find_restricted_wave_repos, load_manifest

__all__ = [
    "SUPPORTED_ECOSYSTEMS",
    "DepsCommandRunner",
    "DepsFixResult",
    "build_dependabot_branch_name",
    "bump_pyproject_floor",
    "compare_version_tuples",
    "resolve_verify_command",
    "run_dependabot_fix_alert",
    "sanitize_deps_output",
]

SUPPORTED_ECOSYSTEMS: frozenset[str] = frozenset({"pip", "uv", "npm", "go"})
DEFAULT_DEPS_CMD_TIMEOUT_SECONDS = 300
MAX_FAILURE_LOG_LINES = 80
PEP503_NORMALIZE_RE = re.compile(r"[-_.]+")
BRANCH_SLUG_RE = re.compile(r"[^a-z0-9]+")
VERSION_INT_RE = re.compile(r"\d+")
VERSION_CORE_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(.*)$", re.IGNORECASE)
PRERELEASE_HINT_RE = re.compile(
    r"^(?:[-._]?(?:alpha|beta|rc|pre|dev)(?:[._-]?\d+)?|[-._]?[ab]\d+|-[A-Za-z])",
    re.IGNORECASE,
)
GITHUB_TOKEN_PATTERN_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,})\b")
PR_URL_RE = re.compile(r"(https://github\.com/[^\s]+/pull/(\d+))")
PEP508_FLOOR_RE = re.compile(
    r'^(?P<prefix>\s*["\'])(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)'
    r"(?P<extras>\[[^\]]+\])?(?P<spec>[^\"']*?)(?P<quote>[\"'])(?P<suffix>.*)$"
)
LOWER_BOUND_RE = re.compile(r"(==|>=|~=)\s*([0-9][0-9A-Za-z.]*)")
JUST_VERIFY_RE = re.compile(r"^verify\s*:", re.MULTILINE)


class DepsCommandRunner(Protocol):
    """Protocolo para execução injetável de comandos de atualização e verificação."""

    def __call__(
        self,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str] | None = None,
        timeout: int = DEFAULT_DEPS_CMD_TIMEOUT_SECONDS,
    ) -> subprocess.CompletedProcess[str]:
        """Executa comando e retorna `CompletedProcess[str]`."""
        ...


@dataclass(frozen=True, slots=True)
class DepsFixResult:
    """Resultado estruturado da tentativa determinística de correção de alerta."""

    status: str
    exit_code: int
    branch: str = ""
    pr_url: str = ""
    pr_number: int | None = None
    package: str = ""
    patched_version: str = ""
    ecosystem: str = ""
    failure_log: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializa o resultado em dicionário pronto para JSON."""
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "branch": self.branch,
            "pr_url": self.pr_url,
            "pr_number": self.pr_number,
            "package": self.package,
            "patched_version": self.patched_version,
            "ecosystem": self.ecosystem,
            "failure_log": self.failure_log,
            "detail": self.detail,
        }


def normalize_pep503(name: str) -> str:
    """Normaliza nome de pacote Python conforme PEP 503."""
    return PEP503_NORMALIZE_RE.sub("-", name.strip()).lower()


def build_dependabot_branch_name(alert_number: int, package: str) -> str:
    """Constrói nome seguro de branch `fix/dependabot-<alert>-<slug>`."""
    slug = BRANCH_SLUG_RE.sub("-", package.strip().lower()).strip("-")[:40].rstrip("-")
    return f"fix/dependabot-{alert_number}-{slug or 'pkg'}"


def parse_version_key(version: str) -> tuple[tuple[int, ...], int, str]:
    """Extrai chave comparável `(core, is_final, prerelease)` tratando pre-releases.

    Pre-releases (ex.: `2.3.1rc1`, `7.5.4-beta.1`) são sempre ordenadas abaixo
    da versão final correspondente (`2.3.1`, `7.5.4`).
    """
    cleaned = version.strip().lstrip("vV")
    match = VERSION_CORE_RE.match(cleaned)
    if match is None:
        return (0,), 1, cleaned
    core_nums = tuple(int(part) for part in VERSION_INT_RE.findall(match.group(1)))
    suffix = match.group(2).strip()
    is_prerelease = bool(suffix and PRERELEASE_HINT_RE.search(suffix))
    is_final = 0 if is_prerelease else 1
    return core_nums, is_final, suffix.lower()


def compare_version_tuples(left: str, right: str) -> int:
    """Compara duas versões numéricas retornando -1, 0 ou 1 (fail-closed p/ pre-release)."""
    left_core, left_final, left_suffix = parse_version_key(left)
    right_core, right_final, right_suffix = parse_version_key(right)
    left_parts = list(left_core)
    right_parts = list(right_core)
    max_len = max(len(left_parts), len(right_parts))
    left_parts.extend([0] * (max_len - len(left_parts)))
    right_parts.extend([0] * (max_len - len(right_parts)))
    if left_parts < right_parts:
        return -1
    if left_parts > right_parts:
        return 1
    if left_final != right_final:
        return -1 if left_final < right_final else 1
    if left_final == 0 and left_suffix != right_suffix:
        return -1 if left_suffix < right_suffix else 1
    return 0


def sanitize_deps_output(text: str, max_lines: int = MAX_FAILURE_LOG_LINES) -> str:
    """Mascara tokens GitHub do ambiente/padrões conhecidos e limita linhas."""
    cleaned = text.strip()
    for env_key in ("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_PAT"):
        secret = (os.getenv(env_key) or "").strip()
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, "***")
    cleaned = GITHUB_TOKEN_PATTERN_RE.sub("***", cleaned)
    if max_lines <= 0:
        return cleaned
    lines = cleaned.splitlines()
    return "\n".join(lines[-max_lines:])


def default_deps_runner(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: int = DEFAULT_DEPS_CMD_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """Executa subprocesso não-interativo no diretório do repositório."""
    merged_env = dict(os.environ)
    if env is not None:
        merged_env.update(env)
    merged_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=merged_env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=124,
            stdout="",
            stderr=f"Comando excedeu timeout de {timeout}s.",
        )


def revert_repo_to_base_branch(
    repo_dir: Path,
    base_branch: str,
    runner: DepsCommandRunner,
) -> None:
    """Descarta alterações locais e retorna à branch base limpa."""
    runner(["git", "reset", "--hard"], cwd=repo_dir)
    runner(["git", "clean", "-fd"], cwd=repo_dir)
    runner(["git", "checkout", base_branch], cwd=repo_dir)


def is_repo_restricted_by_manifest(
    spec_hub_dir: Path | None,
    repo_slug: str,
    repo_dir: Path,
) -> bool:
    """Verifica se o repositório alvo está protegido no `manifest.yaml`."""
    if spec_hub_dir is None:
        return False
    manifest_file = spec_hub_dir / "manifest.yaml"
    if not manifest_file.is_file():
        return False
    manifest = load_manifest(manifest_file)
    target = repo_slug.strip() or repo_dir.name
    return bool(find_restricted_wave_repos([target], manifest))


def rewrite_pep508_line(
    line: str,
    norm_package: str,
    patched_version: str,
) -> tuple[str, bool]:
    """Atualiza o piso mínimo de uma dependência Python em uma linha do pyproject."""
    match = PEP508_FLOOR_RE.match(line)
    if match is None:
        return line, False
    if normalize_pep503(match.group("name")) != norm_package:
        return line, False
    spec = match.group("spec")
    bound_match = LOWER_BOUND_RE.search(spec)
    if bound_match is None:
        return line, False
    current_op, current_ver = bound_match.group(1), bound_match.group(2)
    if current_op == ">=" and compare_version_tuples(current_ver, patched_version) >= 0:
        return line, False
    new_bound = f">={patched_version}"
    updated_spec = (
        spec[: bound_match.start()] + new_bound + spec[bound_match.end() :]
    )
    updated_line = (
        f"{match.group('prefix')}{match.group('name')}"
        f"{match.group('extras') or ''}{updated_spec}"
        f"{match.group('quote')}{match.group('suffix')}"
    )
    return updated_line, updated_line != line


def bump_pyproject_floor(
    pyproject_path: Path,
    package: str,
    patched_version: str,
) -> bool:
    """Eleva o piso mínimo de `package` em `pyproject.toml` quando abaixo da correção.

    Args:
        pyproject_path: Caminho absoluto do `pyproject.toml`.
        package: Nome do pacote alvo.
        patched_version: Versão mínima corrigida exigida.

    Returns:
        `True` se alguma linha foi atualizada; `False` caso contrário.
    """
    if not pyproject_path.is_file():
        return False
    norm_pkg = normalize_pep503(package)
    original = pyproject_path.read_text(encoding="utf-8")
    updated_lines: list[str] = []
    changed = False
    for line in original.splitlines(keepends=True):
        ending = "\n" if line.endswith("\n") else ""
        body = line[:-1] if ending else line
        new_body, line_changed = rewrite_pep508_line(body, norm_pkg, patched_version)
        if line_changed:
            changed = True
        updated_lines.append(f"{new_body}{ending}")
    if changed:
        pyproject_path.write_text("".join(updated_lines), encoding="utf-8")
    return changed


def read_uv_lock_version(lock_path: Path, package: str) -> str | None:
    """Lê a versão resolvida de `package` em um arquivo `uv.lock`."""
    if not lock_path.is_file():
        return None
    try:
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    norm_pkg = normalize_pep503(package)
    for entry in data.get("package", []):
        if not isinstance(entry, dict):
            continue
        if normalize_pep503(str(entry.get("name") or "")) == norm_pkg:
            return str(entry.get("version") or "").strip() or None
    return None


def pick_minimum_version(versions: list[str]) -> str | None:
    """Retorna a menor versão encontrada (fail-closed contra cópias vulneráveis)."""
    if not versions:
        return None
    lowest = versions[0]
    for candidate in versions[1:]:
        if compare_version_tuples(candidate, lowest) < 0:
            lowest = candidate
    return lowest


def extract_npm_packages_versions(
    packages: dict[Any, Any], suffix: str
) -> list[str]:
    """Coleta todas as versões de um pacote em `packages` de `package-lock.json`."""
    found: list[str] = []
    for raw_key, entry in packages.items():
        key = str(raw_key)
        is_match = key == suffix or key.endswith(f"/{suffix}")
        if not is_match or not isinstance(entry, dict):
            continue
        ver = str(entry.get("version") or "").strip()
        if ver:
            found.append(ver)
    return found


def read_package_lock_version(lock_path: Path, package: str) -> str | None:
    """Lê a menor versão resolvida de `package` em `package-lock.json` (incluindo aninhadas)."""
    if not lock_path.is_file():
        return None
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    packages = data.get("packages")
    found = (
        extract_npm_packages_versions(packages, f"node_modules/{package}")
        if isinstance(packages, dict)
        else []
    )
    if found:
        return pick_minimum_version(found)
    deps = data.get("dependencies")
    dep_entry = deps.get(package) if isinstance(deps, dict) else None
    if isinstance(dep_entry, dict) and dep_entry.get("version"):
        return str(dep_entry["version"]).strip()
    return None


def read_pnpm_lock_version(lock_path: Path, package: str) -> str | None:
    """Lê a menor versão resolvida de `package` em `pnpm-lock.yaml`."""
    if not lock_path.is_file():
        return None
    try:
        data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    packages = data.get("packages")
    if not isinstance(packages, dict):
        return None
    prefixes = (f"{package}@", f"/{package}@")
    found: list[str] = []
    for raw_key in packages:
        key = str(raw_key)
        for prefix in prefixes:
            if key.startswith(prefix):
                version = key[len(prefix) :].split("(", 1)[0].strip()
                if version:
                    found.append(version)
                break
    return pick_minimum_version(found)


def read_go_mod_version(go_mod_path: Path, package: str) -> str | None:
    """Lê a versão de `package` declarada em `go.mod`."""
    if not go_mod_path.is_file():
        return None
    pattern = re.compile(
        rf"^\s*(?:require\s+)?{re.escape(package)}\s+v?([0-9][^\s]*)",
        re.MULTILINE,
    )
    match = pattern.search(go_mod_path.read_text(encoding="utf-8"))
    return match.group(1).strip() if match else None


def resolve_verify_command(repo_dir: Path, ecosystem: str) -> list[str]:
    """Resolve o comando canônico de verificação do repositório."""
    justfile = repo_dir / "justfile"
    if justfile.is_file():
        text = justfile.read_text(encoding="utf-8")
        if JUST_VERIFY_RE.search(text):
            return ["just", "verify"]
    if ecosystem in ("pip", "uv"):
        return ["uv", "run", "pytest"]
    if ecosystem == "npm":
        if (repo_dir / "pnpm-lock.yaml").is_file():
            return ["pnpm", "test"]
        return ["npm", "test"]
    return ["go", "test", "./..."]


def apply_uv_bump(
    repo_dir: Path,
    package: str,
    patched_version: str,
    manifest_path: str,
    runner: DepsCommandRunner,
) -> tuple[str, str]:
    """Executa bump determinístico para repositórios Python/uv."""
    pyproject = repo_dir / "pyproject.toml"
    uv_lock = repo_dir / "uv.lock"
    if not pyproject.is_file() and not uv_lock.is_file():
        return (
            "unsupported_ecosystem",
            f"Manifesto '{manifest_path or 'requirements.txt'}' sem pyproject.toml/uv.lock.",
        )
    bump_pyproject_floor(pyproject, package, patched_version)
    proc = runner(["uv", "lock", "--upgrade-package", package], cwd=repo_dir)
    if proc.returncode != 0:
        detail = sanitize_deps_output(proc.stderr or proc.stdout)
        return "upgrade_blocked", f"Falha ao executar `uv lock`: {detail}"
    if uv_lock.is_file():
        resolved = read_uv_lock_version(uv_lock, package)
        if resolved is None or compare_version_tuples(resolved, patched_version) < 0:
            return (
                "upgrade_blocked",
                f"uv.lock resolveu `{package}` em `{resolved or 'ausente'}` (< {patched_version}).",
            )
    return "ok", ""


def apply_npm_bump(
    repo_dir: Path,
    package: str,
    patched_version: str,
    runner: DepsCommandRunner,
) -> tuple[str, str]:
    """Executa bump não-invasivo npm/pnpm sem injetar overrides em `package.json`."""
    pnpm_lock = repo_dir / "pnpm-lock.yaml"
    npm_lock = repo_dir / "package-lock.json"
    if pnpm_lock.is_file():
        cmd = ["pnpm", "update", package]
        reader = read_pnpm_lock_version
        lock_file = pnpm_lock
    elif npm_lock.is_file():
        cmd = ["npm", "update", package]
        reader = read_package_lock_version
        lock_file = npm_lock
    else:
        return "unsupported_ecosystem", "Nenhum lockfile npm/pnpm encontrado."

    proc = runner(cmd, cwd=repo_dir)
    if proc.returncode != 0:
        detail = sanitize_deps_output(proc.stderr or proc.stdout)
        return "upgrade_blocked", f"Falha ao executar `{' '.join(cmd)}`: {detail}"
    resolved = reader(lock_file, package)
    if resolved is None or compare_version_tuples(resolved, patched_version) < 0:
        return (
            "upgrade_blocked",
            f"Dependência `{package}` permaneceu em `{resolved or 'ausente'}` (< {patched_version}).",
        )
    return "ok", ""


def apply_go_bump(
    repo_dir: Path,
    package: str,
    patched_version: str,
    runner: DepsCommandRunner,
) -> tuple[str, str]:
    """Executa `go get <pkg>@v<ver>` e `go mod tidy` validando o `go.mod`."""
    go_mod = repo_dir / "go.mod"
    if not go_mod.is_file():
        return "unsupported_ecosystem", "Arquivo go.mod não encontrado."
    get_proc = runner(["go", "get", f"{package}@v{patched_version}"], cwd=repo_dir)
    if get_proc.returncode != 0:
        detail = sanitize_deps_output(get_proc.stderr or get_proc.stdout)
        return "upgrade_blocked", f"Falha em `go get`: {detail}"
    tidy_proc = runner(["go", "mod", "tidy"], cwd=repo_dir)
    if tidy_proc.returncode != 0:
        detail = sanitize_deps_output(tidy_proc.stderr or tidy_proc.stdout)
        return "upgrade_blocked", f"Falha em `go mod tidy`: {detail}"
    resolved = read_go_mod_version(go_mod, package)
    if resolved is None or compare_version_tuples(resolved, patched_version) < 0:
        return (
            "upgrade_blocked",
            f"go.mod resolveu `{package}` em `{resolved or 'ausente'}` (< {patched_version}).",
        )
    return "ok", ""


def apply_ecosystem_bump(
    repo_dir: Path,
    ecosystem: str,
    package: str,
    patched_version: str,
    manifest_path: str,
    runner: DepsCommandRunner,
) -> tuple[str, str]:
    """Despacha o bump determinístico conforme o ecossistema informado."""
    if ecosystem in ("pip", "uv"):
        return apply_uv_bump(repo_dir, package, patched_version, manifest_path, runner)
    if ecosystem == "npm":
        return apply_npm_bump(repo_dir, package, patched_version, runner)
    return apply_go_bump(repo_dir, package, patched_version, runner)


def prepare_dependabot_branch(
    repo_dir: Path,
    base_branch: str,
    branch: str,
    runner: DepsCommandRunner,
) -> tuple[bool, str]:
    """Valida working tree limpa e cria branch dedicada a partir da base."""
    status_proc = runner(["git", "status", "--porcelain"], cwd=repo_dir)
    if status_proc.returncode != 0:
        return False, sanitize_deps_output(status_proc.stderr or status_proc.stdout)
    if status_proc.stdout.strip():
        return False, "Working tree não está limpa antes do bump."
    fetch_proc = runner(["git", "fetch", "origin", base_branch], cwd=repo_dir)
    base_ref = f"origin/{base_branch}" if fetch_proc.returncode == 0 else "HEAD"
    co_proc = runner(["git", "checkout", "-B", branch, base_ref], cwd=repo_dir)
    if co_proc.returncode != 0:
        return False, sanitize_deps_output(co_proc.stderr or co_proc.stdout)
    return True, ""


def commit_push_and_open_pr(
    repo_dir: Path,
    branch: str,
    base_branch: str,
    package: str,
    patched_version: str,
    alert_number: int,
    advisory_id: str,
    alert_url: str,
    runner: DepsCommandRunner,
) -> tuple[str, int | None, str]:
    """Faz commit, push e abre Pull Request via `gh pr create`."""
    title = f"fix(deps): bump {package} to {patched_version} (Dependabot #{alert_number})"
    body_lines = [
        f"Atualização determinística para remediar alerta Dependabot #{alert_number}.",
        f"- **Pacote:** `{package}` -> `{patched_version}`",
    ]
    if advisory_id:
        body_lines.append(f"- **Advisory:** `{advisory_id}`")
    if alert_url:
        body_lines.append(f"- **Alerta:** {alert_url}")
    body_lines.append("\nValidação local executada com sucesso antes da abertura do PR.")

    add_proc = runner(["git", "add", "-A"], cwd=repo_dir)
    if add_proc.returncode != 0:
        return "", None, sanitize_deps_output(add_proc.stderr or add_proc.stdout)
    commit_proc = runner(["git", "commit", "-m", title], cwd=repo_dir)
    if commit_proc.returncode != 0:
        return "", None, sanitize_deps_output(commit_proc.stderr or commit_proc.stdout)
    push_proc = runner(["git", "push", "-u", "origin", branch], cwd=repo_dir)
    if push_proc.returncode != 0:
        return "", None, sanitize_deps_output(push_proc.stderr or push_proc.stdout)
    pr_proc = runner(
        [
            "gh",
            "pr",
            "create",
            "--base",
            base_branch,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            "\n".join(body_lines),
        ],
        cwd=repo_dir,
    )
    if pr_proc.returncode != 0:
        return "", None, sanitize_deps_output(pr_proc.stderr or pr_proc.stdout)
    match = PR_URL_RE.search(pr_proc.stdout or "")
    if match:
        return match.group(1), int(match.group(2)), ""
    return sanitize_deps_output(pr_proc.stdout or "", max_lines=5), None, ""


def make_deps_result(
    status: str,
    exit_code: int,
    package: str,
    patched_version: str,
    ecosystem: str,
    branch: str = "",
    pr_url: str = "",
    pr_number: int | None = None,
    failure_log: str = "",
    detail: str = "",
) -> DepsFixResult:
    """Fábrica compacta de `DepsFixResult` com metadados comuns do alerta."""
    return DepsFixResult(
        status=status,
        exit_code=exit_code,
        branch=branch,
        pr_url=pr_url,
        pr_number=pr_number,
        package=package,
        patched_version=patched_version,
        ecosystem=ecosystem,
        failure_log=failure_log,
        detail=detail,
    )


def run_dependabot_fix_alert(
    repo_dir: Path,
    package: str,
    ecosystem: str,
    patched_version: str,
    alert_number: int,
    *,
    advisory_id: str = "",
    alert_url: str = "",
    manifest_path: str = "",
    base_branch: str = "main",
    spec_hub_dir: Path | None = None,
    repo_slug: str = "",
    runner: DepsCommandRunner | None = None,
) -> DepsFixResult:
    """Executa bump determinístico de pacote para um alerta Dependabot e abre PR.

    Args:
        repo_dir: Diretório local do repositório spoke.
        package: Nome do pacote vulnerável.
        ecosystem: Ecossistema do alerta (`pip`, `uv`, `npm`, `go`).
        patched_version: Versão mínima corrigida.
        alert_number: Número do alerta Dependabot no GitHub.
        advisory_id: Identificador CVE/GHSA opcional.
        alert_url: URL HTML do alerta Dependabot.
        manifest_path: Caminho relativo do manifesto reportado pelo Dependabot.
        base_branch: Branch base para criar a branch de fix e abrir o PR.
        spec_hub_dir: Diretório opcional do spec-hub para checar restrição de fork.
        repo_slug: Slug `owner/repo` opcional para checagem no manifesto.
        runner: Executor injetável de subprocessos (útil em testes).

    Returns:
        `DepsFixResult` com `status="pr_opened"` (exit 0) ou falha para escalação (exit 2).
    """
    eco = ecosystem.strip().lower()
    pkg = package.strip()
    target_ver = patched_version.strip().lstrip("vV")
    active_runner = runner if runner is not None else default_deps_runner

    if is_repo_restricted_by_manifest(spec_hub_dir, repo_slug, repo_dir):
        return make_deps_result(
            "restricted_repo",
            2,
            pkg,
            target_ver,
            eco,
            detail="Repositório protegido pela política upstream-fork/vendor.",
        )
    if eco not in SUPPORTED_ECOSYSTEMS:
        return make_deps_result(
            "unsupported_ecosystem",
            2,
            pkg,
            target_ver,
            eco,
            detail=f"Ecossistema '{eco}' não suporta bump determinístico.",
        )

    branch = build_dependabot_branch_name(alert_number, pkg)
    branch_ok, branch_err = prepare_dependabot_branch(
        repo_dir, base_branch, branch, active_runner
    )
    if not branch_ok:
        return make_deps_result(
            "git_error", 2, pkg, target_ver, eco, branch=branch, detail=branch_err
        )

    bump_status, bump_detail = apply_ecosystem_bump(
        repo_dir, eco, pkg, target_ver, manifest_path, active_runner
    )
    if bump_status != "ok":
        revert_repo_to_base_branch(repo_dir, base_branch, active_runner)
        return make_deps_result(
            bump_status, 2, pkg, target_ver, eco, branch=branch, detail=bump_detail
        )

    diff_proc = active_runner(["git", "status", "--porcelain"], cwd=repo_dir)
    if diff_proc.returncode != 0:
        err_detail = sanitize_deps_output(diff_proc.stderr or diff_proc.stdout)
        revert_repo_to_base_branch(repo_dir, base_branch, active_runner)
        return make_deps_result(
            "git_error",
            2,
            pkg,
            target_ver,
            eco,
            branch=branch,
            detail=f"Falha ao verificar diff via git status: {err_detail}",
        )
    if not diff_proc.stdout.strip():
        active_runner(["git", "checkout", base_branch], cwd=repo_dir)
        return make_deps_result(
            "no_changes",
            2,
            pkg,
            target_ver,
            eco,
            branch=branch,
            detail="Nenhuma alteração gerada após atualização.",
        )

    verify_cmd = resolve_verify_command(repo_dir, eco)
    verify_proc = active_runner(verify_cmd, cwd=repo_dir)
    if verify_proc.returncode != 0:
        combined = f"{verify_proc.stdout or ''}\n{verify_proc.stderr or ''}"
        failure_log = sanitize_deps_output(combined)
        revert_repo_to_base_branch(repo_dir, base_branch, active_runner)
        return make_deps_result(
            "verify_failed",
            2,
            pkg,
            target_ver,
            eco,
            branch=branch,
            failure_log=failure_log,
            detail=f"Verificação {' '.join(verify_cmd)} falhou (exit={verify_proc.returncode}).",
        )

    pr_url, pr_number, pr_err = commit_push_and_open_pr(
        repo_dir,
        branch,
        base_branch,
        pkg,
        target_ver,
        alert_number,
        advisory_id,
        alert_url,
        active_runner,
    )
    if pr_err:
        revert_repo_to_base_branch(repo_dir, base_branch, active_runner)
        return make_deps_result(
            "pr_error", 2, pkg, target_ver, eco, branch=branch, detail=pr_err
        )

    return make_deps_result(
        "pr_opened",
        0,
        pkg,
        target_ver,
        eco,
        branch=branch,
        pr_url=pr_url,
        pr_number=pr_number,
    )
