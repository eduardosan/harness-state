"""Testes unitários para o validador de contratos OpenAPI e cross-repo."""

import ast
from pathlib import Path

import pytest

from harness_state import contracts, contracts_ast
from harness_state.contracts import (
    cross_validate_spec_contracts,
    validate_openapi_spec,
)
from harness_state.sensors import (
    drift_sensor,
    prompt_discovery,
    prompt_sensor,
    prompt_ssot_pull,
    source_symbol_scanner,
    traceability_ast,
)
from harness_state.spec import (
    legacy_migration,
    legacy_repo_graph,
    legacy_spec_codec,
)

SAMPLE_OPENAPI_SPEC = """
openapi: 3.1.0
info:
  title: CRM Health Check API
  version: 1.0.0
paths:
  /crm/health:
    get:
      summary: Retorna a saude do CRM
      responses:
        '200':
          description: Sucesso
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/HealthStatus'
components:
  schemas:
    HealthStatus:
      type: object
      required:
        - status
        - version
      properties:
        status:
          type: string
        version:
          type: string
"""

INVALID_OPENAPI_SPEC = """
openapi: 3.1.0
info:
  title: Incompleto
paths:
  /bad:
    get:
      responses:
        '200':
          schema_invalido: 123
"""


def test_validate_valid_openapi_spec(tmp_path: Path) -> None:
    """Business Rule: Deve validar com sucesso especificações OpenAPI 3.1 válidas."""
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(SAMPLE_OPENAPI_SPEC, encoding="utf-8")

    result = validate_openapi_spec(spec_file)

    assert result.valid is True
    assert len(result.errors) == 0
    assert "/crm/health" in result.endpoints
    assert "HealthStatus" in result.schemas


def test_validate_invalid_openapi_spec(tmp_path: Path) -> None:
    """Business Rule: Deve detectar ausência de campos obrigatórios no OpenAPI."""
    spec_file = tmp_path / "bad.yaml"
    spec_file.write_text(INVALID_OPENAPI_SPEC, encoding="utf-8")

    result = validate_openapi_spec(spec_file)

    assert result.valid is False
    assert len(result.errors) > 0


def test_cross_validate_spec_with_no_contracts() -> None:
    """Business Rule: Se a spec não contiver contratos OpenAPI, validação é neutra."""
    markdown_spec = "# Spec sem contratos\n\nApenas texto descritivo."
    diffs = "+ print('hello')"

    result = cross_validate_spec_contracts(markdown_spec, diffs)

    assert result.valid is True
    assert len(result.errors) == 0
    assert result.endpoints == []


def test_cross_validate_spec_with_embedded_contract() -> None:
    """Business Rule: Deve extrair e validar blocos OpenAPI embutidos no Markdown."""
    markdown_spec = f"""# SPEC-001
## 3. Modelo de Dados e Contratos
```yaml
{SAMPLE_OPENAPI_SPEC}
```
"""
    diffs = """
diff --git a/client.py b/client.py
+class HealthStatus:
+    status: str
+    version: str
"""

    result = cross_validate_spec_contracts(markdown_spec, diffs)

    assert result.valid is True
    assert "/crm/health" in result.endpoints
    assert "HealthStatus" in result.schemas


@pytest.mark.spec("REQ-AR-05")
def test_wave4_facades_preserve_reexports_and_contract_definitions() -> None:
    """Business Rule: Fachadas da Onda 4 (prompt_sensor, drift_sensor, legacy_migration, contracts) preservam re-exports e contratos AST."""
    for source_mod in (prompt_discovery, prompt_ssot_pull):
        for name in source_mod.__all__:
            assert getattr(prompt_sensor, name) is getattr(source_mod, name)

    for source_mod in (source_symbol_scanner, traceability_ast):
        for name in source_mod.__all__:
            assert getattr(drift_sensor, name) is getattr(source_mod, name)

    for source_mod in (legacy_spec_codec, legacy_repo_graph):
        for name in source_mod.__all__:
            assert getattr(legacy_migration, name) is getattr(source_mod, name)

    for name in contracts_ast.__all__:
        assert getattr(contracts, name) is getattr(contracts_ast, name)

    expected_defs = {
        drift_sensor: {"check_traceability", "check_spec_code_drift"},
        contracts: {"verify_contracts_against_ast"},
        legacy_migration: {"migrate_legacy_spec_hub"},
    }
    for facade_mod, required in expected_defs.items():
        tree = ast.parse(Path(facade_mod.__file__ or "").read_text(encoding="utf-8"))
        defined = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        assert required.issubset(defined)
