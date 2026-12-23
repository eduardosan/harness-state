# SPEC-GO-03: Interfaces Pequenas e Table-Driven Tests

Grupo: `C`

## 2. Regras normativas

1. Aceite interfaces pequenas no lado consumidor e retorne structs concretos no produtor.
2. Estruture testes unitários (`*_test.go`) como table-driven tests usando `t.Run(...)`.
3. Marque funções auxiliares de asserção com `t.Helper()` para preservar linha de falha.
