"""Testes unitários para validação dos workflows reutilizáveis e templates justfile (SPEC-009G)."""

from pathlib import Path

import pytest
import yaml

from harness_state.flywheel import (
    LEGACY_FLYWHEEL_WORKFLOW_NAMES,
    render_flywheel_workflows,
)
from harness_state.installer import get_catalog_root, install_module_harness
from harness_state.sensors.cicd_sensor import CICDValidator


def test_reusable_workflows_exist_and_are_valid_yaml() -> None:
    """Business Rule: Workflows reutilizáveis em .github/workflows/ devem existir e ter sintaxe YAML válida."""
    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    reusable_workflows = [
        "reusable-spec-ci.yml",
        "reusable-tag-evaluation.yml",
        "reusable-release.yml",
        "reusable-test.yml",
        "reusable-capabilities-sync.yml",
        "reusable-hub-update.yml",
        "reusable-spec-dispatch.yml",
        "reusable-spec-lint.yml",
        "reusable-flywheel-release.yml",
        "reusable-dependency-update.yml",
        "reusable-cross-repo-gate.yml",
        "reusable-bug-post-merge.yml",
        "reusable-agentic-harness.yml",
        "reusable-flywheel-learner.yml",
    ]

    for workflow_name in reusable_workflows:
        workflow_path = workflows_dir / workflow_name
        assert workflow_path.is_file(), f"Workflow {workflow_name} não encontrado."

        content = workflow_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
        assert isinstance(parsed, dict), f"Conteúdo do workflow {workflow_name} inválido."
        assert "name" in parsed
        assert "jobs" in parsed


def test_reusable_spec_ci_contains_evals_and_cache() -> None:
    """Business Rule: reusable-spec-ci.yml deve executar evals respeitando controle de recursos e cache."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow_path = repo_root / ".github" / "workflows" / "reusable-spec-ci.yml"

    content = workflow_path.read_text(encoding="utf-8")
    assert "pytest" in content
    assert "actions/cache@v" in content
    assert "workflow_call" in content


def test_reusable_tag_evaluation_contains_fast_judge_mode() -> None:
    """Business Rule: reusable-tag-evaluation.yml deve suportar fast mode com voto único e expor outputs."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow_path = repo_root / ".github" / "workflows" / "reusable-tag-evaluation.yml"

    content = workflow_path.read_text(encoding="utf-8")
    assert "--fast" in content
    assert "compliance_score" in content
    assert "status" in content
    assert "workflow_call" in content


