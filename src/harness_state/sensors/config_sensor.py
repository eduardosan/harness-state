"""Sensor determinístico de higiene de configuração e proteção 12-Factor (SPEC-CFG-01).

Bloqueia terminantemente:
* ``CFG001``: Arquivo de configuração proibido (.env, config.yaml, etc.).
* ``CFG002``: Hosts, URLs ou IPs reais corporativos no código de produção.
* ``CFG003``: Configurações, hosts ou credenciais de sistemas reais em testes.
  Testes DEVEM usar valores puramente genéricos (ex: mock-service).
* ``CFG004``: Tokens ou chaves de API secretas com formato real hardcoded.

A saída segue o formato padronizado (arquivo:linha:coluna: CODIGO mensagem)
para consumo direto pelo format_feedback.sh e verificação canônica just verify.
"""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from harness_state.sensors.config_git_filter import (
    get_git_tracked_files,
    is_ignored_by_git,
    is_tracked_by_git,
    parse_gitignore_rules,
    read_ignore_file_rules,
    should_skip_git_ignored_file,
)

__all__ = [
    "ConfigViolation",
    "build_forbidden_file_violation",
    "check_forbidden_files",
    "find_forbidden_pattern_matches",
    "get_git_tracked_files",
    "is_ignored_by_git",
    "is_prompt_file",
    "is_scannable_config_file",
    "is_test_file",
    "is_tracked_by_git",
    "main",
    "parse_gitignore_rules",
    "read_ignore_file_rules",
    "run_config_sensor",
    "scan_file_for_config_violations",
    "scan_line_for_config_violations",
    "should_inspect_forbidden_candidate",
    "should_skip_git_ignored_file",
]

FORBIDDEN_FILE_PATTERNS = [
    ".env",
    ".env.local",
    ".env.production",
    ".env.staging",
    ".env.development",
    "*.env",
    "config.yaml",
    "config.yml",
    "config.json",
    ".harness/config.yaml",
    ".harness/config.yml",
    ".harness/*.yaml",
    ".harness/*.yml",
]

# Padrões de domínios corporativos e de produção reais
REAL_DOMAINS_PATTERN = re.compile(
    r"\b(?:https?://)?(?:[a-zA-Z0-9-]+\.)*(?:paralax\.ia\.br|eduardosan\.com|for\.mat\.br)\b",
    re.IGNORECASE,
)

# Padrões de IPs de infraestrutura de produção/staging (RFC1918 específicos ou públicos)
REAL_IPS_PATTERN = re.compile(
    r"\b(?:https?://)?(?:192\.168\.20\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)

# Chaves de API e segredos estruturados
REAL_SECRET_PATTERNS = [
    re.compile(r"\bAIzaSy[A-Za-z0-9_-]{33}\b"),  # Google Cloud / Gemini API Key
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b"),  # Anthropic API Key
    re.compile(r"\bsk-lf-[A-Za-z0-9_-]{20,}\b"),  # Langfuse Secret Key
    re.compile(r"\bghp_[A-Za-z0-9]{36}\b"),  # GitHub Personal Access Token
    re.compile(r"\bgho_[A-Za-z0-9]{36}\b"),  # GitHub OAuth Access Token
    re.compile(r"\bsk-proj-[A-Za-z0-9_-]{40,}\b"),  # OpenAI Project Key
]

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    ".env",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "templates",
}

SCANNABLE_EXTENSIONS = {
    ".py",
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".ini",
    ".ts",
    ".js",
    ".go",
    ".rb",
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".ps1",
    ".dockerfile",
    ".dockerignore",
}

EXCLUDED_FILENAMES = {
    "config_sensor.py",
    "test_config_sensor.py",
    "pyproject.toml",
}

EXCLUDED_PROMPT_DIRS = {"prompt", "prompts"}

