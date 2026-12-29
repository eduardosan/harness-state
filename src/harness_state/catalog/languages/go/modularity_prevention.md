# Regras Preventivas de Modularidade — Go (Camada 4)

- **Coesão por package:** mantenha tipos e funções coesos no mesmo package; evite micro-packages genéricos como `util/`, `common/` ou `helpers/`.
- **Encapsulamento com `internal/`:** posicione implementações privadas de serviço/domínio sob `internal/` para que o compilador impeça importações externas indevidas.
- **Interfaces estreitas no consumidor:** prefira interfaces pequenas definidas onde são consumidas (módulos profundos, baixo acoplamento eferente) e zero ciclos de import entre packages.
- **Invariante de contratos do Spec Hub:** ao reorganizar símbolos públicos registrados em `contracts:` / `code_owners`, preserve alias/fachada ou proponha emenda explícita via `propose_spec_amendment`.
