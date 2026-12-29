"""Testes TDD Fail-First para imagem Judge agnóstica de cloud e tag gate poliglota (REQ-QG-05)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from harness_state.flywheel import render_flywheel_workflows
from harness_state.judge import evaluate_language_diff
from harness_state.sensors.cicd_sensor import CICDValidator


@pytest.mark.spec("REQ-QG-05")
def test_judge_dockerfile_exists_and_is_cloud_agnostic() -> None:
    """Business Rule: docker/judge.Dockerfile deve existir, empacotar harness_state.judge e ser agnóstico de tenant."""
    repo_root = Path(__file__).resolve().parents[2]
    dockerfile_path = repo_root / "docker" / "judge.Dockerfile"

    assert dockerfile_path.is_file(), f"Dockerfile ausente: {dockerfile_path}"
    content = dockerfile_path.read_text(encoding="utf-8")
    assert "python:3.13-slim" in content
    assert "ARG HARNESS_STATE_SPEC" in content
    assert 'ENTRYPOINT ["python", "-m", "harness_state.judge"]' in content

    lowered = content.lower()
    assert "pkg.dev" not in lowered
    assert "ollama." not in lowered
    assert "tenant" not in lowered


@pytest.mark.spec("REQ-QG-05")
def test_reusable_flywheel_release_supports_optional_gcp_wif_publish() -> None:
    """Business Rule: reusable-flywheel-release.yml deve suportar publish opcional via GCP WIF mantendo OIDC e fail-fast."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github" / "workflows" / "reusable-flywheel-release.yml"
    assert wf_path.is_file()

    raw = wf_path.read_text(encoding="utf-8")
    assert "secrets: inherit" not in raw

    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    validator = CICDValidator(repo_root)
    validator.validate_file(wf_path)
    assert validator.violations == []

    permissions = parsed.get("permissions", {})
    assert isinstance(permissions, dict)
    assert permissions.get("id-token") == "write"

    on_block = parsed.get("on") if "on" in parsed else parsed.get(True, {})
    assert isinstance(on_block, dict)
    wf_inputs = on_block["workflow_call"]["inputs"]
    assert wf_inputs["gcp_artifact_registry"]["default"] == ""
    assert wf_inputs["gcp_wif_provider"]["default"] == ""
    assert wf_inputs["gcp_wif_sa_email"]["default"] == ""
    assert wf_inputs["gcp_judge_image_name"]["default"] == "harness-judge"

    jobs = parsed["jobs"]
    assert "publish-judge-image" in jobs
    publish_job = jobs["publish-judge-image"]
    assert "inputs.gcp_artifact_registry != ''" in str(publish_job.get("if", ""))

    publish_serialized = yaml.safe_dump(publish_job)
    assert "google-github-actions/auth@v2" in publish_serialized
    assert "docker build" in publish_serialized
    assert "docker/judge.Dockerfile" in publish_serialized
    assert "docker push" in publish_serialized


@pytest.mark.spec("REQ-QG-05")
def test_render_flywheel_workflows_release_passes_optional_gcp_vars_without_secrets_inherit() -> None:
    """Business Rule: release.yml renderizado deve repassar vars.GCP_* opcionais e manter secrets explícitos."""
    rendered = render_flywheel_workflows(harness_ref="v1.2.62")
    raw = rendered["release.yml"]
    assert "secrets: inherit" not in raw

    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    permissions = parsed.get("permissions", {})
    assert isinstance(permissions, dict)
    assert permissions.get("id-token") == "write"

    release_job = parsed["jobs"]["release"]
    with_block = release_job["with"]
    for key in (
        "gcp_artifact_registry",
        "gcp_wif_provider",
        "gcp_wif_sa_email",
        "gcp_judge_image_name",
    ):
        assert key in with_block, f"Input {key} ausente em jobs.release.with"
        assert "vars.GCP_" in str(with_block[key])

    secrets_block = release_job.get("secrets")
    assert isinstance(secrets_block, dict)
    assert len(secrets_block) > 0


