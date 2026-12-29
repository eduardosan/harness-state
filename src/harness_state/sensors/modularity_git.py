"""Análise evolutiva de acoplamento lógico via histórico Git (Camada 3).

Implementa as métricas descritas em ``docs/architecture/modularity-coupling-theory.md``:
- *Divergent Change* ``D(f)`` (Gall, Hajek & Jazayeri);
- *Co-Change Coupling* ``H(C_i, C_j) = P(C_j muda | C_i muda)`` (Zimmermann et al., Tornhill);
- Veto ``anti_split_pairs`` quando ``max(H(i, j), H(j, i)) >= theta_H``;
- Política neutra ``history_status = "new_file"`` para arquivos sem histórico suficiente.
"""

import re
import subprocess
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, Field

HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


class CoChangePair(BaseModel):
    """Par de clusters acoplados temporalmente no histórico de commits."""

    cluster_a: int
    cluster_b: int
    confidence_a_to_b: float
    confidence_b_to_a: float
    shared_commits: int

    def __repr__(self) -> str:
        """Representação informativa do par de co-alteração."""
        return (
            f"CoChangePair({self.cluster_a}<->{self.cluster_b}, "
            f"shared={self.shared_commits}, "
            f"max_h={max(self.confidence_a_to_b, self.confidence_b_to_a):.2f})"
        )


class GitEvolutionReport(BaseModel):
    """Relatório da Camada 3 (histórico Git) para um arquivo analisado."""

    history_status: str = "new_file"
    commits_analyzed: int = 0
    divergent_change_score: float = 0.0
    co_change_pairs: list[CoChangePair] = Field(default_factory=list)
    anti_split_pairs: list[tuple[int, int]] = Field(default_factory=list)

    def __repr__(self) -> str:
        """Representação informativa do relatório evolutivo."""
        return (
            f"GitEvolutionReport(status={self.history_status!r}, "
            f"commits={self.commits_analyzed}, "
            f"divergent={self.divergent_change_score:.2f}, "
            f"anti_split={len(self.anti_split_pairs)})"
        )


def parse_hunk_new_lines(hunk_line: str) -> set[int]:
    """Extrai o conjunto de linhas do lado novo tocadas por um cabeçalho ``@@``."""
    match = HUNK_HEADER_RE.match(hunk_line)
    if match is None:
        return set()
    start = int(match.group(1))
    count = int(match.group(2)) if match.group(2) is not None else 1
    if count <= 0:
        return {max(1, start)}
    return set(range(start, start + count))


def parse_git_log_commit_lines(raw_log: str) -> list[set[int]]:
    """Converte saída ``git log --unified=0 --format=COMMIT:%H`` em linhas por commit."""
    commits: list[set[int]] = []
    current_lines: set[int] | None = None
    for line in raw_log.splitlines():
        if line.startswith("COMMIT:"):
            if current_lines is not None:
                commits.append(current_lines)
            current_lines = set()
            continue
        if current_lines is not None and line.startswith("@@ "):
            current_lines.update(parse_hunk_new_lines(line))
    if current_lines is not None:
        commits.append(current_lines)
    return [lines for lines in commits if lines]


def build_cluster_line_ranges(
    clusters: list[list[str]],
    symbol_line_ranges: dict[str, tuple[int, int]],
) -> dict[int, list[tuple[int, int]]]:
    """Mapeia índice de cluster para intervalos de linha ``(start, end)`` de seus símbolos."""
    ranges: dict[int, list[tuple[int, int]]] = {}
    for idx, symbols in enumerate(clusters):
        ranges[idx] = [
            symbol_line_ranges[sym]
            for sym in symbols
            if sym in symbol_line_ranges
        ]
    return ranges


def find_touched_clusters(
    changed_lines: set[int],
    cluster_ranges: dict[int, list[tuple[int, int]]],
) -> set[int]:
    """Retorna índices de clusters cujas faixas de linha interceptam ``changed_lines``."""
    touched: set[int] = set()
    for cluster_idx, intervals in cluster_ranges.items():
        for start, end in intervals:
            if any(start <= line_num <= end for line_num in changed_lines):
                touched.add(cluster_idx)
                break
    return touched


