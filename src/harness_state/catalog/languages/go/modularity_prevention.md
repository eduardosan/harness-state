# Modularity Prevention Rules — Go (Layer 4)

- **Package cohesion:** keep cohesive types and functions in the same package; avoid generic micro-packages such as `util/`, `common/`, or `helpers/`.
- **Encapsulation with `internal/`:** place private service/domain implementations under `internal/` so the compiler enforces boundary protection.
- **Narrow consumer-side interfaces:** prefer small interfaces defined where they are consumed (deep modules, low efferent coupling) and zero import cycles between packages.
- **Spec Hub contract invariant:** when reorganizing public symbols registered in `contracts:` / `code_owners`, preserve an alias/facade or propose an explicit amendment via `propose_spec_amendment`.
