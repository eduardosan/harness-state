"""Sensor AST das specs Python Fluente (SPEC-PY-00).

Verifica regras que o ``ruff`` nao cobre:

* ``PYF000``: arquivo com erro de sintaxe.
* ``PYF001``: funcao definida dentro de outra funcao, exceto o ``wrapper``
  de um decorador simples que usa ``functools.wraps``.
* ``PYF002``: classe que herda diretamente de ``dict``, ``list`` ou ``set``.
  Os metodos desses tipos, implementados em C, ignoram as sobrescritas
  (Python Fluente, secao 14.3); use ``UserDict``, ``UserList`` ou composicao.
  ``str`` fica de fora de proposito, por causa do padrao ``class C(str, Enum)``.
* ``PYF003``: ``raise TypeError`` dentro de operador aritmetico ou de
  comparacao, que deveria retornar ``NotImplemented``.
* ``PYF004``: argumentos padrao mutaveis (list, dict, set) sao proibidos.
* ``PYF005``: blocos try...except aninhados sao proibidos.
* ``PYF006``: e proibido envolver imports em blocos try...except.
* ``PYF007``: prefixo '_' e estritamente proibido fora de classes.
* ``PYF008``: imports locais dentro de funcoes/metodos sao proibidos
  (PEP 8 / ``PLC0415``); excecoes justificadas contra diretivas PEP exigem
  ``# noqa: PYF008`` (ou ``# noqa: PLC0415``) validado pelo revisor.

A saida segue o formato do ``ruff`` (``arquivo:linha:coluna: CODIGO mensagem``)
para ser interpretada pelo ``format_feedback.sh``.
"""

import ast
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_BASES = frozenset({"dict", "list", "set"})

ARITHMETIC_NAMES = (
    "add",
    "sub",
    "mul",
    "truediv",
    "floordiv",
    "mod",
    "divmod",
    "matmul",
    "pow",
    "and",
    "or",
    "xor",
    "lshift",
    "rshift",
)

COMPARISON_DUNDERS = frozenset(
    {"__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__"}
)

OPERATOR_DUNDERS = COMPARISON_DUNDERS | frozenset(
    f"__{prefix}{name}__" for name in ARITHMETIC_NAMES for prefix in ("", "r", "i")
)


@dataclass(frozen=True)
class Violation:
    """Violacao de uma regra do sensor.

    Attributes:
        rule: Codigo da regra (ex: ``PYF001``).
        line: Linha do codigo infrator, a partir de 1.
        column: Coluna do codigo infrator, a partir de 1.
        message: Descricao prescritiva da correcao.
    """

    rule: str
    line: int
    column: int
    message: str


def is_wraps_decorator(decorator: ast.expr) -> bool:
    """Indica se um decorador e uma chamada a ``functools.wraps``.

    Args:
        decorator: No de AST do decorador.

    Returns:
        True para ``@wraps(...)`` e ``@functools.wraps(...)``.
    """
    if not isinstance(decorator, ast.Call):
        return False
    func = decorator.func
    if isinstance(func, ast.Name):
        return func.id == "wraps"
    if isinstance(func, ast.Attribute):
        return (
            func.attr == "wraps"
            and isinstance(func.value, ast.Name)
            and func.value.id == "functools"
        )
    return False


def raises_type_error(node: ast.Raise) -> bool:
    """Indica se um ``raise`` levanta ``TypeError``.

    Args:
        node: No de AST do ``raise``.

    Returns:
        True para ``raise TypeError`` e ``raise TypeError(...)``.
    """
    exc = node.exc
    if isinstance(exc, ast.Call):
        exc = exc.func
    return isinstance(exc, ast.Name) and exc.id == "TypeError"


def has_function_ancestor(parent_map: dict[ast.AST, ast.AST], node: ast.AST) -> bool:
    """Indica se o no esta aninhado (transitivamente) dentro de uma funcao.

    Args:
        parent_map: Mapa filho -> pai construido sobre a arvore AST.
        node: No de AST a partir do qual subir a arvore.

    Returns:
        True quando algum ancestral e FunctionDef ou AsyncFunctionDef.
    """
    current = parent_map.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return True
        current = parent_map.get(current)
    return False


def is_dunder_name(name: str) -> bool:
    """Indica se o nome segue o convenio dunder ('__x__') de protocolo Python.

    Args:
        name: Nome de identificador a classificar.

    Returns:
        True para nomes cercados por duplos underscores (ex: ``__all__``).
    """
    return name.startswith("__") and name.endswith("__")