def test_reusable_release_contains_workflow_call_and_semver() -> None:
    """Business Rule: reusable-release.yml deve ser invocável via workflow_call e orquestrar SemVer."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow_path = repo_root / ".github" / "workflows" / "reusable-release.yml"

    content = workflow_path.read_text(encoding="utf-8")
    assert "workflow_call" in content
    assert "reusable-tag-evaluation.yml" in content


def test_justfile_templates_contain_judge_local_recipe() -> None:
    """Business Rule: Templates de justfile poliglota e raiz devem expor a receita judge-local."""
    repo_root = Path(__file__).resolve().parents[2]

    justfiles_to_check = [
        repo_root / "justfile",
        repo_root / "src" / "harness_state" / "catalog" / "pipeline" / "python" / "justfile",
        repo_root / "src" / "harness_state" / "catalog" / "pipeline" / "go" / "justfile",
        repo_root / "src" / "harness_state" / "catalog" / "pipeline" / "typescript" / "justfile",
    ]

    for justfile_path in justfiles_to_check:
        assert justfile_path.is_file(), f"Justfile {justfile_path} não encontrado."
        content = justfile_path.read_text(encoding="utf-8")
        assert "judge-local:" in content, f"Receita judge-local ausente em {justfile_path}"
        assert "harness judge --local" in content


def test_harness_judge_verification_skill_mirror_identity() -> None:
    """Business Rule: A skill harness-judge-verification no catálogo e em .claude/skills deve ser idêntica."""
    repo_root = Path(__file__).resolve().parents[2]
    catalog_skill = (
        repo_root / "src" / "harness_state" / "catalog" / "skills" / "common"
        / "harness-judge-verification" / "SKILL.md"
    )
    installed_skill = (
        repo_root / ".claude" / "skills" / "harness-judge-verification" / "SKILL.md"
    )

    assert catalog_skill.is_file(), "Skill harness-judge-verification ausente no catálogo."
    assert installed_skill.is_file(), "Skill harness-judge-verification ausente em .claude/skills."

    catalog_text = catalog_skill.read_text(encoding="utf-8")
    installed_text = installed_skill.read_text(encoding="utf-8")
    assert catalog_text == installed_text
    assert "harness judge --local" in catalog_text
    assert "Gate Integrity & Test Preservation" in catalog_text
    assert "No Error Masking" in catalog_text
    assert "Public Contract Preservation" in catalog_text


def test_release_workflow_contains_notify_slackbot() -> None:
    """Business Rule: release.yml deve despachar core-released para harness-slack-bot."""
    repo_root = Path(__file__).resolve().parents[2]
    workflow_path = repo_root / ".github" / "workflows" / "release.yml"

    content = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(content)
    assert isinstance(parsed, dict)
    assert "notify-slackbot" in parsed.get("jobs", {})
    assert "repos/eduardosan/harness-slack-bot/dispatches" in content


def test_bug_post_merge_template_uses_bot_app_id() -> None:
    """Business Rule: O template bug-post-merge.yml no catálogo deve usar BOT_APP_ID e não referenciar paralax-ia."""
    repo_root = Path(__file__).resolve().parents[2]
    template_path = (
        repo_root
        / "src"
        / "harness_state"
        / "catalog"
        / "pipeline"
        / "common"
        / "bug-post-merge.yml"
    )
    assert template_path.is_file(), (
        "Template bug-post-merge.yml deve existir no catálogo de pipelines."
    )

    content = template_path.read_text(encoding="utf-8")
    assert "paralax-ia" not in content, (
        "Template bug-post-merge.yml não deve referenciar paralax-ia legada."
    )
    assert "FLYWHEEL_DISPATCH_TOKEN" not in content, (
        "Template não deve depender de token estático legado."
    )
    assert "BOT_APP_ID" in content, "Template deve autenticar via BOT_APP_ID."
    assert "actions/create-github-app-token" in content
    assert "agentic-flywheel" in content

    parsed = yaml.safe_load(content)
    assert isinstance(parsed, dict)
    assert "post-merge" in parsed.get("jobs", {})


def test_installer_provisions_bug_post_merge_with_bot_app_id(
    tmp_path: Path,
) -> None:
    """Business Rule: install_module_harness deve provisionar bug-post-merge.yml com autenticação BOT_APP_ID."""

    spoke_dir = tmp_path / "mock-spoke"
    spoke_dir.mkdir()
    (spoke_dir / "pyproject.toml").write_text(
        "[project]\nname = 'mock-spoke'\n", encoding="utf-8"
    )

    result = install_module_harness(spoke_dir, force=True)
    installed_path = spoke_dir / ".github" / "workflows" / "bug-post-merge.yml"
    assert installed_path.is_file(), (
        "bug-post-merge.yml deve ser instalado em .github/workflows/"
    )
    assert ".github/workflows/bug-post-merge.yml" in result.installed_pipeline_files

    installed_content = installed_path.read_text(encoding="utf-8")
    assert "BOT_APP_ID" in installed_content
    assert "paralax-ia" not in installed_content


def test_reusable_capabilities_sync_uses_harness_state_directly_without_flywheel_src() -> (
    None
):
    """Business Rule: reusable-capabilities-sync.yml executa harness_state.capabilities sem .flywheel_src.

    O workflow reutilizável canônico de sincronização de capacidades do Spec Hub deve
    consumir `harness-state` diretamente via `uv`, auditar e sincronizar capabilities,
    restringir `add-paths` a `capabilities/` e passar no sensor de CI/CD sem violações.
    """

    repo_root = Path(__file__).resolve().parents[2]
    workflow_path = (
        repo_root / ".github" / "workflows" / "reusable-capabilities-sync.yml"
    )
    assert workflow_path.is_file()

    content = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(content)
    assert isinstance(parsed, dict)
    assert "workflow_call" in content
    assert "harness_state.capabilities audit --spec-hub-dir ." in content
    assert "harness_state.capabilities sync --spec-hub-dir ." in content
    assert "harness cap build-catalog --spec-hub-dir . --with-dashboard" in content
    assert "add-paths:" in content
    assert "capabilities/" in content
    assert "catalog.yaml" in content
    assert "Dashboard.base" in content
    assert ".flywheel_src" not in content
    assert "flywheel.capabilities" not in content
    validator = CICDValidator(repo_root)
    validator.validate_file(workflow_path)
    assert validator.violations == []


def test_reusable_spec_dispatch_and_lint_contracts() -> None:
    """Business Rule: reusable-spec-dispatch.yml e reusable-spec-lint.yml cumprem workflow_call e cicd-strictness."""

    repo_root = Path(__file__).resolve().parents[2]
    dispatch_path = repo_root / ".github" / "workflows" / "reusable-spec-dispatch.yml"
    lint_path = repo_root / ".github" / "workflows" / "reusable-spec-lint.yml"

    assert dispatch_path.is_file()
    assert lint_path.is_file()

    dispatch_content = dispatch_path.read_text(encoding="utf-8")
    assert "workflow_call" in dispatch_content
    assert "MERGED|ARCHIVED|CLOSED|COMPLETED" in dispatch_content
    assert "BOT_APP_ID" in dispatch_content
    assert "harness spec fanout" in dispatch_content
    assert '[ ! -f "$SPEC_FILE" ]' in dispatch_content
    assert 'if [ "$DRY_RUN" = "true" ]; then' in dispatch_content
    dispatch_validator = CICDValidator(repo_root)
    dispatch_validator.validate_file(dispatch_path)
    assert dispatch_validator.violations == []

    lint_content = lint_path.read_text(encoding="utf-8")
    assert "workflow_call" in lint_content
    assert "markdownlint" in lint_content
    assert "spectral" in lint_content
    assert "pip install" not in lint_content
    assert "astral-sh/setup-uv" in lint_content
    assert "find specs" in lint_content
    assert "harness_state.sensors.cicd_sensor" in lint_content
    lint_validator = CICDValidator(repo_root)
    lint_validator.validate_file(lint_path)
    assert lint_validator.violations == []


def test_reusable_test_and_release_support_flywheel_inputs() -> None:
    """Business Rule: reusable-test.yml e reusable-release.yml aceitam inputs para consumo por Flywheels."""
    repo_root = Path(__file__).resolve().parents[2]
    test_wf = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "reusable-test.yml").read_text(
            encoding="utf-8"
        )
    )
    release_wf = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "reusable-release.yml").read_text(
            encoding="utf-8"
        )
    )
    test_inputs = test_wf[True]["workflow_call"]["inputs"]
    assert "src_dir" in test_inputs
    assert "test_path" in test_inputs
    assert "run_pyright" in test_inputs

    release_inputs = release_wf[True]["workflow_call"]["inputs"]
    assert "test_path" in release_inputs
    assert "run_pyright" in release_inputs


def test_catalog_hub_and_flywheel_thin_caller_templates() -> None:
    """Business Rule: Catálogo deve fornecer thin callers válidos de Hub e Flywheel com secrets explícitos."""

    catalog_pipeline = get_catalog_root() / "pipeline"
    expected_templates = {
        ("hub", "capabilities-sync.yml"): "reusable-capabilities-sync.yml@main",
        ("hub", "hub-update.yml"): "reusable-hub-update.yml@main",
        ("hub", "spec-dispatch.yml"): "reusable-spec-dispatch.yml@main",
        ("hub", "spec-lint.yml"): "reusable-spec-lint.yml@main",
        ("flywheel", "tag-code-evaluation.yml"): "reusable-tag-evaluation.yml@main",
        ("flywheel", "unit-tests.yml"): "reusable-test.yml@main",
        ("flywheel", "release.yml"): "reusable-flywheel-release.yml@main",
        ("flywheel", "dependency-update.yml"): "reusable-dependency-update.yml@main",
        ("flywheel", "cross-repo-gate.yml"): "reusable-cross-repo-gate.yml@main",
        ("flywheel", "bug-post-merge.yml"): "reusable-bug-post-merge.yml@main",
        ("flywheel", "agentic-harness.yml"): "reusable-agentic-harness.yml@main",
        ("flywheel", "flywheel-learner.yml"): "reusable-flywheel-learner.yml@main",
        ("flywheel", "spec-ci.yml"): "reusable-spec-ci.yml@main",
    }

    for (role, filename), expected_target in expected_templates.items():
        template_path = catalog_pipeline / role / filename
        assert template_path.is_file(), f"Template ausente: {role}/{filename}"

        rendered = (
            template_path.read_text(encoding="utf-8")
            .replace("__HARNESS_REF__", "main")
            .replace("__FLYWHEEL_REPO__", "eduardosan/agentic-flywheel")
        )
        parsed = yaml.safe_load(rendered)
        assert isinstance(parsed, dict)
        assert (
            f"eduardosan/harness-state/.github/workflows/{expected_target}" in rendered
        )
        assert "paralax-ia" not in rendered
        assert "192.168." not in rendered
        assert "flywheel.capabilities" not in rendered
        assert "secrets: inherit" not in rendered
        assert "SPEC-001-crm-healthcheck.md" not in rendered
        validator = CICDValidator(catalog_pipeline)
        validator.validate_file(template_path)
        assert validator.violations == [], f"{role}/{filename}: {validator.violations}"

        if (role, filename) == ("flywheel", "tag-code-evaluation.yml"):
            assert "repository_dispatch" in rendered
            assert "BOT_APP_ID" in rendered
            assert "evaluate-tag" in parsed["jobs"]
            assert "uses" in parsed["jobs"]["evaluate-tag"]
        else:
            for job_cfg in parsed.get("jobs", {}).values():
                assert "uses" in job_cfg
                assert "steps" not in job_cfg


def test_flywheel_operational_reusable_workflows_are_12factor_and_cicd_strict() -> None:
    """Business Rule: Workflows reutilizáveis operacionais do Flywheel cumprem 12-Factor e cicd-strictness."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    operational_workflows = {
        "reusable-flywheel-release.yml": "harness_state.release",
        "reusable-dependency-update.yml": "uv lock --upgrade-package",
        "reusable-cross-repo-gate.yml": "harness_state.judge",
        "reusable-bug-post-merge.yml": "harness bug finish",
        "reusable-agentic-harness.yml": "harness_state.prepare",
        "reusable-flywheel-learner.yml": "harness learn synthesize",
        "reusable-spec-ci.yml": "eval_paths",
        "reusable-tag-evaluation.yml": "harness_state.judge",
    }

    for filename, expected_marker in operational_workflows.items():
        wf_path = workflows_dir / filename
        assert wf_path.is_file(), f"Workflow operacional ausente: {filename}"
        content = wf_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
        assert isinstance(parsed, dict)
        assert "workflow_call" in content
        assert expected_marker in content, f"{filename} deve conter {expected_marker}"
        assert "paralax-ia" not in content, f"{filename} não deve hardcodar paralax-ia"
        assert "192.168." not in content, f"{filename} não deve hardcodar IPs internos"
        assert "secrets: inherit" not in content, (
            f"{filename} não deve usar secrets: inherit"
        )
        assert "pip install" not in content, f"{filename} não deve usar pip install"
        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{filename}: {validator.violations}"


