# Teoria Formal de Modularização, Acoplamento e Coesão Agnóstica de Linguagem

> **Base Teórica Normativa do `harness-state` (`CHG-012` / `REQ-AR-05`).**  
> Formaliza os fundamentos clássicos, o modelo de grafo agnóstico via `Tree-sitter`, as equações de coesão, acoplamento, detecção de comunidades e evolução temporal, e sua integração no pipeline multi-agente de 4 camadas com o papel `AgentRole.MODULARITY_REVIEWER` (educativo e condicional).  
> **Documentos complementares:** [`./federated-sdd-platform.md`](./federated-sdd-platform.md) e [`./bug-lifecycle-sdd-flow.md`](./bug-lifecycle-sdd-flow.md).

---

## 1. Introdução e Fundamentos Teóricos de Modularização

Métricas ingênuas baseadas apenas em contagem de linhas de código (LOC) ou número de funções falham como critério de divisão modular: elas induzem **hiperfragmentação** (*over-splitting*), substituindo um monólito local por uma malha de módulos rasos e acoplados. Uma estratégia agnóstica robusta apoia-se em quatro pilares complementares da Engenharia de Software:

1. **Ocultação de Informação (*Information Hiding*) — Parnas [1]:** em vez de decompor sistemas pelas etapas de um fluxograma de execução, cada módulo deve encapsular uma **decisão de design difícil ou propensa a mudanças** ("segredo") atrás de uma interface estável. Assim, uma mudança de requisito idealmente afeta um único módulo.
2. **Acoplamento e Coesão (*Structured Design*) — Stevens, Myers e Constantine [2]:** a qualidade estrutural resulta da combinação de **alta coesão interna** (elementos de um módulo pertencem ao mesmo propósito funcional) e **baixo acoplamento externo** (dependência mínima entre fronteiras).
3. **Módulos Profundos vs. Módulos Rasos (*Deep vs. Shallow Modules*) — Ousterhout [3]:** o valor de um módulo é a razão entre a complexidade que ele esconde e a simplicidade de sua interface pública. Um *módulo profundo* oferece uma interface estreita ocultando lógica substancial; um *módulo raso* apresenta interface quase tão complexa quanto sua implementação (e.g., *pass-through wrappers*), aumentando a carga cognitiva total. Logo, dividir só se justifica quando cada novo módulo permanece *profundo*.
4. **Conascência (*Connascence*) — Page-Jones [4]:** generaliza acoplamento e encapsulamento medindo quando uma mudança em um componente exige mudança em outro para preservar corretude. A qualidade de uma fronteira é governada por três eixos:
   - **Força (*Strength*):** formas estáticas fracas (nome, tipo) são preferíveis a estáticas fortes (posição, algoritmo, significado) e dinâmicas (execução, tempo, valor, identidade).
   - **Grau (*Degree*):** quantidade de ocorrências afetadas pela mesma relação.
   - **Localidade (*Locality*):** conascência forte é aceitável **dentro** de um mesmo módulo; **entre** módulos, deve-se manter apenas conascência fraca (ex.: nome/tipo).

---

## 2. Representação Agnóstica via CST/AST (`Tree-sitter`) e IR de Grafo (`GraphExtractor`)

Para calcular métricas estruturais de forma uniforme em múltiplos ecossistemas (Python, Go, TypeScript e futuras linguagens) sem acoplar o motor a uma única ferramenta de parsing, a Camada 2 define um contrato de extração desacoplado:

- **`GraphExtractor` (`Protocol`):** interface abstrata que transforma arquivos-fonte de um repositório em uma representação intermediária (IR) JSON canônica chamada **`SymbolDependencyGraph`**.
- **Implementação padrão — `TreeSitterGraphExtractor` (0-JVM):** utiliza gramáticas `tree-sitter` e arquivos de consulta declarativos (`.scm`) por linguagem para extrair símbolos e relações em milissegundos, tolerando código em edição e sem exigir runtime JVM.

### 2.1. Definição Formal dos Grafos

Para cada arquivo $f$ modificado ou criado no *diff*, definem-se dois grafos:

1. **Grafo intra-arquivo ponderado:**
   $$G_f = (V, E, w)$$
   - $V$: conjunto de símbolos de nível superior do arquivo (funções, classes/structs e métodos agrupados pelo seu tipo/receptor).
   - $E \subseteq \{\{u, v\} \mid u, v \in V, u \neq v\}$: arestas não direcionadas representando relação estrutural entre símbolos (chamada direta, acesso a atributo/campo/estado compartilhado ou uso de tipo/estrutura local comum).
   - $w : E \to \mathbb{R}_{>0}$: peso da aresta, combinando multiplicidade de chamadas e compartilhamento de estado/tipo.

