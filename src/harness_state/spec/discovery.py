"""Motor de descoberta prévia de especificações existentes (SPEC-011)."""

import re
from pathlib import Path

from harness_state.capabilities import strip_wikilink
from harness_state.models import SpecMatch
from harness_state.spec.lifecycle import extract_yaml_frontmatter

SPEC_ID_REGEX = re.compile(r"SPEC-(\d+)", re.IGNORECASE)
TOKEN_REGEX = re.compile(r"\b[a-zA-Z0-9_-]{3,}\b")

STOP_WORDS = {
    "para", "com", "de", "do", "da", "dos", "das", "em", "no", "na", "nos",
    "nas", "um", "uma", "uns", "umas", "por", "que", "como", "mais", "mas",
    "suportar", "melhorar", "adicionar", "criar", "fazer", "novo", "nova",
    "formato", "tipo", "modo", "suporte", "padrao", "ajustar", "alterar",
    "the", "and", "for", "with", "that", "this", "from", "into", "add",
    "create", "support", "improve", "update", "atualizar",
}


def extract_keywords(text: str) -> set[str]:
    """Extrai conjunto de tokens normalizados em minúsculas com 3 ou mais caracteres, sem stop words.

    Args:
        text: Texto de entrada para extração de palavras-chave.

    Returns:
        Conjunto de tokens em minúsculas sem palavras vazias.
    """
    tokens = {match.group(0).lower() for match in TOKEN_REGEX.finditer(text)}
    filtered = {t for t in tokens if t not in STOP_WORDS}
    return filtered or tokens


def compute_token_overlap(query_tokens: set[str], target_tokens: set[str]) -> float:
    """Calcula o índice de sobreposição de tokens entre a consulta e o texto alvo.

    Args:
        query_tokens: Conjunto de tokens da consulta do operador.
        target_tokens: Conjunto de tokens do documento inspecionado.

    Returns:
        Score fracionário de sobreposição entre 0.0 e 1.0.
    """
    if not query_tokens or not target_tokens:
        return 0.0
    intersection = query_tokens.intersection(target_tokens)
    return len(intersection) / len(query_tokens)


