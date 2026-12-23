# SPEC-TS-02: Fluxos Assíncronos e Erros Tipados

Grupo: `B`

## 2. Regras normativas

1. Declare tipos explícitos de retorno para funções assíncronas (`Promise<T>`).
2. Em blocos `catch (err: unknown)`, faça narrowing com `err instanceof Error` antes de ler propriedades.
3. Utilize `AbortController` / `signal` para cancelar requisições e evitar condições de corrida.