2. **Grafo direcionado de dependências entre módulos do pacote:**
   $$G_p = (M, A)$$
   - $M$: conjunto de módulos/arquivos ou pacotes do repositório analisado.
   - $A \subseteq M \times M$: aresta direcionada $(m_i, m_j)$ indicando que o módulo $m_i$ importa ou depende de símbolo público de $m_j$.

### 2.2. Decisão Arquitetural: Exclusão do LiSA como Motor Padrão

Frameworks baseados em **interpretação abstrata** sobre JVM, como o **LiSA** (*Library for Static Analysis*), oferecem *call graphs* interprocedurais semanticamente precisos. Contudo, foram **excluídos** como motor padrão do *inner loop* de agentes pelos seguintes motivos:

| Critério | Abordagem JVM / Interpretação Abstrata (ex.: LiSA) | `TreeSitterGraphExtractor` (0-JVM) |
| :--- | :--- | :--- |
| **Cobertura poliglota atual** | Sem frontend oficial para TypeScript/JavaScript; frontends de Python e Go mantidos separadamente e restritos a subsets. | Python, Go, TypeScript, Rust, Java e outras linguagens no mesmo motor via queries `.scm`. |
| **Latência e runtime** | Exige JVM + JARs/frontends; análises interprocedurais levam segundos a minutos por execução. | Execução in-process em milissegundos, adequada ao gate síncrono pós-`CODER`. |
| **Escopo do problema** | Projetado para propriedades de *runtime* (*taint*, *nullability*, intervalos numéricos). | Projetado para estrutura de símbolos, coesão, comunidades e acoplamento. |

O desacoplamento via `GraphExtractor` + IR JSON (`SymbolDependencyGraph`) mantém a arquitetura aberta para plugar extratores externos opcionais no futuro (ex.: índices **SCIP** para resolução semântica *cross-file*), sem alterar o algoritmo de métricas nem o papel cognitivo.

---

## 3. Formulação Matemática das Métricas Estruturais (Camada 2 — 0 Tokens)

### 3.1. Coesão Intra-Módulo: CBO, LCOM1 e LCOM4 Generalizada

Na suíte clássica de Chidamber e Kemerer [5], o acoplamento entre objetos (**CBO**, *Coupling Between Object classes*) conta dependências estruturais diretas entre classes, e a falta de coesão **LCOM1** compara pares de métodos que não compartilham atributos ($P$) contra pares que compartilham ($Q$):

$$\text{LCOM1} = \max(0,\; |P| - |Q|)$$

Entretanto, LCOM1 é sensível a getters/setters e não identifica diretamente *quais* subgrupos podem ser separados. Para modularização acionável, adota-se a **LCOM4** proposta por Hitz e Montazeri [6], definida como o número de **componentes conexos** do grafo intra-arquivo $G_f$:

$$\text{LCOM4}(f) = \left|\mathcal{K}(G_f)\right|$$

onde $\mathcal{K}(G_f)$ é o conjunto de componentes conexos de $G_f$.

- $\text{LCOM4}(f) = 1$: todos os símbolos cooperam direta ou indiretamente (módulo coeso).
- $\text{LCOM4}(f) \ge 2$: existem ao menos dois subconjuntos estruturalmente independentes — candidatos fortes à separação sem criação de ciclo.

**Generalização multiparadigma:** em linguagens procedurais/funcionais ou híbridas (Python, Go, TypeScript), o conceito de "atributo de instância" é generalizado para *estado local compartilhado, tipos/structs definidos no mesmo arquivo e chamadas mútuas entre funções*.

### 3.2. Particionamento em Comunidades: Modularidade, Bunch, Louvain e Leiden

Mesmo quando $\text{LCOM4}(f) = 1$, um arquivo grande pode conter **clusters densos internamente** conectados apenas por uma ou duas arestas "ponte". Para detectá-los, utiliza-se otimização de comunidades em grafos.

#### Modularidade de Newman–Girvan ($Q$) [7]

Dado um grafo ponderado $G_f = (V, E, w)$ com matriz de adjacência $A_{ij} = w(\{i, j\})$, grau ponderado do nó $k_i = \sum_j A_{ij}$, massa total das arestas $m = \frac{1}{2} \sum_{i,j} A_{ij}$ e partição em comunidades $c_i$:

$$Q = \frac{1}{2m} \sum_{i,j \in V} \left[ A_{ij} - \frac{k_i k_j}{2m} \right] \delta(c_i, c_j)$$

onde $\delta(c_i, c_j) = 1$ se $c_i = c_j$, e $0$ caso contrário. Valores mais altos de $Q \in [-0.5, 1]$ indicam maior densidade interna em relação ao esperado ao acaso.

#### Referência em Modularização de Software: Bunch / Modularization Quality ($MQ$) [8], [9]

Na literatura de recuperação arquitetural, Mancoridis et al. [8] e Mitchell e Mancoridis [9] (ferramenta *Bunch*) formularam a modularização como otimização de uma função objetivo de qualidade (**TurboMQ**), somando a razão de coesão interna sobre acoplamento total de cada cluster $k \in \{1, \dots, K\}$:

$$\text{CF}_k = \begin{cases} 0 & \text{se } \mu_k = 0 \\ \dfrac{2\mu_k}{2\mu_k + \varepsilon_k} & \text{caso contrário} \end{cases}, \qquad MQ = \sum_{k=1}^{K} \text{CF}_k$$

onde $\mu_k$ é a soma dos pesos das arestas internas do cluster $k$ e $\varepsilon_k$ é a soma dos pesos das arestas que cruzam a fronteira de $k$.

#### Louvain [10] vs. Leiden [11]

- **Algoritmo de Louvain (Blondel et al. [10]):** heurística gulosa em duas fases iteradas (movimento local de nós para maximizar $\Delta Q$, seguido de agregação em supernós). É escalável, mas possui uma limitação teórica demonstrada: pode produzir **comunidades internamente desconexas**.
- **Algoritmo de Leiden (Traag, Waltman e van Eck [11]):** estende o Louvain inserindo uma **fase intermediária de refinamento** antes da agregação. Isso garante matematicamente que todas as comunidades produzidas $\mathcal{C} = \{C_1, \dots, C_k\}$ sejam **internamente bem conectadas**, converge mais rápido e é o método padrão adotado na Camada 2.

O ganho de modularidade em relação ao módulo monolítico ($\mathcal{C}_0 = \{V\}$, onde $Q(\mathcal{C}_0) = 0$) é:

$$\Delta Q = Q(\mathcal{C}_{\text{Leiden}}) - Q(\mathcal{C}_0) = Q(\mathcal{C}_{\text{Leiden}})$$

### 3.3. Acoplamento Inter-Módulos e Métricas de Estabilidade (Martin) [12]

Sobre o grafo direcionado de módulos $G_p = (M, A)$, definem-se as métricas de pacote de Robert C. Martin [12]:

- **Acoplamento Aferente ($C_a$):** número de módulos externos que dependem de $m$:
  $$C_a(m) = \left|\{x \in M \setminus \{m\} \mid (x, m) \in A\}\right|$$
- **Acoplamento Eferente ($C_e$):** número de módulos externos dos quais $m$ depende:
  $$C_e(m) = \left|\{y \in M \setminus \{m\} \mid (m, y) \in A\}\right|$$
- **Instabilidade ($I \in [0, 1]$):** sensibilidade do módulo a mudanças externas ($I = 0$ totalmente estável; $I = 1$ totalmente instável):
  $$I(m) = \frac{C_e(m)}{C_a(m) + C_e(m)} \qquad (\text{se } C_a + C_e > 0;\; \text{senão } 0)$$
- **Abstração ($A \in [0, 1]$):** razão entre símbolos abstratos/interfaces ($N_a$) e o total de tipos/componentes ($N_c$) no módulo:
  $$A(m) = \frac{N_a(m)}{N_c(m)} \qquad (\text{se } N_c > 0;\; \text{senão } 0)$$
- **Distância da Sequência Principal ($D \in [0, 1]$):** desvio em relação ao equilíbrio ideal entre estabilidade e abstração:
  $$D(m) = \left|A(m) + I(m) - 1\right|$$

Essas métricas sustentam os princípios clássicos: **ADP** (*Acyclic Dependencies Principle*), **SDP** (*Stable Dependencies Principle* — depender na direção da estabilidade) e **SAP** (*Stable Abstractions Principle* — módulos estáveis devem ser abstratos).

