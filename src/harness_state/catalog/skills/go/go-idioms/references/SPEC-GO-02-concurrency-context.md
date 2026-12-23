# SPEC-GO-02: Concorrência e Propagação de `context.Context`

Grupo: `B`

## 2. Regras normativas

1. Passe `ctx context.Context` como primeiro parâmetro de funções bloqueantes ou de I/O.
2. Garanta cancelamento explícito (`defer cancel()`) e evite vazamento de goroutines usando `errgroup` ou `select` sobre `ctx.Done()`.
3. Valide alterações concorrentes com `go test -race ./...`.