@dataclass(slots=True)
class ConfigViolation:
    """Violação de higiene de configuração.

    Attributes:
        file_path: Caminho do arquivo analisado.
        line_number: Linha onde a violação foi detectada.
        col_number: Coluna aproximada da violação.
        code: Código identificador da regra (CFG001, CFG002, etc.).
        message: Mensagem explicativa da violação.
    """

    file_path: Path
    line_number: int
    col_number: int
    code: str
    message: str

    def format_output(self) -> str:
        """Formata a violação no padrão consumível por format_feedback.sh."""
        return (
            f"{self.file_path}:{self.line_number}:{self.col_number}: "
            f"{self.code} {self.message}"
        )

def build_forbidden_file_violation(
    match: Path,
    rel_path: Path,
    root_dir: Path,
    git_present: bool,
) -> ConfigViolation | None:
    """Cria uma violação CFG001 para um arquivo proibido se aplicável."""
    if not git_present:
        return ConfigViolation(
            file_path=rel_path,
            line_number=1,
            col_number=1,
            code="CFG001",
            message=(
                f"Arquivo proibido '{rel_path}' detectado no repositório. "
                "Padrão 12-Factor exige configuração via variáveis de ambiente."
            ),
        )

    if is_tracked_by_git(match, root_dir):
        return ConfigViolation(
            file_path=rel_path,
            line_number=1,
            col_number=1,
            code="CFG001",
            message=(
                f"Arquivo proibido '{rel_path}' rastreado no Git. "
                "Padrão 12-Factor exige variáveis de ambiente. "
                "Remova com 'git rm --cached' e ignore no .gitignore."
            ),
        )

    if not is_ignored_by_git(match, root_dir):
        return ConfigViolation(
            file_path=rel_path,
            line_number=1,
            col_number=1,
            code="CFG001",
            message=(
                f"Arquivo proibido '{rel_path}' não ignorado "
                "no .gitignore. Adicione ao .gitignore para não "
                "permitir envio de configuração para o git."
            ),
        )

    return None

def find_forbidden_pattern_matches(root_dir: Path, pattern: str) -> list[Path]:
    """Busca arquivos correspondentes a um padrão proibido na raiz ou árvore."""
    if "/" in pattern:
        return list(root_dir.glob(pattern))
    return list(root_dir.glob(pattern)) + list(root_dir.rglob(pattern))

def should_inspect_forbidden_candidate(
    match: Path,
    root_dir: Path,
    seen_paths: set[Path],
) -> Path | None:
    """Retorna o caminho relativo caso o arquivo candidato deva ser inspecionado."""
    if not match.is_file():
        return None
    rel_path = match.relative_to(root_dir)
    if rel_path in seen_paths:
        return None
    if any(part in IGNORED_DIRS for part in rel_path.parts[:-1]):
        return None
    seen_paths.add(rel_path)
    return rel_path

def check_forbidden_files(root_dir: Path) -> list[ConfigViolation]:
    """Varre a raiz e subdiretórios procurando por arquivos proibidos de configuração."""
    violations: list[ConfigViolation] = []
    seen_paths: set[Path] = set()
    git_present = (root_dir / ".git").exists()

    for pattern in FORBIDDEN_FILE_PATTERNS:
        for match in find_forbidden_pattern_matches(root_dir, pattern):
            rel_path = should_inspect_forbidden_candidate(match, root_dir, seen_paths)
            if rel_path is None:
                continue
            violation = build_forbidden_file_violation(
                match, rel_path, root_dir, git_present
            )
            if violation is not None:
                violations.append(violation)
    return violations

def is_test_file(rel_path: Path) -> bool:
    """Verifica se o arquivo pertence à suíte ou diretório de testes."""
    parts = rel_path.parts
    if "tests" in parts or "test" in parts or "spec" in parts:
        return True
    fname = rel_path.name
    return fname.startswith("test_") or fname.endswith("_test.py")

