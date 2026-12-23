# SPEC-GO-01: Error Wrapping e Checagem Explícita

Grupo: `A`

## 2. Regras normativas

1. Sempre propague erros adicionando contexto com `fmt.Errorf("operacao: %w", err)`.
2. Utilize `errors.Is` e `errors.As` em vez de comparação direta (`==`) ou type assertion sem verificação.
3. É proibido descartar erros silenciosamente com `_ = fn()`.