### 3.4. Detecção de Dependências Cíclicas (Tarjan SCC) [13]

Um ciclo entre módulos viola o princípio ADP e impede compilação/testes/evolução isolados. Em $G_p = (M, A)$, executa-se o algoritmo de **Componentes Fortemente Conexos (SCC)** de Tarjan [13] via busca em profundidade (DFS) em tempo linear $O(|M| + |A|)$. Existe dependência cíclica se e somente se existir algum componente $S \in \text{SCC}(G_p)$ tal que:

$$|S| > 1$$

### 3.5. Complexidade Cognitiva Agregada (Campbell) [14]

Diferentemente da complexidade ciclomática (que conta caminhos de teste), a **Complexidade Cognitiva** proposta por Campbell [14] quantifica o esforço humano de compreensão penalizando: (i) quebras de fluxo linear (condicionais, laços, saltos), (ii) incremento proporcional à profundidade de aninhamento e (iii) sequências booleanas heterogêneas.

Para um arquivo $f$ com funções $u \in V$, a complexidade cognitiva agregada é:

$$CC_{\text{file}}(f) = \sum_{u \in V} CC(u)$$

Na Camada 2, $CC_{\text{file}}$ **nunca** dispara divisão isoladamente: atua como indicador complementar quando distribuída entre clusters distintos.

### 3.6. Função Determinística de Gatilho $\tau(f)$

Para garantir custo **zero tokens** no caso comum, o sensor aplica uma função booleana de curto-circuito sobre cada arquivo $f$ alterado no *diff*:

$$\tau(f) = \begin{cases}
\text{SKIP} & \text{se } |V| < V_{\min} \;\land\; \neg \text{NewCycle}(f) \\[6pt]
\text{REVIEW} & \text{se } \Big( \text{LCOM4}(f) \ge 2 \text{ com } \ge 2 \text{ clusters não-triviais} \Big) \\
              & \quad \lor\; \Big( \Delta Q_{\text{Leiden}}(f) \ge \theta_Q \text{ e } |\mathcal{C}| \ge 2 \Big) \\
              & \quad \lor\; \Big( C_e(f) > \theta_{C_e} \land \rho(G_f) < \theta_{\rho} \Big) \\
              & \quad \lor\; \text{NewCycle}(f) \\
              & \quad \lor\; \Big( CC_{\text{file}}(f) > \theta_{CC} \land |\mathcal{C}_{\text{complex}}| \ge 2 \Big) \\[6pt]
\text{SKIP} & \text{caso contrário}
\end{cases}$$

onde $\rho(G_f) = \frac{2|E|}{|V|(|V|-1)}$ é a densidade interna de $G_f$ e os limiares $(V_{\min}, \theta_Q, \theta_{C_e}, \theta_{\rho}, \theta_{CC})$ são configurados por linguagem no `LanguagePack`. Se $\forall f,\; \tau(f) = \text{SKIP}$, o agente cognitivo **não é instanciado**.

---

## 4. Acoplamento Evolutivo / Lógico via Histórico de Versões (Camada 3 — 0 Tokens)

Relações estáticas não capturam todo acoplamento real. Seguindo Gall, Hajek e Jazayeri [15], Zimmermann et al. [16] e a análise forense de repositórios de Tornhill [17], o sensor minera uma janela recente de $W$ commits (ex.: $W = 50$) sobre o histórico Git de arquivos pré-existentes.

Sejam $T(f)$ o conjunto de commits na janela que modificaram $f$ e $T(C_i) \subseteq T(f)$ o subconjunto de commits cujos *hunks* tocaram linhas pertencentes ao cluster $C_i \in \mathcal{C}$:

1. **Divergent Change $D(f) \in [0, 1]$:** mede a fração de commits que alteram **apenas um subconjunto próprio** dos clusters de $f$ (múltiplas razões distintas de mudança no mesmo arquivo):
   $$D(f) = \frac{\left|\{t \in T(f) \mid 0 < |\{C_i \in \mathcal{C} \mid t \in T(C_i)\}| < |\mathcal{C}|\}\right|}{|T(f)|}$$
   Valores altos confirmam empiricamente o sinal estrutural de separação.

