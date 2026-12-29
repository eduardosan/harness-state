"""Testes unitários do papel MODULARITY_REVIEWER e integração em 4 camadas (CHG-012 / REQ-AR-05)."""

from pathlib import Path

import pytest

from harness_state.guidelines import SUPERPOWERS_GUIDELINES_BLOCK
from harness_state.installer import install_claude_agents
from harness_state.learner import synthesize_learning_proposals
from harness_state.mcp_server import create_mcp_server
from harness_state.models import (
    AffectedCapability,
    ChangeProposal,
    EscapeStage,
    SubTask,
)
from harness_state.runtimes.pydantic_coder import PydanticCoderRunner
from harness_state.runtimes.roles import (
    ROLE_PERMISSIONS,
    ROLE_TOKEN_BUDGETS,
    AgentRole,
    BehavioralGuidance,
    ModularityFinding,
    ModularityReviewVerdict,
    RoleBriefBuilder,
    RolePermission,
    SplitTarget,
    evaluate_modularity_review_trigger,
    load_language_pack,
)
from harness_state.sensors.modularity_sensor import analyze_diff_modularity


def make_change_proposal() -> ChangeProposal:
    """Cria um ChangeProposal mínimo focado em REQ-AR-05."""
    return ChangeProposal(
        change_id="CHG-012",
        change_type="feature",
        status="APPROVED",
        primary_capability="agent-runtime",
        affected_capabilities=[
            AffectedCapability(
                capability="agent-runtime",
                role="upstream-contract",
                requirements=["REQ-AR-05"],
            )
        ],
    )


def write_mixed_async_file(spoke_dir: Path) -> Path:
    """Grava um arquivo Python com LCOM4 >= 2 e sinal async (PY-12)."""
    target = spoke_dir / "src" / "mixed_service.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "async def parse_manifest(text: str) -> dict:\n"
        "    return normalize_manifest(text)\n\n"
        "def normalize_manifest(text: str) -> dict:\n"
        "    return {'raw': text}\n\n"
        "def sync_git_branch(branch: str) -> str:\n"
        "    return push_git_ref(branch)\n\n"
        "def push_git_ref(ref: str) -> str:\n"
        "    return f'pushed:{ref}'\n",
        encoding="utf-8",
    )
    return target


class RecordingModularityExecutor:
    """Stub determinístico que registra ordem dos papéis e emite findings `must`."""

    def __init__(self, emit_must: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.emit_must = emit_must

    def __call__(self, role: object, brief: str, _spoke_dir: Path) -> str:
        role_val = getattr(role, "value", str(role))
        self.calls.append((role_val, brief))
        if role_val == "modularity_reviewer" and self.emit_must:
            return '{"decision": "split", "findings": [{"severity": "must", "principle": "LCOM4"}]}'
        return f"ok:{role_val}"


@pytest.mark.spec("REQ-AR-05")
def test_modularity_reviewer_skipped_when_sensor_returns_skip(tmp_path: Path) -> None:
    """Business Rule: Quando modularity_sensor retorna SKIP, MODULARITY_REVIEWER não é invocado (0 tokens)."""
    src_file = tmp_path / "src" / "cohesive.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    diff = (
        "diff --git a/src/cohesive.py b/src/cohesive.py\n"
        "+++ b/src/cohesive.py\n"
        "+def add(a: int, b: int) -> int:\n"
        "+    return a + b\n"
    )
    decision = evaluate_modularity_review_trigger(
        diff=diff,
        language="python",
        repo_dir=tmp_path,
        target_files=[src_file],
    )
    assert decision.should_invoke is False
    assert decision.permission == RolePermission.READ_ONLY
    assert decision.max_rounds == 1

    executor = RecordingModularityExecutor()
    runner = PydanticCoderRunner(role_executor=executor)
    spec_path = tmp_path / "CHG-012.md"
    spec_path.write_text("# CHG-012", encoding="utf-8")
    task = SubTask(id="t1", repo="demo", wave=1, branch="feat/t1")
    steps = runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff=diff,
    )
    assert "modularity_reviewer" not in [step.role.value for step in steps]


@pytest.mark.spec("REQ-AR-05")
def test_modularity_reviewer_runs_before_idiom_reviewer(tmp_path: Path) -> None:
    """Business Rule: Quando ambos os revisores disparam, MODULARITY_REVIEWER executa ANTES do IDIOM_REVIEWER."""
    target = write_mixed_async_file(tmp_path)
    diff = (
        "diff --git a/src/mixed_service.py b/src/mixed_service.py\n"
        "+++ b/src/mixed_service.py\n"
        f"+{target.read_text(encoding='utf-8').splitlines()[0]}\n"
    )
    spec_path = tmp_path / "CHG-012.md"
    spec_path.write_text("# CHG-012", encoding="utf-8")
    task = SubTask(id="t1", repo="demo", wave=1, branch="feat/t1")

    executor = RecordingModularityExecutor(emit_must=False)
    runner = PydanticCoderRunner(role_executor=executor)
    steps = runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff=diff,
    )
    roles = [step.role.value for step in steps]
    assert roles == ["coder", "modularity_reviewer", "idiom_reviewer", "verifier"]


