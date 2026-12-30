# Spec: Global Python Engineering Guidelines

## Objective
This document defines the absolute architecture, style, and governance rules for all Python code written, refactored, or debugged across these repositories. Violating these rules fails the *Sensor Gates* (CI/CD).

## 1. Code Organization and Structure
- **No Nested Functions:** NEVER define a function inside another function. The only allowed exception is the inner `wrapper` of a simple decorator annotated with `@functools.wraps`. Parameterized decorators MUST be implemented as classes with `__call__` (or using `functools.partial`). Any other nested function is rejected by the AST sensor (`PYF001`).
- **No Nested Try-Excepts:** Never nest `try...except` blocks. Keep at most one `try` block per logical scope, handling exceptions in a flat chain of `except` clauses.

## 2. Style and Documentation Standards
- **PEP 8 Compliance:** All Python code must strictly adhere to PEP 8.
- **Docstrings (Google Style):** All classes, modules, and functions MUST be documented using the Google Python Style Guide format.
- **No Leading Underscores (Non-Members):** Leading `_` on variable or standalone function names is strictly forbidden. Allowed ONLY for private methods and attributes inside classes.

## 3. Import Management
- **No Local Imports (`PYF008` / `PLC0415`):** All imports MUST be placed at module top-level (PEP 8). Local imports inside functions or methods are rejected by `ast_sensor.py` (`PYF008`) and Ruff (`PLC0415`). Any exception (`# noqa: PYF008, PLC0415`) MUST be explicitly validated against PEP directives (PEP 8, PEP 563, PEP 690, or optional dependency gated by `importlib.util.find_spec` + `importlib.import_module`) by the reviewer before approval.
- **No Try-Except on Imports:** Never wrap imports in `try...except`. Import declared modules statically. If an optional/conditional import is strictly required, use `importlib.util.find_spec`.
- **Import Sorting (isort):** All imports must be strictly sorted according to `isort`.

## 4. Testing and TDD (Test-Driven Development)
- **Strict Test Location:** Never create ad-hoc test files in the project root. Tests must ALWAYS live under `tests/` and follow the project layout.
- **Business-Rule Docstrings:** Test function docstrings must explicitly document the business rule under test using the `Business Rule:` prefix.
- **TDD for Bug Fixes:** When fixing a bug, the FIRST mandatory step is writing a failing test in `tests/` that reproduces the failure before editing production code.

## 5. Canonical Fluent Python Rules (SPEC-PY-00 to SPEC-PY-13)
- **No Built-in Subclassing:** Never subclass `dict`, `list`, or `set` directly. Use `collections.UserDict`, `collections.UserList`, or composition (`PYF002`).
- **Safe Operator Overloading:** Operators that do not support the received operand type MUST return `NotImplemented`, NEVER raise `TypeError` (`PYF003`).
- **Data Model & Records:** Implement `__repr__` on domain classes. Prefer `@dataclass(slots=True)` or `NamedTuple` over untyped dicts (`PY-01`, `PY-05`).
- **Strict Static Typing:** All code must pass `pyright` strict mode (`typeCheckingMode = "strict"`). Unjustified `Any` is prohibited (`PY-08`).
- **References & Mutability:** Mutable default arguments (`def fn(x=[])`) are strictly forbidden. Use `None` (`PY-06`).