2. **Co-Change Coupling (Acoplamento Temporal) $H(C_i, C_j) \in [0, 1]$:** seguindo regras de associação sobre histórico de versões [16], estima a probabilidade condicional de co-alteração:
   $$H(C_i, C_j) = P(C_j \text{ muda} \mid C_i \text{ muda}) = \frac{|T(C_i) \cap T(C_j)|}{|T(C_i)|}$$
   Quando $\max(H(C_i, C_j), H(C_j, C_i)) \ge \theta_H$ (com suporte mínimo de commits), o sensor emite um sinal de veto **`anti_split_pair(C_i, C_j)`**: separar esses clusters provavelmente criaria um *distributed monolith* em que toda mudança exige alterar dois arquivos simultaneamente.

3. **Política para arquivos novos:** arquivos sem histórico suficiente recebem `history_status: "new_file"` e atravessam a Camada 3 de modo neutro (nem confirmam nem vetam a divisão).

---

## 5. Aplicação nas 4 Camadas do Pipeline Multi-Agente (Camadas 1 e 4)

A separação em 4 camadas impede tanto *prompt bloat* quanto decisões arbitrárias de divisão:

| Camada | Papel no Fluxo | Execução | Custo |
| :--- | :--- | :--- | :--- |
| **Camada 2 (Estrutural)** | Calcula `LCOM4`, Leiden (`ΔQ`), `C_a/C_e/I`, Tarjan SCC, `CC_file` e `τ(f)`. | `modularity_sensor.py` (`TreeSitterGraphExtractor`) | **0 tokens** |
| **Camada 3 (Evolutiva)** | Enriquece clusters com *Divergent Change* `D(f)` e vetos `anti_split_pair` via `H(C_i, C_j)`. | `modularity_sensor.py` (`git log`) | **0 tokens** |
| **Camada 1 (Arquitetural + Educativa)** | Aplica os filtros de Parnas [1], Ousterhout [3] e Connascence [4] sobre o resumo compacto + assinaturas; gera `split_plan` e coaching comportamental. | `AgentRole.MODULARITY_REVIEWER` (`READ_ONLY`) | **Somente se `τ(f) = REVIEW`** |
| **Camada 4 (Por Linguagem)** | Injeta prevenção no `CODER`, materializa fronteiras idiomáticas e protege `contracts:` / `code_owners`. | `LanguagePack.modularity` + `CODER` + `IDIOM_REVIEWER` + `VERIFIER` | **Integrado às ondas** |

### 5.1. Ordem Ótima de Tokens

O `MODULARITY_REVIEWER` é acionado **após** sensores determinísticos + `pytest Green` (garantindo código funcionalmente válido) e **antes** do `IDIOM_REVIEWER` (`spec_router.py`). Essa ordem evita revisar estilo, imports e docstrings de um arquivo que ainda será dividido em submódulos, reduzindo o total de tokens consumidos na onda.

### 5.2. Contrato Educativo e Prevenção Contínua

O veredito tipado `ModularityReviewVerdict` obriga o `MODULARITY_REVIEWER` a retornar:
- `decision`: `"keep" | "split" | "extract_boundary"`;
- `findings`: severidade (`must | nit`), `principle`, `why_split`, `why_keep_together` (impedindo *shallow modules* e respeito a `anti_split_pair`), `split_plan` (módulos destino, símbolos e API pública) e **`behavioral_guidance`** (`do`, `dont`, `rationale`) educando o `CODER` sobre como estruturar o código na linguagem alvo.

Cada `LanguagePack` (`catalog/languages/<lang>/pack.yaml`) traduz as fronteiras agnósticas em mecanismos idiomáticos:
- **Python:** pacotes coesos com `__all__` explícito em `__init__.py`, proibição de ciclos de import e de módulos genéricos (`utils.py`/`helpers.py`).
- **Go:** coesão por package (evitar micro-packages `util/`), encapsulamento estrito via `internal/` e interfaces estreitas no consumidor.
- **TypeScript:** *feature slices* com entrypoint `index.ts` e bloqueio de *deep imports*.

**Invariante de Contratos do Spec Hub:** se um *split* mover um símbolo registrado em `contracts:` / `code_owners`, o `split_plan` exige re-export estável na fachada original (ou emenda explícita via `propose_spec_amendment`), preservando o `drift_sensor` e o `VERIFIER`.

**Loop de aprendizado:** findings `must` recorrentes são agregados pelo `learner.py` (`harness learn synthesize`) como propostas de `LANGUAGE_PACK_GAP` ou `ROLE_PROMPT_GAP`, reduzindo progressivamente a necessidade de acionar o `MODULARITY_REVIEWER` ao longo do tempo.

---

## 6. Referências (Formato IEEE)