class SpecDiscoveryEngine:
    """Motor de descoberta prévia de especificações existentes durante o comando plan."""

    def __init__(
        self,
        specs_dir: Path,
        capabilities_dir: Path | None = None,
    ) -> None:
        """Inicializa o motor com os diretórios de specs e Living Capabilities.

        Args:
            specs_dir: Caminho para o diretório de especificações (ex: spec-hub/specs).
            capabilities_dir: Caminho opcional para `capabilities/` (auto-descoberto se omitido).
        """
        self.specs_dir = specs_dir
        self.capabilities_dir = capabilities_dir

    def _resolve_capabilities_dir(self) -> Path | None:
        """Localiza o diretório `capabilities/` associado ao spec-hub."""
        candidates = [
            self.capabilities_dir,
            self.specs_dir / "capabilities",
            self.specs_dir if self.specs_dir.name == "capabilities" else None,
            self.specs_dir.parent / "capabilities",
        ]
        for candidate in candidates:
            if candidate is not None and candidate.is_dir():
                return candidate
        return None

    def _extract_markdown_heading(self, body: str, fallback: str) -> str:
        """Extrai o primeiro título Markdown (`# ...`) do corpo do documento."""
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                return stripped[2:].strip()
        return fallback

    def discover_related_specs(
        self,
        query_title_or_prompt: str,
        target_capability: str | None = None,
        threshold: float = 0.6,
    ) -> list[SpecMatch]:
        """Inspeciona specs legadas, Living Capabilities e `REQ-*.md`.

        Args:
            query_title_or_prompt: Título proposto ou instrução informada no plan.
            target_capability: Identificador opcional da Business Capability alvo.
            threshold: Limiar mínimo de corte para considerar correspondência relevante.

        Returns:
            Lista de instâncias de SpecMatch ordenadas da maior para a menor similaridade.
        """
        if not query_title_or_prompt.strip():
            return []

        cap_dir = self._resolve_capabilities_dir()
        if not self.specs_dir.is_dir() and cap_dir is None:
            return []

        query_tokens = extract_keywords(query_title_or_prompt)
        query_lower = query_title_or_prompt.lower()
        matches: list[SpecMatch] = []

        if self.specs_dir.is_dir():
            matches.extend(
                self._scan_legacy_specs_dir(
                    query_lower, query_tokens, target_capability, threshold
                )
            )

        if cap_dir is not None:
            matches.extend(
                self._scan_capabilities_dir(
                    cap_dir, query_lower, query_tokens, target_capability, threshold
                )
            )

        matches.sort(
            key=lambda m: (m.similarity_score, 1 if m.spec_id.startswith("REQ-") else 0),
            reverse=True,
        )
        return matches

    def _scan_legacy_specs_dir(
        self,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
        threshold: float,
    ) -> list[SpecMatch]:
        """Inspeciona arquivos `SPEC-*.md` legados no diretório de specs."""
        matches: list[SpecMatch] = []
        for spec_file in sorted(self.specs_dir.iterdir()):
            if not spec_file.is_file() or not spec_file.name.endswith(".md"):
                continue
            if spec_file.name == "SPEC-TEMPLATE.md":
                continue
            match = self._evaluate_spec_file(
                spec_file=spec_file,
                query_lower=query_lower,
                query_tokens=query_tokens,
                target_capability=target_capability,
                threshold=threshold,
            )
            if match is not None:
                matches.append(match)
        return matches

    def _scan_capabilities_dir(
        self,
        capabilities_dir: Path,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
        threshold: float,
    ) -> list[SpecMatch]:
        """Inspeciona Living Capabilities (`<cap>.md`) e requisitos (`REQ-*.md`)."""
        matches: list[SpecMatch] = []
        for cap_subdir in sorted(capabilities_dir.iterdir()):
            if not cap_subdir.is_dir():
                continue
            cap_file = cap_subdir / f"{cap_subdir.name}.md"
            if cap_file.is_file():
                cap_match = self._evaluate_capability_file(
                    cap_file, query_lower, query_tokens, target_capability, threshold
                )
                if cap_match is not None:
                    matches.append(cap_match)
            for req_file in sorted(cap_subdir.glob("REQ-*.md")):
                req_match = self._evaluate_requirement_file(
                    req_file, query_lower, query_tokens, target_capability, threshold
                )
                if req_match is not None:
                    matches.append(req_match)
        return matches

    def _evaluate_requirement_file(
        self,
        req_file: Path,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
        threshold: float,
    ) -> SpecMatch | None:
        """Avalia similaridade de um requisito `REQ-*.md` recomendando `MODIFY_REQ`."""
        frontmatter, body = extract_yaml_frontmatter(
            req_file.read_text(encoding="utf-8")
        )
        if not frontmatter or frontmatter.get("type") not in ("requirement", None):
            return None

        req_id = str(frontmatter.get("req_id") or "")
        if not req_id:
            return None

        capability = strip_wikilink(str(frontmatter.get("capability") or ""))
        title = self._extract_markdown_heading(body, req_id)
        score = self._calculate_similarity_score(
            spec_id=req_id,
            title=title,
            capability=capability,
            bounded_context=capability,
            body=body,
            query_lower=query_lower,
            query_tokens=query_tokens,
            target_capability=target_capability,
        )
        if score < threshold:
            return None

        return SpecMatch(
            spec_id=req_id,
            title=title,
            file_path=str(req_file),
            similarity_score=round(min(score, 1.0), 3),
            matched_capability=capability,
            relevance_summary=f"Correspondência com requisito {req_id} ({capability})",
            recommended_action="MODIFY_REQ",
        )

    def _evaluate_capability_file(
        self,
        cap_file: Path,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
        threshold: float,
    ) -> SpecMatch | None:
        """Avalia similaridade de uma Living Capability recomendando `MODIFY_REQ`."""
        frontmatter, body = extract_yaml_frontmatter(
            cap_file.read_text(encoding="utf-8")
        )
        if not frontmatter or frontmatter.get("type") != "capability":
            return None

        cap_id = str(frontmatter.get("capability_id") or "")
        if not cap_id:
            return None

        title = self._extract_markdown_heading(body, cap_id)
        score = self._calculate_similarity_score(
            spec_id=cap_id,
            title=title,
            capability=cap_id,
            bounded_context=cap_id,
            body=body,
            query_lower=query_lower,
            query_tokens=query_tokens,
            target_capability=target_capability,
        )
        if score < threshold:
            return None

        return SpecMatch(
            spec_id=cap_id,
            title=title,
            file_path=str(cap_file),
            similarity_score=round(min(score, 1.0), 3),
            matched_capability=cap_id,
            relevance_summary=f"Correspondência com capability {cap_id}",
            recommended_action="MODIFY_REQ",
        )

    def _evaluate_spec_file(
        self,
        spec_file: Path,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
        threshold: float,
    ) -> SpecMatch | None:
        """Avalia a similaridade de um arquivo de especificação individual com a consulta.

        Args:
            spec_file: Arquivo Markdown da especificação.
            query_lower: Consulta em minúsculas para correspondência exata de ID.
            query_tokens: Tokens extraídos da consulta.
            target_capability: Business Capability informada ou None.
            threshold: Limiar mínimo de score aceito.

        Returns:
            Instância de SpecMatch se o score atingir o limiar, ou None.
        """
        content = spec_file.read_text(encoding="utf-8")
        frontmatter, body = extract_yaml_frontmatter(content)
        if not frontmatter or not isinstance(frontmatter, dict):
            return None

        spec_id = str(frontmatter.get("spec_id") or "")
        if not spec_id or spec_id == "SPEC-XXX":
            return None

        title = str(frontmatter.get("title") or spec_file.stem)
        capability = str(frontmatter.get("capability") or "")
        bounded_context = str(frontmatter.get("bounded_context") or "")

        score = self._calculate_similarity_score(
            spec_id=spec_id,
            title=title,
            capability=capability,
            bounded_context=bounded_context,
            body=body,
            query_lower=query_lower,
            query_tokens=query_tokens,
            target_capability=target_capability,
        )

        if score < threshold:
            return None

        action = "evolve" if score >= 0.5 else "new_spec"
        summary = f"Correspondência com {spec_id} ({title}) no contexto {bounded_context}"

        return SpecMatch(
            spec_id=spec_id,
            title=title,
            file_path=str(spec_file),
            similarity_score=round(min(score, 1.0), 3),
            matched_capability=capability,
            relevance_summary=summary,
            recommended_action=action,
        )

    def _calculate_similarity_score(
        self,
        spec_id: str,
        title: str,
        capability: str,
        bounded_context: str,
        body: str,
        query_lower: str,
        query_tokens: set[str],
        target_capability: str | None,
    ) -> float:
        """Calcula o score de similaridade ponderado entre campos da spec e a consulta.

        Args:
            spec_id: Identificador da spec (ex: SPEC-008).
            title: Título da especificação.
            capability: Business Capability declarada.
            bounded_context: Bounded context declarado.
            body: Corpo em Markdown da especificação.
            query_lower: String da query em minúsculas.
            query_tokens: Conjunto de tokens da consulta.
            target_capability: Capability alvo informada pelo chamador.

        Returns:
            Valor float ponderado de 0.0 a 1.0.
        """
        if spec_id.lower() in query_lower:
            return 1.0

        title_tokens = extract_keywords(title)
        bc_tokens = extract_keywords(bounded_context)
        body_tokens = extract_keywords(body[:3000])

        all_doc_tokens = title_tokens | bc_tokens | body_tokens
        doc_overlap = compute_token_overlap(query_tokens, all_doc_tokens)
        title_overlap = compute_token_overlap(query_tokens, title_tokens)
        bc_overlap = compute_token_overlap(query_tokens, bc_tokens)

        base_score = (doc_overlap * 0.5) + (title_overlap * 0.3) + (bc_overlap * 0.2)
        relevance_boost = 0.15 if (title_overlap >= 0.5 or bc_overlap >= 0.5) else 0.0

        capability_boost = 0.0
        if target_capability and target_capability.strip().lower() == capability.strip().lower():
            capability_boost = 0.2
        elif capability and compute_token_overlap(query_tokens, extract_keywords(capability)) > 0:
            capability_boost = 0.1

        weighted_score = base_score + relevance_boost + capability_boost
        return min(weighted_score, 1.0)