def private_prefixed(name: str) -> bool:
    """Indica se o nome usa o prefixo privado '_' alvo da regra PYF007.

    Convenções dunder (``__all__``, ``__getattr__``) sao protocolos de
    linguagem e ficam de fora: o alvo e o prefixo reservado a membros
    privados de classe usado fora de classes.

    Args:
        name: Nome de identificador a classificar.

    Returns:
        True quando inicia com '_' sem ser dunder.
    """
    return name.startswith("_") and not is_dunder_name(name)


def pyf007_violation(line: int, col_offset: int) -> Violation:
    """Constrói a violação PYF007 (prefixo '_' fora de classe).

    Args:
        line: Linha da definição infratora (a partir de 1).
        col_offset: Coluna base zero do nó infrator.

    Returns:
        Violation pronta para ser anexada à lista de resultados.
    """
    return Violation(
        rule="PYF007",
        line=line,
        column=col_offset + 1,
        message=(
            "Prefixo '_' e reservado para membros privados de classe. "
            "Remova o underscore ou mova para dentro de uma classe."
        ),
    )


def has_pyf008_noqa(lines: list[str], lineno: int) -> bool:
    """Indica se a linha contem supressao explicita `# noqa:` para PYF008/PLC0415.

    Args:
        lines: Linhas do codigo fonte original.
        lineno: Numero da linha (1-indexed).

    Returns:
        True quando houver `# noqa:` contendo PYF008 ou PLC0415.
    """
    if lineno < 1 or lineno > len(lines):
        return False
    line_text = lines[lineno - 1]
    if "# noqa:" not in line_text:
        return False
    comment_tail = line_text.split("# noqa:", 1)[1].upper()
    return "PYF008" in comment_tail or "PLC0415" in comment_tail


def check_pyf001_nested_functions(
    node: ast.AST, parent_map: dict[ast.AST, ast.AST]
) -> list[Violation]:
    """Detecta funcoes aninhadas proibidas (PYF001).

    Inspeciona filhos diretos de ``FunctionDef`` / ``AsyncFunctionDef`` para
    nao duplicar violacoes de netos. A excecao cobre apenas o ``wrapper`` com
    ``functools.wraps`` em um decorador de nivel de modulo.

    Args:
        node: No AST atual.
        parent_map: Mapa filho -> pai da arvore AST.

    Returns:
        Violacoes PYF001 encontradas no no.
    """
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    violations: list[Violation] = []
    for child in node.body:
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        is_wraps_wrapper = any(
            is_wraps_decorator(dec) for dec in child.decorator_list
        )
        if is_wraps_wrapper and not has_function_ancestor(parent_map, node):
            continue
        violations.append(
            Violation(
                rule="PYF001",
                line=child.lineno,
                column=child.col_offset + 1,
                message=(
                    "Funcao definida dentro de outra funcao. "
                    "Use functools.wraps para decoradores ou extraia para o nivel do modulo."
                ),
            )
        )
    return violations


def check_pyf002_builtin_subclasses(node: ast.AST) -> list[Violation]:
    """Detecta heranca direta de colecoes builtin (PYF002).

    Args:
        node: No AST atual.

    Returns:
        Violacoes PYF002 encontradas no no.
    """
    if not isinstance(node, ast.ClassDef):
        return []
    return [
        Violation(
            rule="PYF002",
            line=node.lineno,
            column=node.col_offset + 1,
            message=(
                f"Classe herda diretamente de {base.id}. "
                "Os metodos desses tipos, implementados em C, ignoram as "
                "sobrescritas; use UserDict, UserList ou composicao."
            ),
        )
        for base in node.bases
        if isinstance(base, ast.Name) and base.id in FORBIDDEN_BASES
    ]


def check_pyf003_operator_type_error(node: ast.AST) -> list[Violation]:
    """Detecta ``raise TypeError`` em operadores especiais (PYF003).

    Args:
        node: No AST atual.

    Returns:
        Violacoes PYF003 encontradas no no.
    """
    if (
        not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        or node.name not in OPERATOR_DUNDERS
    ):
        return []
    return [
        Violation(
            rule="PYF003",
            line=child.lineno,
            column=child.col_offset + 1,
            message=(
                "Levantar TypeError em operador impede "
                "o operador reflexo; retorne NotImplemented."
            ),
        )
        for child in ast.walk(node)
        if isinstance(child, ast.Raise) and raises_type_error(child)
    ]