def test_spec_016_critical_and_important_workflow_safeguards() -> None:
    """Business Rule: Workflows SPEC-016 garantem --repo no pr comment, gate closure sem mascaramento, checkout do hub, ES_TOKEN e coerção de tipos."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"
    flywheel_catalog = get_catalog_root() / "pipeline" / "flywheel"

    # Crítico #3: acknowledge-review passa --repo
    rel_text = (workflows_dir / "reusable-flywheel-release.yml").read_text(
        encoding="utf-8"
    )
    assert '--repo "${GITHUB_REPOSITORY}"' in rel_text

    # Crítico #2: judge-step permite closure-step rodar na rejeição e gate não mascara falha de contrato
    gate_text = (workflows_dir / "reusable-cross-repo-gate.yml").read_text(
        encoding="utf-8"
    )
    assert "if: ${{ !cancelled() }}" in gate_text
    assert "steps.closure-step.outcome" in gate_text

    # Crítico #1: agent job faz checkout do flywheel-hub e valida flock
    agent_text = (workflows_dir / "reusable-agentic-harness.yml").read_text(
        encoding="utf-8"
    )
    assert "path: flywheel-hub" in agent_text
    assert "ES_URL:" in agent_text
    assert "flock" in agent_text.split("Validar dependências do ambiente")[1].split(
        "Baixar Artefato"
    )[0]

    # Crítico #4: bug-post-merge e flywheel-learner declaram ES_TOKEN e variáveis de config 12-Factor
    for wf_name in ("reusable-bug-post-merge.yml", "reusable-flywheel-learner.yml"):
        txt = (workflows_dir / wf_name).read_text(encoding="utf-8")
        assert "ES_TOKEN:" in txt, wf_name
        assert "ES_URL:" in txt, wf_name
        assert "LLM_INTERNAL_BASE_URL:" in txt, wf_name

    # Importante #1: agentic-harness thin caller coage números/booleanos para string
    agent_caller = (flywheel_catalog / "agentic-harness.yml").read_text(
        encoding="utf-8"
    )
    assert "format('{0}'," in agent_caller

    # Importante #3: cross-repo-gate e bug-post-merge não mascaram fallback com github.repository_owner
    for caller_name in ("cross-repo-gate.yml", "bug-post-merge.yml"):
        caller_txt = (flywheel_catalog / caller_name).read_text(encoding="utf-8")
        assert "vars.SPEC_HUB_ORG || github.repository_owner" not in caller_txt, (
            caller_name
        )

    # Importante #6: dependency-update atualiza pyproject.toml antes de uv lock --upgrade-package
    dep_text = (workflows_dir / "reusable-dependency-update.yml").read_text(
        encoding="utf-8"
    )
    assert dep_text.index("sed -i") < dep_text.index("uv lock --upgrade-package")


def test_reusable_flywheel_release_exports_tag_output() -> None:
    """Business Rule: reusable-flywheel-release exporta tag e notifica Slack Bot."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-release.yml"
    raw = wf_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    on_block = data.get("on") or data.get(True)
    wf_call = on_block["workflow_call"]
    assert wf_call["outputs"]["tag"]["value"] == (
        "${{ jobs.calculate-next-tag.outputs.tag }}"
    )
    assert "slackbot_repo" in wf_call["inputs"]
    assert "BOT_APP_ID" in wf_call["secrets"]
    assert "BOT_PRIVATE_KEY" in wf_call["secrets"]
    assert "notify-slackbot" in data["jobs"]
    assert "event_type=flywheel-released" in raw