[1] D. L. Parnas, "On the criteria to be used in decomposing systems into modules," *Commun. ACM*, vol. 15, no. 12, pp. 1053–1058, Dec. 1972, doi: 10.1145/361598.361623.

[2] W. P. Stevens, G. J. Myers, and L. L. Constantine, "Structured design," *IBM Syst. J.*, vol. 13, no. 2, pp. 115–139, 1974, doi: 10.1147/sj.132.0115.

[3] J. Ousterhout, *A Philosophy of Software Design*, 2nd ed. Palo Alto, CA, USA: Yaknyam Press, 2021, ISBN: 978-1-7321022-1-7.

[4] M. Page-Jones, "Comparing techniques by means of encapsulation and connascence," *Commun. ACM*, vol. 35, no. 9, pp. 147–151, Sep. 1992, doi: 10.1145/130994.131004.

[5] S. R. Chidamber and C. F. Kemerer, "A metrics suite for object oriented design," *IEEE Trans. Softw. Eng.*, vol. 20, no. 6, pp. 476–493, Jun. 1994, doi: 10.1109/32.295895.

[6] M. Hitz and B. Montazeri, "Measuring coupling and cohesion in object-oriented systems," in *Proc. Int. Symp. Appl. Corporate Comput. (ISACC)*, Monterrey, Mexico, Oct. 1995, pp. 75–83.

[7] M. E. J. Newman and M. Girvan, "Finding and evaluating community structure in networks," *Phys. Rev. E*, vol. 69, no. 2, Art. no. 026113, Feb. 2004, doi: 10.1103/PhysRevE.69.026113.

[8] S. Mancoridis, B. S. Mitchell, C. Rorres, Y.-F. Chen, and E. R. Gansner, "Using automatic clustering to produce high-level system organizations of source code," in *Proc. 6th Int. Workshop Program Comprehension (IWPC '98)*, Ischia, Italy, Jun. 1998, pp. 45–52, doi: 10.1109/WPC.1998.693283.

[9] B. S. Mitchell and S. Mancoridis, "On the automatic modularization of software systems using the Bunch tool," *IEEE Trans. Softw. Eng.*, vol. 32, no. 3, pp. 193–208, Mar. 2006, doi: 10.1109/TSE.2006.31.

[10] V. D. Blondel, J.-L. Guillaume, R. Lambiotte, and E. Lefebvre, "Fast unfolding of communities in large networks," *J. Stat. Mech.: Theory Exp.*, vol. 2008, no. 10, Art. no. P10008, Oct. 2008, doi: 10.1088/1742-5468/2008/10/P10008.

[11] V. A. Traag, L. Waltman, and N. J. van Eck, "From Louvain to Leiden: guaranteeing well-connected communities," *Sci. Rep.*, vol. 9, Art. no. 5233, Mar. 2019, doi: 10.1038/s41598-019-41695-z.

[12] R. C. Martin, *Agile Software Development: Principles, Patterns, and Practices*. Upper Saddle River, NJ, USA: Prentice Hall, 2002, ISBN: 978-0-13-597444-5.

[13] R. Tarjan, "Depth-first search and linear graph algorithms," *SIAM J. Comput.*, vol. 1, no. 2, pp. 146–160, Jun. 1972, doi: 10.1137/0201010.

[14] G. A. Campbell, "Cognitive complexity: An overview and evaluation," in *Proc. Int. Conf. Tech. Debt (TechDebt '18)*, Gothenburg, Sweden, May 2018, pp. 57–58, doi: 10.1145/3194164.3194186.

[15] H. Gall, K. Hajek, and M. Jazayeri, "Detection of logical coupling based on product release history," in *Proc. Int. Conf. Softw. Maint. (ICSM '98)*, Bethesda, MD, USA, Nov. 1998, pp. 190–198, doi: 10.1109/ICSM.1998.738508.

[16] T. Zimmermann, P. Weißgerber, S. Diehl, and A. Zeller, "Mining version histories to guide software changes," *IEEE Trans. Softw. Eng.*, vol. 31, no. 6, pp. 429–445, Jun. 2005, doi: 10.1109/TSE.2005.72.

[17] A. Tornhill, *Your Code as a Crime Scene: Use Forensic Techniques to Arrest Defects, Bottlenecks, and Bad Design in Your Programs*, 2nd ed. Raleigh, NC, USA: The Pragmatic Bookshelf, 2024, ISBN: 979-8-888650-32-5.
