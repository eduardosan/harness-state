# Modularity Prevention Rules — TypeScript (Layer 4)

- **Feature slices and controlled barrel:** organize modules by domain and expose only the public contract via the `index.ts` entrypoint.
- **No deep imports:** consumers must import only from the module root (`index.ts`), avoiding deep relative paths (`../../internals/...`).
- **Deep modules (Ousterhout) & cohesion:** avoid over-fragmenting into tiny *pass-through* files and avoid generic `utils.ts`/`helpers.ts` dumping grounds.
- **Spec Hub contract invariant:** if a split moves symbols registered in `contracts:` / `code_owners`, re-export them from `index.ts` (or propose an amendment via `propose_spec_amendment`).