def test_reusable_spec_dispatch_uses_github_app_for_flywheel_and_no_ephemeral_redis() -> (
    None
):
    """Business Rule: reusable-spec-dispatch usa GitHub App (sem PAT) e sem Redis efêmero."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-spec-dispatch.yml"
    raw = wf_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    on_block = data.get("on") or data.get(True)
    inputs = on_block["workflow_call"]["inputs"]
    assert "redis_host" in inputs
    assert "redis_port" in inputs
    assert "flywheel_owner" in inputs
    assert "harness_state_ref" in inputs
    assert "redis:alpine" not in raw
    assert 'uv run --no-project --with "$PKG_SPEC"' in raw
    assert "DISPATCH_TOKEN" not in raw
    assert "harness spec fanout" in raw
    assert 'cp manifest.yaml "$FANOUT_WS/manifest.yaml"' in raw
    assert '--workspace-root "$FANOUT_WS"' in raw


def test_reusable_hub_update_workflow_contract() -> None:
    """Business Rule: reusable-hub-update.yml atualiza skills/sensores do Hub via PR HITL sem secrets:inherit ou hardcoded."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-hub-update.yml"
    assert wf_path.is_file()

    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    assert "workflow_call" in raw
    assert "BOT_APP_ID" in raw
    assert "BOT_PRIVATE_KEY" in raw
    assert "secrets: inherit" not in raw
    assert "pip install" not in raw
    assert "paralax-ia" not in raw
    assert "192.168." not in raw
    assert "harness hub update" in raw
    assert "peter-evans/create-pull-request@v" in raw
    assert "chore/automated-hub-skills-sync" in raw
    assert "harness-update, automated-pr" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == []


def test_release_workflow_dispatches_core_released_to_configured_spec_hubs() -> None:
    """Business Rule: release.yml despacha core-released para Spec Hubs via vars.SPEC_HUB_REPOS e matriz por owner."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "release.yml"
    assert wf_path.is_file()

    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    jobs = parsed.get("jobs", {})
    assert "resolve-spec-hubs" in jobs
    assert "notify-spec-hubs" in jobs
    assert "SPEC_HUB_REPOS" in raw
    assert "event_type=core-released" in raw
    assert "actions/create-github-app-token@v" in raw
    assert "matrix.owner" in raw
    assert "paralax-ia" not in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == []


@pytest.mark.spec("REQ-LC-02")
def test_reusable_spec_dispatch_supports_change_proposals_and_spec_lockfile() -> None:
    """Business Rule: dispatch deve observar changes/active/** e emitir .harness/spec-lock.json com SHA do Spec Hub."""

    repo_root = Path(__file__).resolve().parents[2]
    dispatch_path = repo_root / ".github" / "workflows" / "reusable-spec-dispatch.yml"
    caller_path = get_catalog_root() / "pipeline" / "hub" / "spec-dispatch.yml"

    dispatch_raw = dispatch_path.read_text(encoding="utf-8")
    caller_raw = caller_path.read_text(encoding="utf-8")

    assert "changes/active/**" in caller_raw
    assert "changes/active/" in dispatch_raw
    assert "generate_spec_lockfile" in dispatch_raw
    assert "write_spec_lockfile" in dispatch_raw
    assert ".harness/spec-lock.json" in dispatch_raw
    assert "SPEC_HUB_SHA" in dispatch_raw

    validator = CICDValidator(repo_root)
    validator.validate_file(dispatch_path)
    assert validator.violations == []


@pytest.mark.spec("REQ-QG-01")
def test_reusable_cross_repo_gate_runs_deterministic_quality_gates_before_judge() -> None:
    """Business Rule: reusable-cross-repo-gate.yml deve rodar traceability, AST contracts e drift antes do LLM Judge."""

    repo_root = Path(__file__).resolve().parents[2]
    gate_path = repo_root / ".github" / "workflows" / "reusable-cross-repo-gate.yml"
    raw = gate_path.read_text(encoding="utf-8")

    idx_trace = raw.index("check-traceability")
    idx_contracts = raw.index("verify-contracts")
    idx_drift = raw.index("check-drift")
    idx_judge = raw.index("harness_state.judge")
    assert idx_trace < idx_judge
    assert idx_contracts < idx_judge
    assert idx_drift < idx_judge

    validator = CICDValidator(repo_root)
    validator.validate_file(gate_path)
    assert validator.violations == []


@pytest.mark.spec("REQ-QG-02")
def test_reusable_capabilities_sync_builds_catalog_and_obsidian_base() -> None:
    """Business Rule: reusable-capabilities-sync.yml deve gerar catalog.yaml e Dashboard.base e incluí-los no PR automático."""

    repo_root = Path(__file__).resolve().parents[2]
    sync_path = repo_root / ".github" / "workflows" / "reusable-capabilities-sync.yml"
    raw = sync_path.read_text(encoding="utf-8")

    assert "harness cap build-catalog --spec-hub-dir . --with-dashboard" in raw
    assert "catalog.yaml" in raw
    assert "Dashboard.base" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(sync_path)
    assert validator.violations == []


@pytest.mark.spec("REQ-BL-02")
def test_reusable_flywheel_learner_invokes_harness_learn_synthesize() -> None:
    """Business Rule: reusable-flywheel-learner.yml deve acionar `harness learn synthesize --write-learnings` sem mascaramento ou rotas legadas."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-learner.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert "harness learn synthesize" in raw
    assert "--write-learnings" in raw
    assert "BOT_APP_ID" in raw
    assert "LEARNER_EPOCH" in raw
    assert "OPENCODE_API_KEY" in raw
    assert "OPENROUTER_API_KEY" in raw
    assert "OLLAMA_API_KEY" in raw
    assert "chore/learnings-" in raw
    assert "learning" in raw
    assert "git add learnings/" in raw
    assert "learned_reports" not in raw
    assert "peter-evans/create-pull-request" not in raw
    assert "continue-on-error" not in raw

    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    on_block = parsed.get("on") or parsed.get(True)
    assert isinstance(on_block, dict)
    wf_call = on_block["workflow_call"]

    inputs = wf_call["inputs"]
    for deprecated_input in ("target_guide", "route_external_prs"):
        assert deprecated_input in inputs
        assert inputs[deprecated_input].get("required") is False
        assert "DEPRECATED" in str(inputs[deprecated_input].get("description", ""))

    secrets = wf_call["secrets"]
    assert secrets["BOT_APP_ID"].get("required") is False
    assert secrets["BOT_PRIVATE_KEY"].get("required") is False

    assert inputs["spec_hub_repo"]["required"] is True
    assert "default" not in inputs["spec_hub_repo"]

    assert 'if [ ! -d "spec-hub" ]' in raw
    assert "exit 1" in raw
    assert '{"new": [], "reinforced": [], "tier": ""}' not in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == []


@pytest.mark.spec("REQ-AR-02")
def test_reusable_agentic_harness_consumes_spec_lockfile() -> None:
    """Business Rule: reusable-agentic-harness.yml deve ler `.harness/spec-lock.json` e cumprir CICDValidator."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-agentic-harness.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert ".harness/spec-lock.json" in raw
    assert "LOCKED_REQ_ARGS" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == []


def test_create_pull_request_workflows_avoid_duplicate_auth_header() -> None:
    """Business Rule: Workflows com create-pull-request usam @v8 e persist-credentials: false no checkout@v7."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"
    expected_workflows = {
        "reusable-dependency-update.yml",
        "reusable-hub-update.yml",
        "reusable-capabilities-sync.yml",
    }

    found_workflows: set[str] = set()
    for wf_path in sorted(workflows_dir.glob("reusable-*.yml")):
        raw = wf_path.read_text(encoding="utf-8")
        if "peter-evans/create-pull-request" not in raw:
            continue
        found_workflows.add(wf_path.name)
        assert "peter-evans/create-pull-request@v8" in raw, wf_path.name
        assert "peter-evans/create-pull-request@v6" not in raw, wf_path.name

        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict), wf_path.name
        for job_cfg in parsed.get("jobs", {}).values():
            steps = job_cfg.get("steps", [])
            uses_cpr = any(
                str(step.get("uses", "")).startswith("peter-evans/create-pull-request@")
                for step in steps
            )
            if not uses_cpr:
                continue
            checkout_steps = [
                step
                for step in steps
                if str(step.get("uses", "")).startswith("actions/checkout@")
            ]
            assert checkout_steps, f"{wf_path.name} deve fazer checkout"
            for step in checkout_steps:
                with_cfg = step.get("with") or {}
                assert with_cfg.get("persist-credentials") is False, (
                    f"{wf_path.name}: actions/checkout deve definir persist-credentials: false"
                )

        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{wf_path.name}: {validator.violations}"

    assert expected_workflows.issubset(found_workflows)


def test_release_workflows_support_auditable_hitl_judge_override_on_dispatch_only() -> (
    None
):
    """Business Rule: Override HITL do LLM Judge existe apenas via workflow_dispatch e preserva tests/pyright."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    release_path = workflows_dir / "release.yml"
    reusable_path = workflows_dir / "reusable-release.yml"
    release_raw = release_path.read_text(encoding="utf-8")
    reusable_raw = reusable_path.read_text(encoding="utf-8")

    release_data = yaml.safe_load(release_raw)
    reusable_data = yaml.safe_load(reusable_raw)
    release_on = release_data.get("on") or release_data.get(True)
    reusable_on = reusable_data.get("on") or reusable_data.get(True)

    assert "judge_override_reason" in release_on["workflow_dispatch"]["inputs"]
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.judge_override_reason || ''"
        in release_raw
    )
    assert "judge_override_reason" in reusable_on["workflow_call"]["inputs"]
    assert "judge_override_reason" in reusable_on["workflow_dispatch"]["inputs"]

    jobs = reusable_data["jobs"]
    assert "if" not in jobs["tests"]
    assert "inputs.judge_override_reason == ''" in str(jobs["pre-release-eval"]["if"])
    tag_if = str(jobs["tag-and-release"]["if"])
    assert "needs.release-candidate.result == 'success'" in tag_if
    assert "inputs.judge_override_reason != ''" in tag_if
    assert "Override HITL do LLM Judge aprovado por @${ACTOR}" in reusable_raw

    for wf_path in (release_path, reusable_path):
        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{wf_path.name}: {validator.violations}"


def test_reusable_flywheel_release_supports_auditable_judge_override() -> None:
    """Business Rule: flywheel release suporta override HITL auditável e tag eval sem DeepEval."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    flywheel_path = workflows_dir / "reusable-flywheel-release.yml"
    tag_eval_path = workflows_dir / "reusable-tag-evaluation.yml"
    flywheel_raw = flywheel_path.read_text(encoding="utf-8")
    tag_eval_raw = tag_eval_path.read_text(encoding="utf-8")

    flywheel_data = yaml.safe_load(flywheel_raw)
    flywheel_on = flywheel_data.get("on") or flywheel_data.get(True)
    assert "judge_override_reason" in flywheel_on["workflow_call"]["inputs"]

    jobs = flywheel_data["jobs"]
    assert "inputs.judge_override_reason == ''" in str(jobs["tag-gate"]["if"])
    build_if = str(jobs["build-and-release"]["if"])
    assert "needs.calculate-next-tag.result == 'success'" in build_if
    assert "inputs.judge_override_reason != ''" in build_if
    assert "Override HITL do LLM Judge aprovado por @${ACTOR}" in flywheel_raw

    assert "DEEPEVAL_TELEMETRY_OPT_OUT" not in tag_eval_raw
    assert "(DeepEval)" not in tag_eval_raw

    for wf_path in (flywheel_path, tag_eval_path):
        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{wf_path.name}: {validator.violations}"


@pytest.mark.spec("REQ-AR-04")
def test_reusable_agentic_harness_provisions_mcp_and_enforces_locked_reqs() -> None:
    """Business Rule: reusable-agentic-harness provisiona MCP e aplica LOCKED_REQ_ARGS."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-agentic-harness.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert "repository: ${{ inputs.spec_hub_repo }}" in raw
    assert "path: spec-hub" in raw
    assert "harness mcp config" in raw
    assert "PydanticCoderRunner" in raw
    assert "attach_mcp_server" in raw
    assert "check-traceability $LOCKED_REQ_ARGS" in raw
    assert "verify-contracts --repo-dir . --spec-hub-dir ../spec-hub" in raw
    assert "check-drift --repo-dir . --spec-hub-dir ../spec-hub" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], validator.violations


@pytest.mark.spec("REQ-QG-04")
def test_reusable_operational_workflows_are_multi_flywheel_and_deepeval_free() -> None:
    """Business Rule: Workflows reutilizáveis são agnósticos de flywheel e sem DeepEval."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    learner_raw = (workflows_dir / "reusable-flywheel-learner.yml").read_text(
        encoding="utf-8"
    )
    assert "python -m flywheel.learner" not in learner_raw
    assert "harness learn synthesize" in learner_raw
    assert "repository: ${{ inputs.spec_hub_repo }}" in learner_raw

    gate_raw = (workflows_dir / "reusable-cross-repo-gate.yml").read_text(
        encoding="utf-8"
    )
    assert "repository: ${{ inputs.spec_repo }}" in gate_raw
    assert "--spec-hub-dir spec-hub" in gate_raw

    bug_raw = (workflows_dir / "reusable-bug-post-merge.yml").read_text(
        encoding="utf-8"
    )
    assert "record_wave_completion" in bug_raw
    assert "bug_change_path" in bug_raw

    dispatch_raw = (workflows_dir / "reusable-spec-dispatch.yml").read_text(
        encoding="utf-8"
    )
    assert 'default: "eduardosan/agentic-flywheel"' not in dispatch_raw
    assert "FLYWHEEL_CLONE_TOKEN" not in dispatch_raw

    for wf_path in sorted(workflows_dir.glob("*.yml")):
        text = wf_path.read_text(encoding="utf-8")
        assert "DEEPEVAL_TELEMETRY_OPT_OUT" not in text, wf_path.name
        assert "(DeepEval" not in text, wf_path.name

    checked_reusables = (
        "reusable-agentic-harness.yml",
        "reusable-cross-repo-gate.yml",
        "reusable-flywheel-learner.yml",
        "reusable-bug-post-merge.yml",
        "reusable-spec-dispatch.yml",
        "reusable-spec-ci.yml",
        "reusable-release.yml",
        "reusable-flywheel-release.yml",
        "reusable-tag-evaluation.yml",
    )
    for wf_name in checked_reusables:
        wf_path = workflows_dir / wf_name
        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{wf_name}: {validator.violations}"


@pytest.mark.spec("REQ-QG-04")
def test_catalog_flywheel_and_common_templates_are_12factor_and_in_sync() -> None:
    """Business Rule: Templates do catálogo são 12-Factor e release inclui override."""

    repo_root = Path(__file__).resolve().parents[2]
    rendered = render_flywheel_workflows("main")
    release_tpl = rendered["release.yml"]
    assert "judge_override_reason" in release_tpl
    assert "vars.SLACKBOT_REPO" in release_tpl
    assert "BOT_APP_ID" in release_tpl
    assert "BOT_PRIVATE_KEY" in release_tpl

    common_tag_gate = (
        get_catalog_root() / "pipeline" / "common" / "tag-gate.yml"
    ).read_text(encoding="utf-8")
    assert "secrets: inherit" not in common_tag_gate
    assert "OLLAMA_API_KEY" in common_tag_gate
    assert "OPENAI_API_KEY" in common_tag_gate

    checked_templates = [
        *sorted((get_catalog_root() / "pipeline" / "flywheel").glob("*.yml")),
        *sorted((get_catalog_root() / "pipeline" / "hub").glob("*.yml")),
        get_catalog_root() / "pipeline" / "common" / "tag-gate.yml",
    ]
    for tpl_path in checked_templates:
        validator = CICDValidator(repo_root)
        validator.validate_file(tpl_path)
        assert validator.violations == [], f"{tpl_path}: {validator.violations}"


@pytest.mark.spec("REQ-QG-04")
def test_workflow_cleanup_zero_legacy_files_and_clean_catalog() -> None:
    """Business Rule: Zero workflows mortos, catálogo sem colisões e 100% CICDValidator verde."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"
    catalog_root = get_catalog_root()

    for removed in ("release-cut.yml", "tag-code-evaluation.yml", "spec-ci.yml"):
        assert not (workflows_dir / removed).exists(), f"Workflow legado ainda existe: {removed}"

    agentic_raw = (workflows_dir / "reusable-agentic-harness.yml").read_text(
        encoding="utf-8"
    )
    assert "release-gate-result" not in agentic_raw

    assert "harness-complete.yml" in LEGACY_FLYWHEEL_WORKFLOW_NAMES

    test_wf_raw = (workflows_dir / "test.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/reusable-test.yml" in test_wf_raw

    spec_lint_raw = (workflows_dir / "reusable-spec-lint.yml").read_text(
        encoding="utf-8"
    )
    assert "capabilities" in spec_lint_raw
    assert "changes" in spec_lint_raw

    caps_sync_raw = (workflows_dir / "reusable-capabilities-sync.yml").read_text(
        encoding="utf-8"
    )
    assert "capabilities/*/capability.yaml" not in caps_sync_raw
    assert "Dashboard.base" in caps_sync_raw

    tag_eval_tpl = (
        catalog_root / "pipeline" / "flywheel" / "tag-code-evaluation.yml"
    ).read_text(encoding="utf-8")
    assert "push:" not in tag_eval_tpl
    assert "cross-repo-gate" not in tag_eval_tpl

    spec_ci_tpl = (catalog_root / "pipeline" / "flywheel" / "spec-ci.yml").read_text(
        encoding="utf-8"
    )
    assert "deepeval" not in spec_ci_tpl.lower()
    assert "Pydantic AI" in spec_ci_tpl

    bug_tpl = (
        catalog_root / "pipeline" / "flywheel" / "bug-post-merge.yml"
    ).read_text(encoding="utf-8")
    assert "bug_change_path" in bug_tpl
    assert "wave_number" in bug_tpl

    all_yaml_paths = [
        *sorted(workflows_dir.glob("*.yml")),
        *sorted((catalog_root / "pipeline" / "flywheel").glob("*.yml")),
        *sorted((catalog_root / "pipeline" / "hub").glob("*.yml")),
        *sorted((catalog_root / "pipeline" / "common").glob("*.yml")),
    ]
    for yaml_path in all_yaml_paths:
        text = yaml_path.read_text(encoding="utf-8")
        assert "create-github-app-token@v1" not in text, yaml_path.name
        assert "deepeval" not in text.lower(), yaml_path.name
        validator = CICDValidator(repo_root)
        validator.validate_file(yaml_path)
        assert validator.violations == [], f"{yaml_path}: {validator.violations}"


