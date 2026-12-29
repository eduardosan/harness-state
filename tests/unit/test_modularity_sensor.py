"""Testes unitários do sensor agnóstico de modularidade e acoplamento (CHG-012 / REQ-AR-05)."""

import json
import subprocess
from pathlib import Path

import pytest

from harness_state.sensors.modularity_sensor import (
    DependencyEdge,
    GraphExtractor,
    ModularityThresholds,
    SymbolDependencyGraph,
    SymbolNode,
    TreeSitterGraphExtractor,
    analyze_diff_modularity,
    analyze_git_evolution,
    compute_graph_density,
    compute_lcom4,
    compute_martin_metrics,
    compute_modularity_q,
    compute_tarjan_scc,
    detect_leiden_communities,
    evaluate_file_modularity,
)


def init_git_repo(repo_dir: Path) -> None:
    """Inicializa um repositório Git temporário com identidade local."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )


def commit_file_content(
    repo_dir: Path,
    rel_path: str,
    content: str,
    message: str,
) -> None:
    """Grava e commita um arquivo no repositório Git temporário."""
    target = repo_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo_dir), "add", rel_path],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", message],
        check=True,
        capture_output=True,
    )


@pytest.mark.spec("REQ-AR-05")
def test_tree_sitter_extracts_python_go_typescript_symbol_graphs(
    tmp_path: Path,
) -> None:
    """Business Rule: TreeSitterGraphExtractor satisfaz GraphExtractor e gera IR JSON para Python, Go e TypeScript."""
    extractor = TreeSitterGraphExtractor()
    assert isinstance(extractor, GraphExtractor)

    py_file = tmp_path / "service.py"
    py_file.write_text(
        "import json\n\n"
        "def parse_payload(raw: str) -> dict:\n"
        '    """Lê JSON."""\n'
        "    return json.loads(raw)\n\n"
        "def validate_payload(raw: str) -> bool:\n"
        "    data = parse_payload(raw)\n"
        "    return bool(data)\n",
        encoding="utf-8",
    )
    py_graph = extractor.extract_file_graph(py_file, language="python")
    py_names = {node.name for node in py_graph.nodes}
    assert {"parse_payload", "validate_payload"}.issubset(py_names)
    assert "json" in py_graph.external_imports
    assert py_graph.edges
    parsed_json = json.loads(py_graph.model_dump_json())
    assert parsed_json["language"] == "python"

    go_file = tmp_path / "service.go"
    go_file.write_text(
        'package service\n\nimport "fmt"\n\n'
        "func FormatName(name string) string {\n"
        '    return fmt.Sprintf("hi %s", name)\n'
        "}\n\n"
        "func Greet(name string) string {\n"
        "    return FormatName(name)\n"
        "}\n",
        encoding="utf-8",
    )
    go_graph = extractor.extract_file_graph(go_file, language="go")
    go_names = {node.name for node in go_graph.nodes}
    assert {"FormatName", "Greet"}.issubset(go_names)
    assert "fmt" in go_graph.external_imports
    assert go_graph.edges

    ts_file = tmp_path / "widget.ts"
    ts_file.write_text(
        'import { format } from "./fmt";\n\n'
        "export function helper(value: string): string {\n"
        "  return format(value);\n"
        "}\n\n"
        "export const renderWidget = (value: string): string => {\n"
        "  return helper(value);\n"
        "};\n",
        encoding="utf-8",
    )
    ts_graph = extractor.extract_file_graph(ts_file, language="typescript")
    ts_names = {node.name for node in ts_graph.nodes}
    assert {"helper", "renderWidget"}.issubset(ts_names)
    assert "./fmt" in ts_graph.external_imports
    assert ts_graph.edges


@pytest.mark.spec("REQ-AR-05")
def test_lcom4_detects_cohesive_vs_disconnected_clusters(tmp_path: Path) -> None:
    """Business Rule: LCOM4 == 1 resulta em SKIP; LCOM4 >= 2 com clusters não-triviais dispara REVIEW."""
    cohesive_file = tmp_path / "cohesive.py"
    cohesive_file.write_text(
        "def step_a(x: int) -> int:\n    return step_b(x) + 1\n\n"
        "def step_b(x: int) -> int:\n    return step_c(x) * 2\n\n"
        "def step_c(x: int) -> int:\n    return step_d(x) - 1\n\n"
        "def step_d(x: int) -> int:\n    return x + 10\n",
        encoding="utf-8",
    )
    cohesive_report = evaluate_file_modularity(cohesive_file, language="python")
    assert cohesive_report.lcom4 == 1
    assert cohesive_report.gate == "SKIP"

    disconnected_file = tmp_path / "mixed.py"
    disconnected_file.write_text(
        "def parse_manifest(text: str) -> dict:\n"
        "    return normalize_manifest(text)\n\n"
        "def normalize_manifest(text: str) -> dict:\n"
        "    return {'raw': text}\n\n"
        "def sync_git_branch(branch: str) -> str:\n"
        "    return push_git_ref(branch)\n\n"
        "def push_git_ref(ref: str) -> str:\n"
        "    return f'pushed:{ref}'\n",
        encoding="utf-8",
    )
    mixed_report = evaluate_file_modularity(
        disconnected_file,
        language="python",
        thresholds=ModularityThresholds(v_min=4),
    )
    assert mixed_report.lcom4 == 2
    assert mixed_report.gate == "REVIEW"
    assert "lcom4" in mixed_report.trigger_reasons


@pytest.mark.spec("REQ-AR-05")
def test_leiden_communities_and_modularity_delta_q() -> None:
    """Business Rule: Dois clusters densos ligados por ponte única (LCOM4 == 1) são separados por Leiden com delta_q > 0."""
    nodes = [
        SymbolNode(
            symbol_id=name,
            name=name,
            kind="function",
            start_line=idx * 5 + 1,
            end_line=idx * 5 + 4,
            signature=f"def {name}()",
        )
        for idx, name in enumerate(["a1", "a2", "a3", "b1", "b2", "b3"])
    ]
    edges = [
        DependencyEdge(source="a1", target="a2", weight=3.0, kind="call"),
        DependencyEdge(source="a2", target="a3", weight=3.0, kind="call"),
        DependencyEdge(source="a1", target="a3", weight=3.0, kind="call"),
        DependencyEdge(source="b1", target="b2", weight=3.0, kind="call"),
        DependencyEdge(source="b2", target="b3", weight=3.0, kind="call"),
        DependencyEdge(source="b1", target="b3", weight=3.0, kind="call"),
        DependencyEdge(source="a3", target="b1", weight=0.5, kind="call"),
    ]
    graph = SymbolDependencyGraph(
        file_path="bridge.py",
        language="python",
        nodes=nodes,
        edges=edges,
    )
    lcom4, _ = compute_lcom4(graph)
    assert lcom4 == 1

    communities, delta_q = detect_leiden_communities(graph)
    assert len(communities) == 2
    assert delta_q > 0.3
    normalized_partition = {
        node: idx for idx, cluster in enumerate(communities) for node in cluster
    }
    assert compute_modularity_q(graph, normalized_partition) == pytest.approx(delta_q)
    assert compute_graph_density(graph) < 0.6


@pytest.mark.spec("REQ-AR-05")
def test_tarjan_scc_and_martin_coupling_metrics(tmp_path: Path) -> None:
    """Business Rule: Tarjan SCC detecta ciclo entre módulos e Martin calcula Ca, Ce e Instabilidade."""
    adjacency = {
        "a": ["b", "c"],
        "b": ["a"],
        "c": [],
        "d": ["a"],
    }
    cycles = compute_tarjan_scc(adjacency)
    assert cycles == [["a", "b"]]

    ca, ce, instability = compute_martin_metrics("a", adjacency)
    assert ca == 2
    assert ce == 2
    assert instability == pytest.approx(0.5)

    # Arquivo pequeno dentro de ciclo dispara REVIEW mesmo abaixo de v_min
    (tmp_path / "alpha.py").write_text(
        "import beta\n\ndef run_alpha() -> int:\n    return beta.run_beta()\n",
        encoding="utf-8",
    )
    (tmp_path / "beta.py").write_text(
        "import alpha\n\ndef run_beta() -> int:\n    return alpha.run_alpha()\n",
        encoding="utf-8",
    )
    report = analyze_diff_modularity(
        repo_dir=tmp_path,
        target_files=[tmp_path / "alpha.py"],
        language="python",
    )
    assert report.should_review is True
    assert report.cycles
    assert "cycle" in report.files[0].trigger_reasons


@pytest.mark.spec("REQ-AR-05")
def test_git_evolution_divergent_change_and_co_change_veto(tmp_path: Path) -> None:
    """Business Rule: Git evolution calcula Divergent Change, veta anti_split_pair em co-alteração alta e trata arquivo novo como neutro."""
    repo_dir = tmp_path / "repo"
    init_git_repo(repo_dir)

    rel_div = "div.py"
    symbol_ranges = {
        "alpha": (1, 3),
        "beta": (4, 6),
    }
    commit_file_content(
        repo_dir,
        rel_div,
        "def alpha():\n    return 1\n\ndef beta():\n    return 1\n",
        "init",
    )
    commit_file_content(
        repo_dir,
        rel_div,
        "def alpha():\n    return 2\n\ndef beta():\n    return 1\n",
        "change alpha",
    )
    commit_file_content(
        repo_dir,
        rel_div,
        "def alpha():\n    return 2\n\ndef beta():\n    return 2\n",
        "change beta",
    )
    div_report = analyze_git_evolution(
        repo_dir=repo_dir,
        file_path=repo_dir / rel_div,
        clusters=[["alpha"], ["beta"]],
        symbol_line_ranges=symbol_ranges,
        window=50,
        co_change_threshold=0.7,
        min_support=2,
    )
    assert div_report.history_status == "analyzed"
    assert div_report.divergent_change_score > 0.5
    assert div_report.anti_split_pairs == []

    rel_co = "coupled.py"
    commit_file_content(
        repo_dir,
        rel_co,
        "def alpha():\n    return 10\n\ndef beta():\n    return 10\n",
        "init coupled",
    )
    commit_file_content(
        repo_dir,
        rel_co,
        "def alpha():\n    return 20\n\ndef beta():\n    return 20\n",
        "co-change 1",
    )
    commit_file_content(
        repo_dir,
        rel_co,
        "def alpha():\n    return 30\n\ndef beta():\n    return 30\n",
        "co-change 2",
    )
    co_report = analyze_git_evolution(
        repo_dir=repo_dir,
        file_path=repo_dir / rel_co,
        clusters=[["alpha"], ["beta"]],
        symbol_line_ranges=symbol_ranges,
        window=50,
        co_change_threshold=0.7,
        min_support=2,
    )
    assert co_report.history_status == "analyzed"
    assert len(co_report.anti_split_pairs) == 1

    new_file = repo_dir / "brand_new.py"
    new_file.write_text("def alpha():\n    return 1\n", encoding="utf-8")
    new_report = analyze_git_evolution(
        repo_dir=repo_dir,
        file_path=new_file,
        clusters=[["alpha"]],
        symbol_line_ranges={"alpha": (1, 2)},
    )
    assert new_report.history_status == "new_file"
    assert new_report.anti_split_pairs == []


@pytest.mark.spec("REQ-AR-05")
def test_noise_floor_skips_trivial_file_zero_tokens(tmp_path: Path) -> None:
    """Business Rule: Arquivo trivial abaixo de v_min e sem ciclo retorna SKIP (0 tokens)."""
    tiny = tmp_path / "tiny.py"
    tiny.write_text(
        "def alpha() -> int:\n    return 1\n\ndef beta() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    report = evaluate_file_modularity(
        tiny,
        language="python",
        thresholds=ModularityThresholds(v_min=4),
    )
    assert report.symbol_count == 2
    assert report.gate == "SKIP"
    assert report.trigger_reasons == []
