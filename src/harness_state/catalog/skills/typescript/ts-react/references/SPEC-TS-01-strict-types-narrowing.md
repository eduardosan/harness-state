# SPEC-TS-01: Tipagem Estrita e Narrowing

Grupo: `A`

## 2. Regras normativas

1. Proibido uso de `any` explícito ou implícito; prefira `unknown` combinado com type guards/narrowing.
2. Modele estados alternativos com unions discriminadas e `readonly` quando imutáveis.
3. Utilize `satisfies` para validar contratos sem perder inferência literal.