@pytest.mark.spec("REQ-QG-04")
@pytest.mark.spec("REQ-BL-02")
def test_reusable_workflows_chg_006_multi_repo_routing_and_fail_first() -> None:
    """Business Rule: Workflows reutilizáveis expõem enrich lockfile, hotspots/PRs externos, drift cross-repo e fail-first."""

    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    dispatch_raw = (workflows_dir / "reusable-spec-dispatch.yml").read_text(
        encoding="utf-8"
    )
    assert "enrich_spec_lockfile" in dispatch_raw
    assert "gh issue create" in dispatch_raw
    assert "save_change" in dispatch_raw

    learner_raw = (workflows_dir / "reusable-flywheel-learner.yml").read_text(
        encoding="utf-8"
    )
    assert "apply_hotspots" in learner_raw
    assert "chore/learnings-" in learner_raw
    assert "learnings/" in learner_raw

    sync_raw = (workflows_dir / "reusable-capabilities-sync.yml").read_text(
        encoding="utf-8"
    )
    assert "check_spokes_drift" in sync_raw
    assert "harness cap verify-contracts" in sync_raw
    assert "harness cap check-drift" in sync_raw

    agentic_raw = (workflows_dir / "reusable-agentic-harness.yml").read_text(
        encoding="utf-8"
    )
    assert "enforce_fail_first" in agentic_raw

    for wf_name in (
        "reusable-spec-dispatch.yml",
        "reusable-flywheel-learner.yml",
        "reusable-capabilities-sync.yml",
        "reusable-agentic-harness.yml",
    ):
        validator = CICDValidator(repo_root)
        validator.validate_file(workflows_dir / wf_name)
        assert validator.violations == [], f"{wf_name}: {validator.violations}"