def check_pyf004_mutable_defaults(node: ast.AST) -> list[Violation]:
    """Detecta argumentos padrao mutaveis em funcoes/metodos (PYF004).

    Args:
        node: No AST atual.

    Returns:
        Violacoes PYF004 encontradas no no.
    """
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    return [
        Violation(
            rule="PYF004",
            line=node.lineno,
            column=node.col_offset + 1,
            message=(
                "Argumento padrao mutavel (list, dict, set). "
                "Use None como padrao e crie o objeto dentro da funcao."
            ),
        )
        for default in node.args.defaults
        if isinstance(default, (ast.List, ast.Dict, ast.Set))
    ]


def check_pyf005_nested_try(node: ast.AST) -> list[Violation]:
    """Detecta blocos ``try...except`` aninhados (PYF005).

    Args:
        node: No AST atual.

    Returns:
        Violacao PYF005 (no maximo uma por bloco ``try`` externo).
    """
    if not isinstance(node, ast.Try):
        return []
    for child in ast.walk(node):
        if child is not node and isinstance(child, ast.Try):
            return [
                Violation(
                    rule="PYF005",
                    line=child.lineno,
                    column=child.col_offset + 1,
                    message=(
                        "Blocos try...except aninhados sao proibidos. "
                        "Use um unico bloco try com multiplos except."
                    ),
                )
            ]
    return []


def check_pyf006_try_imports(node: ast.AST) -> list[Violation]:
    """Detecta imports dentro de blocos ``try...except`` (PYF006).

    Cobre ``body``, ``handlers``, ``orelse`` e ``finalbody``.

    Args:
        node: No AST atual.

    Returns:
        Violacao PYF006 (no maximo uma por bloco ``try``).
    """
    if not isinstance(node, ast.Try):
        return []
    try_body_stmts = [
        *node.body,
        *(stmt for handler in node.handlers for stmt in handler.body),
        *node.orelse,
        *node.finalbody,
    ]
    for stmt in try_body_stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            return [
                Violation(
                    rule="PYF006",
                    line=stmt.lineno,
                    column=stmt.col_offset + 1,
                    message=(
                        "Imports dentro de try-except sao proibidos. "
                        "Use importlib.util.find_spec para imports condicionais."
                    ),
                )
            ]
    return []


def check_pyf007_leading_underscore(
    node: ast.AST,
    in_class: bool,
    in_function: bool,
) -> list[Violation]:
    """Detecta prefixo '_' fora de classes (PYF007).

    Nomes dunder (``__x__``) sao protocolos de linguagem e sao ignorados;
    ``Assign``/``AnnAssign`` so contam em escopo de modulo.

    Args:
        node: No AST atual.
        in_class: True se o pai direto e uma definicao de classe.
        in_function: True se ha ancestral FunctionDef/AsyncFunctionDef.

    Returns:
        Violacoes PYF007 encontradas no no.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if private_prefixed(node.name) and not in_class:
            return [pyf007_violation(node.lineno, node.col_offset)]
        return []
    if in_class or in_function:
        return []
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        if private_prefixed(node.target.id):
            return [pyf007_violation(node.lineno, node.col_offset)]
        return []
    if not isinstance(node, ast.Assign):
        return []
    return [
        pyf007_violation(node.lineno, node.col_offset)
        for target in node.targets
        if isinstance(target, ast.Name) and private_prefixed(target.id)
    ]


def check_pyf008_local_import(
    node: ast.AST,
    in_function: bool,
    source_lines: list[str],
) -> list[Violation]:
    """Detecta imports locais dentro de funcoes/metodos (PYF008 / PLC0415).

    Args:
        node: No AST atual.
        in_function: True se ha ancestral FunctionDef/AsyncFunctionDef.
        source_lines: Linhas do codigo fonte original.

    Returns:
        Violacao PYF008 quando nao houver supressao explicita ``# noqa:``.
    """
    if (
        not isinstance(node, (ast.Import, ast.ImportFrom))
        or not in_function
        or has_pyf008_noqa(source_lines, node.lineno)
    ):
        return []
    return [
        Violation(
            rule="PYF008",
            line=node.lineno,
            column=node.col_offset + 1,
            message=(
                "Import local dentro de funcao/metodo e proibido "
                "(PEP 8 / PLC0415). Mova o import para o topo do modulo; "
                "excecoes justificadas contra diretivas PEP exigem "
                "'# noqa: PYF008' validado pelo revisor."
            ),
        )
    ]


def build_parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    """Constroi mapa filho -> pai sobre a arvore AST.

    Args:
        tree: Arvore AST parseada.

    Returns:
        Dicionario mapeando cada no filho ao seu pai direto.
    """
    parent_map: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent_map[child] = node
    return parent_map


def check_source(source: str) -> list[Violation]:
    """Verifica um trecho de codigo fonte contra as regras do sensor AST.

    Args:
        source: Codigo Python a ser verificado.

    Returns:
        Lista de violacoes encontradas.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [
            Violation(
                rule="PYF000",
                line=exc.lineno or 1,
                column=exc.offset or 1,
                message=f"SyntaxError: {exc.msg}",
            )
        ]

    violations: list[Violation] = []
    source_lines = source.splitlines()
    parent_map = build_parent_map(tree)

    for node in ast.walk(tree):
        parent = parent_map.get(node)
        in_class = isinstance(parent, ast.ClassDef)
        in_function = has_function_ancestor(parent_map, node)
        violations.extend(check_pyf001_nested_functions(node, parent_map))
        violations.extend(check_pyf002_builtin_subclasses(node))
        violations.extend(check_pyf003_operator_type_error(node))
        violations.extend(check_pyf004_mutable_defaults(node))
        violations.extend(check_pyf005_nested_try(node))
        violations.extend(check_pyf006_try_imports(node))
        violations.extend(check_pyf007_leading_underscore(node, in_class, in_function))
        violations.extend(check_pyf008_local_import(node, in_function, source_lines))

    return violations