def scan_line_for_config_violations(
    line: str,
    idx: int,
    rel_path: Path,
    in_test: bool,
) -> list[ConfigViolation]:
    """Inspeciona uma única linha em busca de segredos, domínios ou IPs corporativos."""
    line_violations: list[ConfigViolation] = []
    for secret_pattern in REAL_SECRET_PATTERNS:
        match = secret_pattern.search(line)
        if match:
            line_violations.append(
                ConfigViolation(
                    file_path=rel_path,
                    line_number=idx,
                    col_number=match.start() + 1,
                    code="CFG004",
                    message=(
                        "Chave de API secreta real hardcoded detectada. "
                        "Segredos devem ser injetados exclusivamente via "
                        "variáveis de ambiente."
                    ),
                )
            )

    for match in REAL_DOMAINS_PATTERN.finditer(line):
        line_num = idx
        col_num = match.start() + 1
        matched_text = match.group(0)
        code = "CFG003" if in_test else "CFG002"
        msg = (
            f"Host corporativo real '{matched_text}' em teste. "
            "Testes DEVEM usar configurações genéricas (ex: "
            "http://mock-service, http://localhost:8080) "
            "não rastreáveis a sistemas reais."
            if in_test
            else f"Domínio real '{matched_text}' hardcoded no código. "
            "Utilize variáveis de ambiente injetadas via ArgoCD/K8s."
        )
        line_violations.append(
            ConfigViolation(
                file_path=rel_path,
                line_number=line_num,
                col_number=col_num,
                code=code,
                message=msg,
            )
        )

    for match in REAL_IPS_PATTERN.finditer(line):
        line_num = idx
        col_num = match.start() + 1
        matched_text = match.group(0)
        code = "CFG003" if in_test else "CFG002"
        msg = (
            f"IP de infraestrutura real '{matched_text}' em teste. "
            "Testes DEVEM usar hosts genéricos (ex: 127.0.0.1)."
            if in_test
            else f"IP de infraestrutura real '{matched_text}' no código. "
            "Utilize variáveis de ambiente configuradas externamente."
        )
        line_violations.append(
            ConfigViolation(
                file_path=rel_path,
                line_number=line_num,
                col_number=col_num,
                code=code,
                message=msg,
            )
        )

    return line_violations

def scan_file_for_config_violations(
    file_path: Path, root_dir: Path
) -> list[ConfigViolation]:
    """Analisa o conteúdo de um arquivo individual em busca de configurações reais."""
    violations: list[ConfigViolation] = []
    try:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return violations

    rel_path = file_path.relative_to(root_dir)
    in_test = is_test_file(rel_path)

    for idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        violations.extend(scan_line_for_config_violations(line, idx, rel_path, in_test))

    return violations

def is_prompt_file(file_path: Path) -> bool:
    """Verifica se o arquivo pertence a prompts ou testes de prompts."""
    if any(part.lower() in EXCLUDED_PROMPT_DIRS for part in file_path.parts[:-1]):
        return True
    return "prompt" in file_path.stem.lower()

def is_scannable_config_file(file_path: Path) -> bool:
    """Verifica se um arquivo deve ser inspecionado pelo sensor de configuração."""
    if file_path.suffix not in SCANNABLE_EXTENSIONS:
        return False
    if file_path.name in EXCLUDED_FILENAMES:
        return False
    return not is_prompt_file(file_path)

def run_config_sensor(root_dir: Path) -> list[ConfigViolation]:
    """Executa varredura completa de higiene de configuração no repositório."""
    violations: list[ConfigViolation] = []
    violations.extend(check_forbidden_files(root_dir))
    git_present = (root_dir / ".git").exists()
    tracked_files = get_git_tracked_files(root_dir) if git_present else set()

    for current_root, dirs, files in os.walk(root_dir):
        dirs[:] = [
            d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".git")
        ]
        curr_path = Path(current_root)
        for fname in files:
            file_path = curr_path / fname
            if not is_scannable_config_file(file_path):
                continue
            if should_skip_git_ignored_file(
                file_path, root_dir, tracked_files, git_present
            ):
                continue
            violations.extend(scan_file_for_config_violations(file_path, root_dir))

    return violations

def main() -> int:
    """Ponto de entrada para execução CLI do sensor de configuração."""
    target_dir = (
        Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd().resolve()
    )
    violations = run_config_sensor(target_dir)

    for violation in violations:
        print(violation.format_output())

    return 1 if violations else 0

if __name__ == "__main__":
    sys.exit(main())