@pytest.mark.spec("REQ-AR-05")
def test_modularity_reviewer_brief_educational_and_contract_facade_invariant(
    tmp_path: Path,
) -> None:
    """Business Rule: Brief do MODULARITY_REVIEWER é read-only, educativo, inclui filtros Parnas/Ousterhout/Connascence e invariante de fachada."""
    target = write_mixed_async_file(tmp_path)
    report = analyze_diff_modularity(
        repo_dir=tmp_path,
        target_files=[target],
        language="python",
    )
    builder = RoleBriefBuilder(language="python")
    brief = builder.build(
        role=AgentRole.MODULARITY_REVIEWER,
        change=make_change_proposal(),
        target_files=[target],
        repo_dir=tmp_path,
        modularity_report=report,
    )

    assert ROLE_PERMISSIONS[AgentRole.MODULARITY_REVIEWER] == RolePermission.READ_ONLY
    assert ROLE_TOKEN_BUDGETS[AgentRole.MODULARITY_REVIEWER] == 2000
    assert "Permission: read_only" in brief
    assert "Parnas" in brief
    assert "Ousterhout" in brief
    assert "Connascence" in brief
    assert "anti_split_pair" in brief
    assert "behavioral_guidance" in brief
    assert "why_keep_together" in brief
    assert "propose_spec_amendment" in brief
    assert "__all__" in brief

    verdict = ModularityReviewVerdict(
        decision="split",
        findings=[
            ModularityFinding(
                severity="must",
                principle="LCOM4",
                why_split="Dois componentes desconexos.",
                why_keep_together="Manter parse e normalize juntos.",
                split_plan=[
                    SplitTarget(
                        target_module="manifest_parser.py",
                        symbols=["parse_manifest", "normalize_manifest"],
                        public_api=["parse_manifest"],
                    )
                ],
                behavioral_guidance=BehavioralGuidance(
                    do="Expor fachada via __all__ em __init__.py.",
                    dont="Não criar utils.py genérico.",
                    rationale="Preserva módulos profundos e baixo acoplamento.",
                ),
            )
        ],
    )
    assert verdict.decision == "split"
    assert verdict.findings[0].behavioral_guidance.do.startswith("Expor fachada")


@pytest.mark.spec("REQ-AR-05")
def test_modularity_reviewer_caps_at_one_structural_round(tmp_path: Path) -> None:
    """Business Rule: Findings `must` do MODULARITY_REVIEWER executam no máximo 1 volta estrutural no CODER antes do IDIOM_REVIEWER."""
    target = write_mixed_async_file(tmp_path)
    diff = (
        "diff --git a/src/mixed_service.py b/src/mixed_service.py\n"
        "+++ b/src/mixed_service.py\n"
        f"+{target.read_text(encoding='utf-8').splitlines()[0]}\n"
    )
    spec_path = tmp_path / "CHG-012.md"
    spec_path.write_text("# CHG-012", encoding="utf-8")
    task = SubTask(id="t1", repo="demo", wave=1, branch="feat/t1")

    executor = RecordingModularityExecutor(emit_must=True)
    runner = PydanticCoderRunner(role_executor=executor)
    steps = runner.execute_role_pipeline(
        task=task,
        spec_path=spec_path,
        spoke_dir=tmp_path,
        diff=diff,
    )
    roles = [step.role.value for step in steps]
    assert roles == [
        "coder",
        "modularity_reviewer",
        "coder",
        "idiom_reviewer",
        "verifier",
    ]


@pytest.mark.spec("REQ-AR-05")
@pytest.mark.parametrize(
    ("language", "expected_marker"),
    [
        ("python", "__all__"),
        ("go", "internal/"),
        ("typescript", "index.ts"),
    ],
)
def test_coder_brief_includes_layer4_modularity_prevention_for_all_languages(
    language: str,
    expected_marker: str,
) -> None:
    """Business Rule: Language Packs python, go e typescript carregam prevenção modular da Camada 4 no brief do CODER."""
    pack = load_language_pack(language)
    assert pack.modularity is not None
    assert pack.modularity.max_modularity_rounds == 1
    assert expected_marker in pack.load_modularity_prevention_rule()

    builder = RoleBriefBuilder(language=language)
    brief = builder.build(
        role=AgentRole.CODER,
        change=make_change_proposal(),
        target_files=[],
    )
    assert "Modularity Prevention Rules" in brief
    assert expected_marker in brief


