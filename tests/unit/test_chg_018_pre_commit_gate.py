"""Testes TDD Fail-First do gate determinístico de pre-commit (CHG-018).

O template canônico `catalog/pipeline/hooks/pre-commit` é o artefato instalado em
todos os spokes por `harness init`, portanto é a fonte única de verdade do gate
de pre-commit determinístico: lint, complexidade cognitiva e fronteiras
arquiteturais, com ratchet por referência Git/baseline para não bloquear dívida
pré-existente.

Escopo da onda 0 em `harness-state` (`.harness/spec-lock.json`):
REQ-BL-018-02, REQ-BL-018-03 e REQ-BL-018-04.

Além dos gates em si, o gate de fronteiras arquiteturais só é operante se o
contrato que ele consome (`.harness/sensors/rules/importlinter.ini`) for
provisionado no spoke junto com o hook — caso contrário o hook degrada em
silêncio e o requisito REQ-BL-018-04 fica inerte em todo spoke inicializado.
Os testes `test_installer_provisions_import_linter_contract_for_boundary_gate`,
`test_provisioned_boundary_gate_contract_matches_hook_config_path` e
`test_boundary_contract_template_is_packaged_in_catalog` cobrem exatamente essa
lacuna e são os Fail-First (RED) desta onda.

Um contrato provisionado porém não renderizado (placeholder `{{ROOT_PACKAGES}}`
residual) ou omitido em spokes sem pacote detectável também deixa o gate de
fronteiras inerte; os testes
`test_provisioned_boundary_contract_renders_spoke_root_packages` e
`test_boundary_contract_falls_back_to_normalized_project_name` fecham essa
segunda lacuna do mesmo requisito.

Segunda onda Fail-First (RED) do mesmo gate: as guardas de disponibilidade do
hook eram **fail-open** — ausência do contrato de fronteiras, de `lint-imports`,
do sensor AST, do `complexipy`, do `ruff` ou do `isort` fazia o hook pular o
gate e ainda imprimir "aprovado" (fronteiras/complexidade/lint aprovados sem
qualquer verificação). Os testes
`test_lint_gate_fails_closed_when_linters_unavailable`,
`test_complexity_gate_fails_closed_when_no_runner_available`,
`test_boundary_gate_fails_closed_when_contract_missing` e
`test_boundary_gate_fails_closed_when_tools_unavailable` exigem `exit != 0` em
toda indisponibilidade: um gate que degrada em silêncio não é determinístico e
torna REQ-BL-018-02/03/04 inerte no spoke.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness_state.installer import get_catalog_root, install_module_harness

GATE_COMMANDS = ("ruff check", "isort --check-only", "lint-imports", "ast_sensor.py")

BOUNDARY_CONTRACT_REL = Path(".harness") / "sensors" / "rules" / "importlinter.ini"

ROOT_PACKAGES_PLACEHOLDER = "{{ROOT_PACKAGES}}"

FAIL_CLOSED_ABORT_RE = re.compile(r"\bexit\s+[1-9]\d*\b")

NEGATED_AVAILABILITY_GUARD_RE = re.compile(
    r"!\s*(?:-[fex]\b|command\s+-v\b|\[\[\s*-[fex]\b)"
)


def catalog_pre_commit_hook_path() -> Path:
    """Retorna o caminho do template canônico do hook de pre-commit no catálogo.

    Returns:
        Caminho absoluto do template `pipeline/hooks/pre-commit`.
    """
    return get_catalog_root() / "pipeline" / "hooks" / "pre-commit"


def read_catalog_pre_commit_hook() -> str:
    """Lê o conteúdo do template canônico do hook de pre-commit.

    Returns:
        Conteúdo textual completo do hook de pre-commit do catálogo.
    """
    hook_path = catalog_pre_commit_hook_path()
    assert hook_path.is_file(), (
        "Template canônico do hook de pre-commit ausente no catálogo."
    )
    return hook_path.read_text(encoding="utf-8")


def collect_gate_lines(hook_source: str) -> list[str]:
    """Coleta linhas executáveis do hook que invocam gates determinísticos.

    Args:
        hook_source: Conteúdo textual do hook de pre-commit.

    Returns:
        Lista de linhas não comentadas que invocam lint, complexidade cognitiva
        ou fronteiras arquiteturais.
    """
    return [
        line
        for line in hook_source.splitlines()
        if not line.lstrip().startswith("#")
        and any(command in line for command in GATE_COMMANDS)
    ]


def gate_section(hook_source: str, start_marker: str, end_marker: str) -> list[str]:
    """Extrai as linhas da seção de um gate específico do hook de pre-commit.

    Args:
        hook_source: Conteúdo textual do hook de pre-commit.
        start_marker: Marcador de comentário que abre a seção (ex: `# 4.`).
        end_marker: Marcador de comentário que encerra a seção (ex: `# 5.`).

    Returns:
        Lista de linhas da seção do gate, incluindo a linha do marcador inicial.
    """
    start = hook_source.index(start_marker)
    end = hook_source.index(end_marker, start)
    return hook_source[start:end].splitlines()


def collect_if_block(lines: list[str], start_index: int) -> list[str]:
    """Coleta as linhas do bloco `if ... fi` que inicia em `start_index`.

    Args:
        lines: Linhas do script shell analisado.
        start_index: Índice da linha que abre o bloco `if`.

    Returns:
        Linhas do bloco desde o `if` inicial até o `fi` correspondente.
    """
    depth = 0
    block: list[str] = []
    for line in lines[start_index:]:
        stripped = line.strip()
        if re.match(r"^if\b", stripped):
            depth += 1
        block.append(line)
        if re.match(r"^fi\b", stripped):
            depth -= 1
            if depth <= 0:
                break
    return block


def aborts_commit(block: list[str]) -> bool:
    """Indica se o bloco aborta o commit com código de saída diferente de zero.

    Args:
        block: Linhas de um bloco shell.

    Returns:
        True quando o bloco contém `exit N` com N diferente de zero.
    """
    return any(FAIL_CLOSED_ABORT_RE.search(line) for line in block)


def else_branch_aborts(block: list[str]) -> bool:
    """Indica se o ramo `else` do bloco aborta o commit.

    Args:
        block: Linhas de um bloco `if ... fi`.

    Returns:
        True quando existe `else` cujo corpo contém `exit` diferente de zero.
    """
    for index, line in enumerate(block):
        if line.strip() == "else":
            return aborts_commit(block[index + 1 :])
    return False


def guard_fails_closed(lines: list[str], needle: str) -> bool:
    """Confere se a checagem de disponibilidade de `needle` falha fechado.

    Aceita as duas formas canônicas em shell: guarda negada
    (`if [[ ! -f <needle> ]] ... exit N`) ou checagem positiva com ramo
    `else` que aborta o commit.

    Args:
        lines: Linhas da seção do gate no hook de pre-commit.
        needle: Artefato ou ferramenta cuja disponibilidade é testada.

    Returns:
        True quando a indisponibilidade de `needle` aborta o commit.
    """
    for index, line in enumerate(lines):
        stripped = line.strip()
        if needle not in stripped or not re.match(r"^if\b", stripped):
            continue
        block = collect_if_block(lines, index)
        if NEGATED_AVAILABILITY_GUARD_RE.search(stripped) and aborts_commit(block):
            return True
        if else_branch_aborts(block):
            return True
    return False


def provision_mock_spoke(
    tmp_path: Path,
    source_packages: tuple[str, ...] = (),
) -> Path:
    """Provisiona um spoke Python mínimo via `harness init` e retorna sua raiz.

    Args:
        tmp_path: Diretório temporário do teste.
        source_packages: Pacotes-raiz criados em `src/<pacote>/__init__.py`
            antes do `harness init`, simulando o layout real do spoke.

    Returns:
        Caminho da raiz do spoke provisionado (com `.git/hooks` presente).
    """
    spoke_dir = tmp_path / "mock-spoke"
    spoke_dir.mkdir()
    (spoke_dir / "pyproject.toml").write_text(
        "[project]\nname = 'mock-spoke'\n", encoding="utf-8"
    )
    (spoke_dir / ".git" / "hooks").mkdir(parents=True)
    for package in source_packages:
        package_dir = spoke_dir / "src" / package
        package_dir.mkdir(parents=True)
        (package_dir / "__init__.py").write_text("", encoding="utf-8")
    install_module_harness(spoke_dir, force=True)
    return spoke_dir


@pytest.mark.spec("REQ-BL-018-02")
def test_pre_commit_hook_runs_lint_gate_on_staged_python_files() -> None:
    """Business Rule: o hook de pre-commit determinístico deve executar o gate de lint (ruff e isort) restrito aos arquivos Python staged, bloqueando o commit quando houver violação de estilo."""
    hook_source = read_catalog_pre_commit_hook()

    assert "git diff --cached" in hook_source, (
        "O gate de pre-commit deve operar sobre os arquivos staged do commit."
    )
    assert "ruff check" in hook_source, (
        "Gate de lint (ruff) ausente no hook de pre-commit determinístico."
    )
    assert "isort --check-only" in hook_source, (
        "Gate de lint (isort) ausente no hook de pre-commit determinístico."
    )


@pytest.mark.spec("REQ-BL-018-03")
def test_complexity_gate_uses_ratchet_against_git_reference() -> None:
    """Business Rule: o gate de complexidade cognitiva deve operar em modo ratchet (comparação `--diff` contra referência Git) para reprovar apenas funções novas ou que pioraram, sem bloquear dívida pré-existente."""
    hook_source = read_catalog_pre_commit_hook()

    assert (
        "complexipy" in hook_source or "complexity_sensor.py" in hook_source
    ), "Gate de complexidade cognitiva ausente no hook de pre-commit determinístico."

    ratchet_enabled = re.search(
        r"--diff[=\s]+[\"']?HEAD", hook_source
    ) or re.search(r"DIFF_FLAGS=\([^)]*--diff[^)]*HEAD", hook_source)
    assert ratchet_enabled, (
        "O gate de complexidade deve rodar em modo ratchet (`--diff HEAD`) em vez "
        "de varredura completa, para não bloquear dívida pré-existente."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_pre_commit_hook_enforces_architectural_boundaries() -> None:
    """Business Rule: o hook de pre-commit determinístico deve executar o gate de fronteiras arquiteturais (import-linter contratual e sensor AST) e bloquear importações que violem as fronteiras declaradas."""
    hook_source = read_catalog_pre_commit_hook()

    assert "lint-imports" in hook_source, (
        "Gate de fronteiras arquiteturais (import-linter) ausente no hook de pre-commit."
    )
    assert ".harness/sensors/rules/importlinter.ini" in hook_source, (
        "O gate de fronteiras deve consumir a configuração contratual "
        "`.harness/sensors/rules/importlinter.ini`."
    )
    assert "ast_sensor.py" in hook_source, (
        "Gate de fronteiras arquiteturais (sensor AST) ausente no hook de pre-commit."
    )


@pytest.mark.spec("REQ-BL-018-02")
@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-04")
def test_pre_commit_gates_fail_closed_without_error_masking() -> None:
    """Business Rule: todos os gates determinísticos do pre-commit (lint, complexidade e fronteiras) devem falhar fechado — nenhuma invocação pode mascarar erro com `|| true`, `|| :` ou `|| exit 0` — abortando o commit."""
    hook_source = read_catalog_pre_commit_hook()
    gate_lines = collect_gate_lines(hook_source)

    assert "set -e" in hook_source, (
        "O hook de pre-commit deve abortar na primeira falha (`set -e`)."
    )
    assert len(gate_lines) >= 3, (
        "O hook de pre-commit deve invocar ao menos um gate de cada família "
        "(lint, complexidade cognitiva e fronteiras arquiteturais)."
    )
    for gate_line in gate_lines:
        assert "|| true" not in gate_line, (
            f"Gate mascara falha com '|| true': {gate_line.strip()}"
        )
        assert "|| :" not in gate_line, (
            f"Gate mascara falha com '|| :': {gate_line.strip()}"
        )
        assert "|| exit 0" not in gate_line, (
            f"Gate neutraliza falha com '|| exit 0': {gate_line.strip()}"
        )


@pytest.mark.spec("REQ-BL-018-02")
@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-04")
def test_installer_provisions_deterministic_pre_commit_gate_into_spoke(
    tmp_path: Path,
) -> None:
    """Business Rule: `harness init` deve provisionar o hook de pre-commit com os três gates (lint, complexidade e fronteiras) em `.harness/hooks/` e `.git/hooks/`, executável, garantindo o gate determinístico em qualquer spoke."""
    spoke_dir = provision_mock_spoke(tmp_path)
    git_hooks_dir = spoke_dir / ".git" / "hooks"

    installed_hooks = [
        spoke_dir / ".harness" / "hooks" / "pre-commit",
        git_hooks_dir / "pre-commit",
    ]
    for hook_path in installed_hooks:
        assert hook_path.is_file(), (
            f"Hook de pre-commit não provisionado em {hook_path}."
        )
        assert hook_path.stat().st_mode & 0o111, (
            f"Hook de pre-commit provisionado sem permissão de execução: {hook_path}."
        )
        installed_source = hook_path.read_text(encoding="utf-8")
        for command in GATE_COMMANDS:
            assert command in installed_source, (
                f"Gate '{command}' ausente no hook provisionado em {hook_path}."
            )


@pytest.mark.spec("REQ-BL-018-01")
def test_pre_commit_hook_enforces_lint_gate() -> None:
    """Business Rule: o hook de pre-commit determinístico deve executar o gate de lint (ruff e isort) restrito aos arquivos Python staged, bloqueando o commit quando houver violação de estilo."""
    hook_source = read_catalog_pre_commit_hook()

    assert "ruff check" in hook_source, (
        "O gate de lint (ruff) deve estar presente no hook de pre-commit determinístico para validar estilo de código."
    )
    assert "isort --check-only" in hook_source, (
        "O gate de lint (isort) deve estar presente no hook de pre-commit determinístico para validar importações."
    )


@pytest.mark.spec("REQ-BL-018-05")
def test_pre_commit_hook_uses_baseline_ratchet() -> None:
    """Business Rule: o gate de complexidade cognitiva deve operar em modo baseline ratchet, comparando contra referência de baseline em vez de bloquear dívida pré-existente."""
    hook_source = read_catalog_pre_commit_hook()

    assert ".harness/baseline.json" in hook_source, (
        "O gate deve suportar modo baseline ratchet, referenciando o arquivo .harness/baseline.json para não bloquear dívida pré-existente."
    )


@pytest.mark.spec("REQ-BL-018-02")
def test_lint_gate_is_scoped_to_staged_python_files() -> None:
    """Business Rule: o gate de lint do pre-commit deve analisar exclusivamente os arquivos Python staged do commit — nunca o repositório inteiro — para não bloquear dívida de estilo pré-existente nem arquivos fora do commit."""
    hook_source = read_catalog_pre_commit_hook()

    assert "git diff --cached --name-only" in hook_source, (
        "O gate de lint deve derivar a lista de arquivos do diff staged do commit."
    )
    assert ".py$" in hook_source, (
        "O gate de lint deve restringir a análise a arquivos com extensão .py."
    )
    assert "${#STAGED_PY_ARGS[@]} -gt 0" in hook_source, (
        "O gate de lint deve ser condicional: sem arquivos Python staged, nada é analisado."
    )
    assert 'ruff check "${STAGED_PY_ARGS[@]}"' in hook_source, (
        "O ruff deve ser invocado com os arquivos Python staged como escopo."
    )
    assert 'isort --check-only "${STAGED_PY_ARGS[@]}"' in hook_source, (
        "O isort deve ser invocado com os arquivos Python staged como escopo."
    )


@pytest.mark.spec("REQ-BL-018-03")
def test_complexity_gate_blocks_only_new_or_worsened_functions() -> None:
    """Business Rule: o gate de complexidade cognitiva deve reprovar apenas funções novas ou que pioraram (`--failed` no modo ratchet) e abortar o commit com código de saída diferente de zero."""
    hook_source = read_catalog_pre_commit_hook()

    assert "--failed" in hook_source, (
        "O gate de complexidade deve rodar em modo ratchet (`--failed`), "
        "reprovando apenas funções novas ou que pioraram."
    )
    ratchet_invocations = [
        line
        for line in hook_source.splitlines()
        if "complexipy" in line and line.lstrip().startswith("if ! ")
    ]
    assert ratchet_invocations, (
        "Toda invocação do gate de complexidade deve falhar fechado (`if ! ...`)."
    )
    for invocation in ratchet_invocations:
        assert "--failed" in invocation, (
            f"Invocação do gate de complexidade sem modo ratchet: {invocation.strip()}"
        )

    complexity_block = hook_source[hook_source.index("complexipy") :]
    assert "CX001" in complexity_block, (
        "O gate de complexidade deve reportar a violação (CX001) ao usuário."
    )
    assert "exit 1" in complexity_block, (
        "O gate de complexidade deve abortar o commit (exit 1) ao reprovar."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_architectural_boundary_gate_aborts_commit_on_violation() -> None:
    """Business Rule: uma violação de fronteira arquitetural detectada pelo import-linter ou pelo sensor AST deve abortar o commit, sem degradar em aviso."""
    hook_source = read_catalog_pre_commit_hook()

    assert (
        "if ! lint-imports --config .harness/sensors/rules/importlinter.ini"
        in hook_source
    ), "O gate de fronteiras deve abortar o commit quando o import-linter reprovar."
    assert 'ast_sensor.py "${STAGED_PY_ARGS[@]}"' in hook_source, (
        "O sensor AST deve ser executado sobre os arquivos Python staged."
    )

    boundary_block = hook_source[hook_source.index("lint-imports") :]
    assert "ARCH001" in boundary_block, (
        "O gate de fronteiras deve reportar a violação (ARCH001) ao usuário."
    )
    assert "exit 1" in boundary_block, (
        "O gate de fronteiras deve abortar o commit (exit 1) ao detectar violação."
    )


@pytest.mark.spec("REQ-BL-018-03")
@pytest.mark.spec("REQ-BL-018-05")
def test_complexity_ratchet_prefers_verified_baseline_commit() -> None:
    """Business Rule: o ratchet de complexidade deve resolver a referência de comparação a partir de `.harness/baseline.json` (`verified_commit`) quando disponível, caindo para `HEAD` apenas na ausência da baseline — nunca bloqueando dívida pré-existente."""
    hook_source = read_catalog_pre_commit_hook()

    assert re.search(
        r"verified_commit[^\n]*\.harness/baseline\.json", hook_source
    ), (
        "O gate deve extrair o commit de referência (`verified_commit`) de "
        "`.harness/baseline.json`."
    )
    assert 'DIFF_FLAGS=(--diff "$BASELINE_REF")' in hook_source, (
        "O gate de complexidade deve usar o commit de baseline como referência do ratchet."
    )
    assert "DIFF_FLAGS=(--diff HEAD)" in hook_source, (
        "O gate de complexidade deve cair para HEAD quando a baseline não estiver disponível."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_installer_provisions_import_linter_contract_for_boundary_gate(
    tmp_path: Path,
) -> None:
    """Business Rule: `harness init` deve provisionar o contrato de fronteiras arquiteturais (`.harness/sensors/rules/importlinter.ini`) em todo spoke inicializado — sem esse contrato o gate de fronteiras do pre-commit é silenciosamente ignorado e o requisito não é exigível."""
    spoke_dir = provision_mock_spoke(tmp_path)
    contract_path = spoke_dir / BOUNDARY_CONTRACT_REL

    assert contract_path.is_file(), (
        "Contrato de fronteiras não provisionado em "
        f"'{BOUNDARY_CONTRACT_REL.as_posix()}' pelo `harness init`: o gate de "
        "fronteiras do pre-commit fica inerte no spoke."
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    assert "[importlinter]" in contract_text, (
        "O contrato provisionado deve declarar a seção `[importlinter]` "
        "consumida pelo import-linter."
    )
    assert re.search(r"root_package", contract_text), (
        "O contrato provisionado deve declarar `root_packages` para que o "
        "import-linter resolva os pacotes do spoke."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_provisioned_boundary_gate_contract_matches_hook_config_path(
    tmp_path: Path,
) -> None:
    """Business Rule: o caminho de configuração consumido pelo gate de fronteiras no hook instalado deve existir no spoke provisionado, garantindo que o import-linter execute de fato em vez de ser pulado por ausência de contrato."""
    spoke_dir = provision_mock_spoke(tmp_path)
    hook_path = spoke_dir / ".harness" / "hooks" / "pre-commit"
    hook_source = hook_path.read_text(encoding="utf-8")

    config_match = re.search(r"--config\s+(\S*importlinter\.ini)", hook_source)
    assert config_match, (
        "O hook instalado deve invocar o import-linter com `--config` apontando "
        "para o contrato de fronteiras do spoke."
    )
    contract_rel = config_match.group(1)
    assert (spoke_dir / contract_rel).is_file(), (
        f"O hook instalado consome '{contract_rel}', mas o `harness init` não "
        "provisiona esse contrato no spoke."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_boundary_contract_template_is_packaged_in_catalog() -> None:
    """Business Rule: o template canônico do contrato de fronteiras deve ser empacotado no catálogo do harness, para que `harness init` o provisione também em instalação global (`uv tool install`), sem depender do repositório de origem."""
    packaged_contracts = sorted(get_catalog_root().rglob("importlinter.ini"))

    assert packaged_contracts, (
        "Template canônico do contrato de fronteiras (`importlinter.ini`) ausente "
        "no catálogo empacotado: `harness init` não conseguiria provisioná-lo."
    )
    contract_source = packaged_contracts[0].read_text(encoding="utf-8")
    assert "[importlinter]" in contract_source, (
        "O template canônico do contrato deve declarar a seção `[importlinter]`."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_provisioned_boundary_contract_renders_spoke_root_packages(
    tmp_path: Path,
) -> None:
    """Business Rule: o contrato de fronteiras provisionado por `harness init` deve renderizar o placeholder de pacotes-raiz a partir do layout real do spoke — um placeholder residual (`{{ROOT_PACKAGES}}`) impede o import-linter de resolver o pacote e torna o gate de fronteiras inerte."""
    spoke_dir = provision_mock_spoke(tmp_path, source_packages=("mock_spoke",))
    contract_path = spoke_dir / BOUNDARY_CONTRACT_REL

    assert contract_path.is_file(), (
        "Contrato de fronteiras não provisionado em spoke com pacote em `src/`: "
        "o gate de fronteiras do pre-commit fica inerte."
    )
    contract_text = contract_path.read_text(encoding="utf-8")

    assert ROOT_PACKAGES_PLACEHOLDER not in contract_text, (
        "Placeholder `{{ROOT_PACKAGES}}` não renderizado no contrato de "
        "fronteiras provisionado: o import-linter não resolveria o pacote do "
        "spoke e o gate de fronteiras ficaria inerte."
    )
    assert re.search(r"root_packages\s*=\s*\n\s*mock_spoke\b", contract_text), (
        "O contrato provisionado deve declarar `root_packages` com o pacote-raiz "
        "real detectado no layout `src/` do spoke."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_boundary_contract_falls_back_to_normalized_project_name(
    tmp_path: Path,
) -> None:
    """Business Rule: mesmo em spoke sem pacote Python detectável, `harness init` deve provisionar o contrato de fronteiras com o nome do projeto normalizado (`-`/`.` → `_`) — nunca omitir o contrato e deixar o gate de fronteiras inerte."""
    spoke_dir = provision_mock_spoke(tmp_path)
    contract_path = spoke_dir / BOUNDARY_CONTRACT_REL

    assert contract_path.is_file(), (
        "Contrato de fronteiras ausente em spoke sem pacote detectável: o gate "
        "de fronteiras ficaria inerte."
    )
    contract_text = contract_path.read_text(encoding="utf-8")
    assert ROOT_PACKAGES_PLACEHOLDER not in contract_text, (
        "Placeholder `{{ROOT_PACKAGES}}` não renderizado no contrato de fronteiras."
    )
    assert re.search(r"root_packages\s*=\s*\n\s*mock_spoke\b", contract_text), (
        "Sem pacotes detectáveis, o contrato deve cair para o nome do projeto "
        "normalizado (`mock-spoke` -> `mock_spoke`)."
    )


@pytest.mark.spec("REQ-BL-018-02")
def test_lint_gate_fails_closed_when_linters_unavailable() -> None:
    """Business Rule: o gate de lint do pre-commit determinístico não pode ser silenciosamente ignorado — quando nem `ruff` nem `isort` puderem ser resolvidos no ambiente, o hook deve abortar o commit (`exit` diferente de zero) em vez de seguir sem lint."""
    lint_lines = gate_section(read_catalog_pre_commit_hook(), "# 3.", "# 4.")

    for linter in ("ruff", "isort"):
        assert guard_fails_closed(lint_lines, linter), (
            f"O gate de lint degrada em silêncio quando '{linter}' não está "
            "disponível: a checagem de disponibilidade precisa abortar o commit "
            "(`exit` diferente de zero), nunca pular o gate e seguir adiante."
        )


@pytest.mark.spec("REQ-BL-018-03")
def test_complexity_gate_fails_closed_when_no_runner_available() -> None:
    """Business Rule: sem `complexipy` (nem sensor de complexidade equivalente) executável no spoke, o gate de complexidade não pode declarar aprovação em silêncio — o hook deve abortar o commit com código de saída diferente de zero."""
    complexity_lines = gate_section(read_catalog_pre_commit_hook(), "# 4.", "# 5.")

    assert guard_fails_closed(complexity_lines, "complexipy"), (
        "O gate de complexidade degrada em silêncio quando 'complexipy' não está "
        "disponível: a checagem de disponibilidade precisa abortar o commit "
        "(`exit` diferente de zero) em vez de imprimir aprovação sem verificar nada."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_boundary_gate_fails_closed_when_contract_missing() -> None:
    """Business Rule: a ausência do contrato `.harness/sensors/rules/importlinter.ini` no spoke não pode fazer o gate de fronteiras ser silenciosamente ignorado — o hook deve abortar o commit, pois um gate que pula a checagem e ainda imprime "fronteiras aprovadas" torna REQ-BL-018-04 inerte."""
    boundary_lines = gate_section(read_catalog_pre_commit_hook(), "# 5.", "# 6.")

    assert guard_fails_closed(boundary_lines, "importlinter.ini"), (
        "O gate de fronteiras degrada em silêncio quando o contrato "
        "`.harness/sensors/rules/importlinter.ini` está ausente: a checagem de "
        "existência do contrato precisa abortar o commit (`exit` diferente de "
        "zero), nunca pular o import-linter e seguir para o sucesso."
    )


@pytest.mark.spec("REQ-BL-018-04")
def test_boundary_gate_fails_closed_when_tools_unavailable() -> None:
    """Business Rule: quando o `lint-imports` ou o sensor AST não puderem ser resolvidos no spoke, o gate de fronteiras arquiteturais deve abortar o commit (fail closed) em vez de declarar fronteiras aprovadas sem tê-las verificado."""
    boundary_lines = gate_section(read_catalog_pre_commit_hook(), "# 5.", "# 6.")

    assert guard_fails_closed(boundary_lines, "lint-imports"), (
        "O gate de fronteiras degrada em silêncio quando 'lint-imports' não "
        "está disponível: a checagem de disponibilidade precisa abortar o commit "
        "(`exit` diferente de zero) em vez de pular o contrato de fronteiras."
    )
    assert guard_fails_closed(boundary_lines, "ast_sensor.py"), (
        "O gate de fronteiras degrada em silêncio quando o sensor AST "
        "(`ast_sensor.py`) não pode ser executado: a checagem de disponibilidade "
        "precisa abortar o commit (`exit` diferente de zero) em vez de pular a "
        "verificação de fronteiras."
    )
