# SPEC-TS-03: Hooks React e Gerenciamento de Estado

Grupo: `C`

## 2. Regras normativas

1. Declare todas as dependências em `useEffect`, `useMemo` e `useCallback` sem desativar regras do linter.
2. Retorne funções de cleanup em `useEffect` para listeners, timers e subscriptions.
3. Evite estado derivado redundante em `useState`; calcule diretamente durante o render ou com `useMemo`.