@pytest.mark.spec("REQ-AR-05")
def test_mcp_server_and_installer_expose_modularity_reviewer(tmp_path: Path) -> None:
    """Business Rule: harness-mcp, instalador e diretrizes expõem MODULARITY_REVIEWER preservando <= 25 linhas."""
    hub_dir = tmp_path / "demo-spec-hub"
    (hub_dir / "capabilities").mkdir(parents=True)
    (hub_dir / "changes" / "active").mkdir(parents=True)
    change_file = hub_dir / "changes" / "active" / "CHG-012.md"
    change_file.write_text(
        "---\n"
        "type: change\n"
        "change_id: CHG-012\n"
        "change_type: feature\n"
        "status: APPROVED\n"
        "primary_capability: agent-runtime\n"
        "affected_capabilities: []\n"
        "prompts: []\n"
        "execution_waves: []\n"
        "---\n\n# CHG-012\n",
        encoding="utf-8",
    )
    spoke_dir = tmp_path / "demo-spoke"
    target = write_mixed_async_file(spoke_dir)

    server = create_mcp_server(hub_dir, tmp_path)
    brief_res = server.call_tool(
        "get_role_brief",
        {
            "role": "modularity_reviewer",
            "change_path": str(change_file),
            "target_files": [str(target)],
            "repo_dir": str(spoke_dir),
        },
    )
    assert brief_res["role"] == "modularity_reviewer"
    assert brief_res["permission"] == "read_only"
    assert "Parnas" in brief_res["brief"]

    sensor_res = server.call_tool("run_sensors", {"repo_dir": str(spoke_dir)})
    assert "modularity_report" in sensor_res
    assert sensor_res["modularity_review_recommended"] is True

    installed = install_claude_agents(tmp_path / "agent-target")
    assert ".claude/agents/harness-modularity-reviewer.md" in installed
    assert "MODULARITY_REVIEWER" in SUPERPOWERS_GUIDELINES_BLOCK
    assert len(SUPERPOWERS_GUIDELINES_BLOCK.splitlines()) <= 25


@pytest.mark.spec("REQ-AR-05")
def test_learner_synthesizes_modularity_must_findings_into_prevention_proposals() -> None:
    """Business Rule: Findings `must` recorrentes do MODULARITY_REVIEWER viram propostas LANGUAGE_PACK_GAP (P2) ou ROLE_PROMPT_GAP (P4)."""
    sensor_events = [
        {
            "violation_type": "LCOM4",
            "tool": "modularity_reviewer",
            "count": 3,
            "target_repo": "eduardosan/harness-state",
            "language": "python",
        },
        {
            "violation_type": "PARNAS_BOUNDARY",
            "tool": "modularity_reviewer",
            "count": 2,
            "target_repo": "eduardosan/harness-state",
            "escape_stage": "role_prompt_gap",
        },
    ]
    proposals = synthesize_learning_proposals(sensor_events, [])
    assert any(
        prop.priority == 2
        and prop.escape_stage == EscapeStage.LANGUAGE_PACK_GAP
        and "catalog/languages/python/" in prop.target_path
        for prop in proposals
    )
    assert any(
        prop.priority == 4 and prop.escape_stage == EscapeStage.ROLE_PROMPT_GAP
        for prop in proposals
    )


@pytest.mark.spec("REQ-AR-02")
def test_all_agent_prompts_are_in_english() -> None:
    """Business Rule: Todos os prompts de agentes, briefs e diretrizes de RCA devem estar em inglês."""
    from harness_state.runtimes.roles import ROLE_OBJECTIVES

    forbidden_pt_markers = (
        "Você é",
        "Regras Estritas",
        "Somente leitura",
        "Proibição de Mascaramento",
        "Diagrama de Ishikawa",
        "5 Porquês",
        "Deep Specs Roteadas",
        "Regras Preventivas",
    )
    repo_root = Path(__file__).resolve().parents[2]
    prompt_files = [
        *sorted((repo_root / "src/harness_state/catalog/agents").glob("harness-*.md")),
        repo_root / "src/harness_state/catalog/prompts/rca_guidelines.md",
        repo_root / "specs/prompts/rca_guidelines.md",
        repo_root / "specs/prompts/python_guidelines.md",
        repo_root / "specs/prompts/spec_guidelines.md",
        *sorted((repo_root / "src/harness_state/catalog/languages").glob("*/modularity_prevention.md")),
    ]
    assert len(prompt_files) >= 14
    for pfile in prompt_files:
        text = pfile.read_text(encoding="utf-8")
        for marker in forbidden_pt_markers:
            assert marker not in text, f"{marker!r} encontrado em {pfile}"

    for role, objective in ROLE_OBJECTIVES.items():
        for marker in forbidden_pt_markers:
            assert marker not in objective, f"{marker!r} encontrado em ROLE_OBJECTIVES[{role}]"
    for marker in forbidden_pt_markers:
        assert marker not in SUPERPOWERS_GUIDELINES_BLOCK
