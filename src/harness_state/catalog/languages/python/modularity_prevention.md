# Modularity Prevention Rules — Python (Layer 4)

- **Explicit package boundaries:** expose only the public API in `__init__.py` via explicit `__all__`; treat everything else as internal detail.
- **Zero import cycles:** enforce ADP (acyclic dependencies); break cycles by extracting contracts/types (`Protocol` or DTOs) into a dedicated domain module.
- **Deep modules (Ousterhout) & Information Hiding (Parnas):** split only along distinct volatile design decisions with clear cohesion; never create generic `utils.py` or `helpers.py` files or *pass-through* wrappers.
- **Spec Hub contract invariant:** if moving a symbol listed in `contracts:` / `code_owners`, preserve a stable re-export on the original facade (or propose an amendment via `propose_spec_amendment`).
