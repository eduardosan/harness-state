"""DTOs de domínio do grafo de dependências de símbolos (quebra de ciclo ADP)."""

from pydantic import BaseModel, Field

__all__ = [
    "DependencyEdge",
    "SymbolDependencyGraph",
    "SymbolNode",
]


class SymbolNode(BaseModel):
    """Nó de símbolo de nível superior extraído de um arquivo-fonte."""

    symbol_id: str
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str = ""
    cognitive_complexity: int = 0

    def __repr__(self) -> str:
        """Representação informativa do símbolo."""
        return (
            f"SymbolNode(symbol_id={self.symbol_id!r}, kind={self.kind!r}, "
            f"lines={self.start_line}-{self.end_line}, cc={self.cognitive_complexity})"
        )

class DependencyEdge(BaseModel):
    """Aresta ponderada representando acoplamento estrutural entre dois símbolos."""

    source: str
    target: str
    weight: float = 1.0
    kind: str = "call"

    def __repr__(self) -> str:
        """Representação informativa da aresta."""
        return (
            f"DependencyEdge({self.source!r} -> {self.target!r}, "
            f"weight={self.weight}, kind={self.kind!r})"
        )

class SymbolDependencyGraph(BaseModel):
    """Representação intermediária (IR JSON) de acoplamento intra-arquivo."""

    file_path: str
    language: str
    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    external_imports: list[str] = Field(default_factory=list)

    def __repr__(self) -> str:
        """Representação informativa do grafo de símbolos."""
        return (
            f"SymbolDependencyGraph(file_path={self.file_path!r}, "
            f"language={self.language!r}, nodes={len(self.nodes)}, edges={len(self.edges)})"
        )