@pytest.mark.spec("REQ-QG-05")
@pytest.mark.parametrize(
    ("language", "file_path", "added_line"),
    [
        ("go", "cmd/main.go", "+func main() {}"),
        ("ruby", "app/service.rb", "+class Service; end"),
        ("typescript", "src/App.tsx", "+export const App = () => null;"),
        ("yaml", ".github/workflows/ci.yml", "+name: CI"),
    ],
)
@patch("harness_state.judge.build_judge_evaluation_stages")
@patch("harness_state.judge.evaluate_fluent_python_stage")
def test_evaluate_language_diff_supports_non_python_languages(
    mock_evaluate_stage: MagicMock,
    mock_build_stages: MagicMock,
    tmp_path: Path,
    language: str,
    file_path: str,
    added_line: str,
) -> None:
    """Business Rule: evaluate_language_diff deve avaliar diffs Go, Ruby, TypeScript e YAML sem ValueError."""
    diff_file = tmp_path / f"{language}.patch"
    diff_file.write_text(
        f"diff --git a/{file_path} b/{file_path}\n"
        f"--- a/{file_path}\n"
        f"+++ b/{file_path}\n"
        "@@ -1,1 +1,2 @@\n"
        f"{added_line}\n",
        encoding="utf-8",
    )

    mock_build_stages.return_value = [("opencode-test", MagicMock(), False)]
    mock_evaluate_stage.return_value = (96, True, "Conformidade aprovada")

    approved_eval = evaluate_language_diff(diffs_path=diff_file, language=language)
    assert approved_eval.status == "APPROVED"
    assert approved_eval.compliance_score == 96

    unrelated_diff = tmp_path / f"{language}_unrelated.patch"
    unrelated_diff.write_text(
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1,1 +1,2 @@\n"
        "+Documentação atualizada\n",
        encoding="utf-8",
    )
    skipped_eval = evaluate_language_diff(diffs_path=unrelated_diff, language=language)
    assert skipped_eval.status == "APPROVED"
    assert skipped_eval.compliance_score == 100

    mock_evaluate_stage.return_value = (40, False, "Falha encontrada")
    rejected_eval = evaluate_language_diff(diffs_path=diff_file, language=language)
    assert rejected_eval.status == "REJECTED"
    assert rejected_eval.compliance_score == 40


@pytest.mark.spec("REQ-QG-05")
@patch("harness_state.judge.build_judge_evaluation_stages")
@patch("harness_state.judge.evaluate_fluent_python_stage")
def test_evaluate_language_diff_non_python_uses_three_tier_failover_and_ollama_only_budget(
    mock_evaluate_stage: MagicMock,
    mock_build_stages: MagicMock,
    tmp_path: Path,
) -> None:
    """Business Rule: Avaliação de linguagem não-Python aplica failover de 3 tiers e budget apenas no fallback Ollama."""
    diff_file = tmp_path / "go_failover.patch"
    diff_file.write_text(
        "diff --git a/internal/handler.go b/internal/handler.go\n"
        "--- a/internal/handler.go\n"
        "+++ b/internal/handler.go\n"
        "@@ -1,1 +1,2 @@\n"
        "+func Handle() {}\n",
        encoding="utf-8",
    )

    mock_build_stages.return_value = [
        ("opencode", MagicMock(name="opencode"), False),
        ("openrouter", MagicMock(name="openrouter"), False),
        ("ollama", MagicMock(name="ollama"), True),
    ]
    mock_evaluate_stage.side_effect = [
        RuntimeError("opencode down"),
        RuntimeError("openrouter 429"),
        (94, True, "OK via ollama"),
    ]

    evaluation = evaluate_language_diff(diffs_path=diff_file, language="go")

    assert evaluation.status == "APPROVED"
    assert evaluation.compliance_score == 94
    assert mock_evaluate_stage.call_count == 3
    assert mock_evaluate_stage.call_args_list[0].kwargs["apply_token_budget"] is False
    assert mock_evaluate_stage.call_args_list[1].kwargs["apply_token_budget"] is False
    assert mock_evaluate_stage.call_args_list[2].kwargs["apply_token_budget"] is True
