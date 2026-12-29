# Regras Preventivas de Modularidade — TypeScript (Camada 4)

- **Feature slices e barrel controlado:** organize módulos por domínio e exponha somente o contrato público pelo entrypoint `index.ts`.
- **Bloqueio de deep imports:** consumidores devem importar apenas a partir da raiz do módulo (`index.ts`), evitando caminhos relativos profundos (`../../internals/...`).
- **Módulos profundos (Ousterhout) & coesão:** evite fragmentação excessiva em arquivos minúsculos de *pass-through* e evite arquivos genéricos `utils.ts`/`helpers.ts`.
- **Invariante de contratos do Spec Hub:** se um *split* mover símbolos registrados em `contracts:` / `code_owners`, re-exporte-os em `index.ts` (ou proponha emenda via `propose_spec_amendment`).