def check_file(path: Path) -> list[Violation]:
    """Verifica um arquivo Python, convertendo erro de sintaxe em violacao.

    Args:
        path: Caminho do arquivo.

    Returns:
        Lista de violacoes encontradas no arquivo.
    """
    try:
        return check_source(path.read_text(encoding="utf-8"))
    except SyntaxError as error:
        line = error.lineno or 1
        column = error.offset or 1
        return [Violation("PYF000", line, column, f"Syntax error: {error.msg}")]
    except (OSError, UnicodeDecodeError):
        return []


def collect_paths(targets: Sequence[str]) -> list[Path]:
    """Coleta caminhos de arquivos .py a partir de arquivos e diretorios.

    Args:
        targets: Lista de caminhos para arquivos ou diretorios.

    Returns:
        Lista ordenada de caminhos para arquivos Python.
    """
    resolved: list[Path] = []
    for item in targets:
        path = Path(item)
        if path.is_file() and path.suffix == ".py":
            resolved.append(path)
        elif path.is_dir():
            resolved.extend(
                sorted(
                    file_path
                    for file_path in path.rglob("*.py")
                    if not any(part.startswith(".") for part in file_path.parts)
                )
            )
    return resolved


class AstSensor:
    """Sensor AST deterministico para validar regras Python Fluente."""

    def __init__(self) -> None:
        self.violations: list[Violation] = []

    def run(self, paths: list[Path]) -> list[Violation]:
        """Executa o sensor sobre uma lista de arquivos ou diretorios."""
        self.violations = []
        for path in paths:
            if path.is_file() and path.suffix == ".py":
                self.violations.extend(check_file(path))
            elif path.is_dir():
                for py_file in path.rglob("*.py"):
                    self.violations.extend(check_file(py_file))
        return self.violations

    def __len__(self) -> int:
        return len(self.violations)

    def __iter__(self) -> Iterator[Violation]:
        return iter(self.violations)

    def __repr__(self) -> str:
        return f"AstSensor(violations_count={len(self.violations)})"


def main(args: Sequence[str] | None = None) -> int:
    """Executa o sensor sobre arquivos e imprime violacoes no formato do ruff.

    Args:
        args: Caminhos dos arquivos ou diretorios. Usa ``sys.argv[1:]`` se omitido.

    Returns:
        0 quando nao ha violacoes e 1 caso contrario.
    """
    targets = sys.argv[1:] if args is None else args
    paths = collect_paths(targets)
    found = False
    for path in paths:
        for violation in check_file(path):
            found = True
            print(
                f"{path}:{violation.line}:{violation.column}: "
                f"{violation.rule} {violation.message}"
            )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