@pytest.mark.spec("REQ-QG-04")
def test_reusable_capabilities_sync_fails_on_spokes_drift_by_default() -> None:
    """Business Rule: reusable-capabilities-sync.yml deve falhar em drift cross-repo por padrão em vez de silenciar com continue-on-error."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-capabilities-sync.yml"
    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)

    inputs = parsed[True]["workflow_call"]["inputs"]
    assert "fail_on_spokes_drift" in inputs
    assert inputs["fail_on_spokes_drift"]["default"] is True

    steps = parsed["jobs"]["sync"]["steps"]
    drift_step = next(
        step
        for step in steps
        if "Verificar Contratos e Drift Cross-Repo nos Spokes" in step.get("name", "")
    )
    assert drift_step.get("continue-on-error") is not True
    assert "exit 1" in drift_step["run"]

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], validator.violations



@pytest.mark.spec("REQ-QG-04")
def test_reusable_flywheel_release_supports_non_packaged_execution_only_flywheel() -> (
    None
):
    """Business Rule: reusable-flywheel-release suporta flywheel sem [build-system]/dist."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-release.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert r"grep -q '^\[build-system\]' pyproject.toml" in raw
    assert "shopt -s nullglob" in raw
    assert "DIST_FILES=(dist/*)" in raw
    assert '"${DIST_FILES[@]}"' in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], f"reusable-flywheel-release.yml: {validator.violations}"


def check_app_token_step(file_name: str, job_name: str, step: object) -> list[str]:
    """Valida se um step create-github-app-token usa client-id sem app-id.

    Args:
        file_name: Nome do arquivo YAML.
        job_name: Nome do job que contém o step.
        step: Estrutura desserializada do step.

    Returns:
        Lista de violações encontradas neste step.
    """
    if not isinstance(step, dict):
        return []
    uses = str(step.get("uses", ""))
    if not uses.startswith("actions/create-github-app-token@"):
        return []
    inputs = step.get("with", {})
    if not isinstance(inputs, dict):
        inputs = {}
    step_label = step.get("name") or uses
    violations: list[str] = []
    if "app-id" in inputs:
        violations.append(
            f"{file_name} ({job_name} / {step_label}): usa input depreciado 'app-id'."
        )
    if "client-id" not in inputs:
        violations.append(
            f"{file_name} ({job_name} / {step_label}): ausente input obrigatório 'client-id'."
        )
    return violations


def collect_app_token_input_violations(yaml_path: Path) -> list[str]:
    """Coleta violações de input depreciado em steps create-github-app-token.

    Args:
        yaml_path: Caminho do arquivo de workflow YAML a inspecionar.

    Returns:
        Lista de mensagens de violação encontradas no arquivo.
    """
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []

    jobs = data.get("jobs", {})
    if not isinstance(jobs, dict):
        return []

    violations: list[str] = []
    for job_name, job_cfg in jobs.items():
        steps = job_cfg.get("steps", []) if isinstance(job_cfg, dict) else []
        if not isinstance(steps, list):
            continue
        for step in steps:
            violations.extend(check_app_token_step(yaml_path.name, str(job_name), step))
    return violations


@pytest.mark.spec("REQ-QG-04")
def test_create_github_app_token_uses_client_id_not_deprecated_app_id() -> None:
    """Business Rule: Todos os steps create-github-app-token devem usar client-id em vez do input depreciado app-id."""
    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"
    catalog_root = repo_root / "src" / "harness_state" / "catalog" / "pipeline"

    all_yaml_paths = [
        *sorted(workflows_dir.glob("*.yml")),
        *sorted((catalog_root / "flywheel").glob("*.yml")),
        *sorted((catalog_root / "hub").glob("*.yml")),
        *sorted((catalog_root / "common").glob("*.yml")),
    ]
    violations: list[str] = []
    for yaml_path in all_yaml_paths:
        violations.extend(collect_app_token_input_violations(yaml_path))

    assert violations == [], "\n".join(violations)


