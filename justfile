# justfile - Interface canonica do harness para o repositorio harness-state
default:
    @just --list

# Checagem de tipagem estatica
check:
    uv run pyright src tests

# Checagem de estilo, AST estatico e ordenacao de imports
lint:
    uv run ruff check src tests
    uv run isort --check-only src tests
    uv run python src/harness_state/sensors/ast_sensor.py src
    uv run harness verify --path .

# Suite de testes unitarios
test:
    uv run pytest tests

# Auto-avaliacao local do diff contra as regras normativas do Judge
judge-local:
    uv run harness judge --local

# Validacao completa hermetica antes de PRs (mesmo contrato do flywheel)
verify: check lint test
