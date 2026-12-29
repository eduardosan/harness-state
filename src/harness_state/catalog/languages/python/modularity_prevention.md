# Regras Preventivas de Modularidade — Python (Camada 4)

- **Fronteiras de pacote explícitas:** exponha apenas a API pública em `__init__.py` via `__all__` explícito; trate o restante como detalhe interno.
- **Zero ciclos de import:** respeite o ADP (dependências acíclicas); quebre ciclos extraindo contratos/tipos (`Protocol` ou DTOs) para um módulo de domínio dedicado.
- **Módulos profundos (Ousterhout) & Information Hiding (Parnas):** separe apenas por decisão de design volátil/domínio com responsabilidade única; nunca crie arquivos genéricos `utils.py` ou `helpers.py` nem wrappers *pass-through*.
- **Invariante de contratos do Spec Hub:** se mover símbolo listado em `contracts:` / `code_owners`, preserve re-export estável na fachada original (ou proponha emenda via `propose_spec_amendment`).