@pytest.mark.spec("REQ-QG-04")
def test_reusable_spec_ci_skips_when_tests_evals_directory_absent() -> None:
    """Business Rule: reusable-spec-ci dispensa evals locais e cache quando tests/evals está ausente."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-spec-ci.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert 'if [ -d "tests/evals" ]; then' in raw
    assert "has_evals=true" in raw
    assert "has_evals=false" in raw

    parsed = yaml.safe_load(raw)
    steps = parsed["jobs"]["guidelines-eval"]["steps"]
    steps_by_name = {step.get("name"): step for step in steps if isinstance(step, dict)}

    for step_name in (
        "Sincronizar Dependências com uv",
        "Cache de Resultados dos Evals",
        "Executar Avaliação de Diretrizes (Pydantic AI)",
        "Confirmar Evals (Cache Hit)",
    ):
        condition = str(steps_by_name[step_name].get("if", ""))
        assert "steps.guideline-hash.outputs.has_evals == 'true'" in condition, (
            f"Step '{step_name}' deve ser condicionado a has_evals == 'true'."
        )

    assert "Confirmar Ausência de Suíte Local de Evals" in steps_by_name

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], f"reusable-spec-ci.yml: {validator.violations}"


@pytest.mark.spec("REQ-QG-04")
def test_reusable_dependency_update_auto_releases_on_green_and_opens_pr_on_failure() -> (
    None
):
    """Business Rule: reusable-dependency-update publica na main com testes verdes e abre PR HITL se falhar."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-dependency-update.yml"
    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    on_block = parsed.get("on") or parsed.get(True)
    assert isinstance(on_block, dict)
    inputs = on_block["workflow_call"]["inputs"]
    assert inputs["auto_release"]["default"] is True
    assert inputs["sync_harness_assets"]["default"] is True
    assert "src_dir" in inputs
    assert "test_path" in inputs
    assert "run_pyright" in inputs
    assert inputs["target_branch"]["default"] == "main"

    assert "install_claude_agents" in raw
    assert "copy_skill_group" in raw
    assert "install_agent_guidelines" in raw

    assert "harness_state.sensors.ast_sensor" in raw
    assert "uv run pytest" in raw
    assert "uv run ruff check" in raw
    assert "uv run isort --check-only" in raw

    assert 'push origin "HEAD:${TARGET_BRANCH}"' in raw
    assert "chore/bump-${PACKAGE_NAME}" in raw
    assert "peter-evans/create-pull-request@v8" in raw
    assert "autorização manual" in raw.lower()
    assert "exit 1" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], f"reusable-dependency-update.yml: {validator.violations}"


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_reusable_bug_post_merge_records_learning_via_pr() -> None:
    """Business Rule: reusable-bug-post-merge.yml deve chamar `harness learn record`, passar chaves LLM e abrir PR chore/learnings- sem push direto."""

    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-bug-post-merge.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert "harness learn record" in raw
    assert "OPENCODE_API_KEY" in raw
    assert "OPENROUTER_API_KEY" in raw
    assert "OLLAMA_API_KEY" in raw
    assert "chore/learnings-" in raw
    assert "learning" in raw
    assert "gh pr create" in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], f"reusable-bug-post-merge.yml: {validator.violations}"


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_catalog_flywheel_learner_thin_caller_passes_llm_and_epoch() -> None:
    """Business Rule: Thin caller flywheel-learner.yml deve repassar segredos/modelos LLM e LEARNER_EPOCH."""

    catalog_root = get_catalog_root()
    caller_path = catalog_root / "pipeline" / "flywheel" / "flywheel-learner.yml"
    raw = caller_path.read_text(encoding="utf-8")

    assert "OPENCODE_API_KEY" in raw
    assert "OPENROUTER_API_KEY" in raw
    assert "OLLAMA_API_KEY" in raw
    assert "OPENROUTER_MODEL" in raw
    assert "LLM_JUDGE_FALLBACK_MODEL" in raw
    assert "LEARNER_EPOCH" in raw

    validator = CICDValidator(catalog_root)
    validator.validate_file(caller_path)
    assert validator.violations == [], f"flywheel-learner.yml: {validator.violations}"


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_reusable_bug_post_merge_permissions_match_caller_and_skip_double_record() -> (
    None
):
    """Business Rule: reusable-bug-post-merge.yml não deve exceder permissões do caller (contents: read) e deve passar --skip-learn-record ao bug finish."""
    repo_root = Path(__file__).resolve().parents[2]
    reusable_path = repo_root / ".github" / "workflows" / "reusable-bug-post-merge.yml"
    caller_path = (
        get_catalog_root() / "pipeline" / "flywheel" / "bug-post-merge.yml"
    )
    reusable_raw = reusable_path.read_text(encoding="utf-8")
    reusable_data = yaml.safe_load(reusable_raw)
    caller_data = yaml.safe_load(caller_path.read_text(encoding="utf-8"))

    reusable_perms = reusable_data.get("permissions", {})
    caller_perms = caller_data.get("permissions", {})
    assert reusable_perms == caller_perms == {"contents": "read"}
    assert "--skip-learn-record" in reusable_raw


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_reusable_flywheel_learner_stages_only_existing_paths() -> None:
    """Business Rule: reusable-flywheel-learner.yml deve verificar existência antes de executar git add para evitar falha quando paths opcionais não existem."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-learner.yml"
    raw = wf_path.read_text(encoding="utf-8")

    assert "git add learnings/ capabilities/ catalog.yaml Dashboard.base" not in raw
    assert "git add learnings/" in raw
    assert "[ -e " in raw or "[ -d " in raw


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_reusable_learning_workflows_capture_ls_remote_exit_code_without_negation() -> (
    None
):
    """Business Rule: Workflows de aprendizado devem capturar o código de saída de `git ls-remote --exit-code` sem negação `if ! git` para preservar exit code 2 vs erros de rede/auth."""
    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / ".github" / "workflows"

    for wf_name in ("reusable-flywheel-learner.yml", "reusable-bug-post-merge.yml"):
        wf_path = workflows_dir / wf_name
        raw = wf_path.read_text(encoding="utf-8")

        ls_remote_lines = [
            line
            for line in raw.splitlines()
            if "ls-remote --exit-code" in line and not line.lstrip().startswith("#")
        ]
        assert ls_remote_lines, f"{wf_name}: deve consultar branch via ls-remote"
        for line in ls_remote_lines:
            assert "if ! git " not in line, (
                f"{wf_name}: não usar 'if ! git' com ls-remote --exit-code"
            )
            assert "|| LS_RC=$?" in line, (
                f"{wf_name}: deve capturar LS_RC via '|| LS_RC=$?'"
            )

        validator = CICDValidator(repo_root)
        validator.validate_file(wf_path)
        assert validator.violations == [], f"{wf_name}: {validator.violations}"


@pytest.mark.spec("REQ-BL-02")
@pytest.mark.spec("REQ-QG-04")
def test_reusable_flywheel_learner_supports_standalone_spec_hub_caller() -> None:
    """Business Rule: reusable-flywheel-learner.yml deve executar standalone em Spec Hubs sem pyproject.toml em ubuntu-latest via uv run --no-project."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-learner.yml"
    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    on_block = parsed.get("on") or parsed.get(True)
    assert isinstance(on_block, dict)
    inputs = on_block["workflow_call"]["inputs"]
    assert "harness_state_ref" in inputs
    assert inputs["harness_state_ref"].get("required") is False
    assert inputs["harness_state_ref"].get("default") == "main"

    steps = parsed["jobs"]["synthesize-rules"]["steps"]
    setup_uv_steps = [
        step
        for step in steps
        if isinstance(step, dict)
        and str(step.get("uses", "")).startswith("astral-sh/setup-uv@v7")
    ]
    assert len(setup_uv_steps) == 1
    assert "inputs.runs_on != 'self-hosted'" in str(setup_uv_steps[0].get("if", ""))

    assert (
        'if [ -f pyproject.toml ]' in raw or 'if [ -f "pyproject.toml" ]' in raw
    )
    assert (
        'uv run --no-project --with '
        '"harness-state @ git+https://github.com/eduardosan/harness-state.git'
        '@${HARNESS_STATE_REF}"'
    ) in raw

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == [], f"reusable-flywheel-learner.yml: {validator.violations}"