def compute_co_change_metrics(
    cluster_commits: dict[int, int],
    pair_commits: dict[tuple[int, int], int],
    co_change_threshold: float,
    min_support: int,
) -> tuple[list[CoChangePair], list[tuple[int, int]]]:
    """Calcula probabilidades condicionais ``H(C_i, C_j)`` e pares ``anti_split_pairs``."""
    pairs: list[CoChangePair] = []
    anti_split: list[tuple[int, int]] = []
    for (idx_a, idx_b), shared in sorted(pair_commits.items()):
        count_a = cluster_commits.get(idx_a, 0)
        count_b = cluster_commits.get(idx_b, 0)
        h_ab = (shared / count_a) if count_a > 0 else 0.0
        h_ba = (shared / count_b) if count_b > 0 else 0.0
        pair = CoChangePair(
            cluster_a=idx_a,
            cluster_b=idx_b,
            confidence_a_to_b=round(h_ab, 4),
            confidence_b_to_a=round(h_ba, 4),
            shared_commits=shared,
        )
        pairs.append(pair)
        if shared >= min_support and max(h_ab, h_ba) >= co_change_threshold:
            anti_split.append((idx_a, idx_b))
    return pairs, anti_split


def resolve_relative_repo_path(repo_dir: Path, file_path: Path) -> str | None:
    """Retorna caminho relativo POSIX de ``file_path`` dentro de ``repo_dir``."""
    resolved_repo = repo_dir.resolve()
    resolved_file = file_path.resolve()
    if not resolved_file.is_relative_to(resolved_repo):
        return None
    return resolved_file.relative_to(resolved_repo).as_posix()


def is_bulk_commit_touch(
    touched_count: int,
    total_clusters: int,
    max_bulk_cluster_ratio: float,
) -> bool:
    """Indica se o commit tocou uma fração massiva dos clusters (bulk/init commit)."""
    if total_clusters < 4 or max_bulk_cluster_ratio <= 0.0:
        return False
    return (touched_count / total_clusters) > max_bulk_cluster_ratio


def tally_commit_cluster_touches(
    commit_line_sets: list[set[int]],
    cluster_ranges: dict[int, list[tuple[int, int]]],
    total_clusters: int,
    max_bulk_cluster_ratio: float = 0.6,
) -> tuple[int, int, dict[int, int], dict[tuple[int, int], int]]:
    """Contabiliza commits que tocam clusters individuais e pares co-alterados."""
    relevant_commits = 0
    divergent_commits = 0
    cluster_commits: dict[int, int] = defaultdict(int)
    pair_commits: dict[tuple[int, int], int] = defaultdict(int)

    for changed_lines in commit_line_sets:
        touched = sorted(find_touched_clusters(changed_lines, cluster_ranges))
        if not touched:
            continue
        relevant_commits += 1
        if 0 < len(touched) < total_clusters:
            divergent_commits += 1
        if is_bulk_commit_touch(len(touched), total_clusters, max_bulk_cluster_ratio):
            continue
        for idx in touched:
            cluster_commits[idx] += 1
        for pos, idx_a in enumerate(touched):
            for idx_b in touched[pos + 1 :]:
                pair_commits[(idx_a, idx_b)] += 1
    return relevant_commits, divergent_commits, cluster_commits, pair_commits


def analyze_git_evolution(
    repo_dir: Path,
    file_path: Path,
    clusters: list[list[str]],
    symbol_line_ranges: dict[str, tuple[int, int]],
    window: int = 50,
    co_change_threshold: float = 0.7,
    min_support: int = 2,
    max_bulk_cluster_ratio: float = 0.6,
) -> GitEvolutionReport:
    """Analisa histórico Git recente para calcular Divergent Change e Co-Change veto."""
    rel_path = resolve_relative_repo_path(repo_dir, file_path)
    if rel_path is None or not (repo_dir / ".git").exists():
        return GitEvolutionReport(history_status="new_file")

    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "log",
            f"-n{max(1, window)}",
            "--unified=0",
            "--format=COMMIT:%H",
            "--",
            rel_path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return GitEvolutionReport(history_status="new_file")

    commit_line_sets = parse_git_log_commit_lines(proc.stdout)
    if len(commit_line_sets) < min_support:
        return GitEvolutionReport(
            history_status="new_file",
            commits_analyzed=len(commit_line_sets),
        )

    cluster_ranges = build_cluster_line_ranges(clusters, symbol_line_ranges)
    relevant, divergent, cluster_commits, pair_commits = tally_commit_cluster_touches(
        commit_line_sets,
        cluster_ranges,
        len(clusters),
        max_bulk_cluster_ratio=max_bulk_cluster_ratio,
    )
    divergent_score = (divergent / relevant) if relevant > 0 else 0.0
    pairs, anti_split = compute_co_change_metrics(
        cluster_commits, pair_commits, co_change_threshold, min_support
    )
    return GitEvolutionReport(
        history_status="analyzed",
        commits_analyzed=len(commit_line_sets),
        divergent_change_score=round(divergent_score, 4),
        co_change_pairs=pairs,
        anti_split_pairs=anti_split,
    )
