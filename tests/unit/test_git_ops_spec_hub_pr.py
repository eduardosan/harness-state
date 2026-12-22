"""Testes unitários para desduplicação de Pull Requests no Spec Hub."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_state.git_ops import get_active_pr_info, publish_spec_hub_pr


def test_get_active_pr_info_finds_open_pr_for_spec_on_different_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: Deve localizar PR aberto da mesma spec mesmo em branch diferente de spec/<id>."""
    pr_list_payload = json.dumps(
        [
            {
                "number": 57,
                "url": "https://github.com/eduardosan/harness-spec-hub/pull/57",
                "title": "docs(spec): [SPEC-016] Centralização Completa",
                "headRefName": "spec/SPEC-016-centralized-flywheel-operational-pipelines",
            }
        ]
    )
    with (
        patch("harness_state.git_ops.is_github_repo", return_value=True),
        patch(
            "harness_state.git_ops.subprocess.run",
            side_effect=[
                MagicMock(returncode=1, stdout="", stderr="no pull requests found"),
                MagicMock(returncode=0, stdout=pr_list_payload, stderr=""),
            ],
        ),
    ):
        pr_num, pr_url = get_active_pr_info(
            tmp_path,
            "spec/spec-016",
            spec_id="SPEC-016",
        )

    assert pr_num == 57
    assert pr_url == "https://github.com/eduardosan/harness-spec-hub/pull/57"


def test_get_active_pr_info_respects_spec_id_word_boundaries(
    tmp_path: Path,
) -> None:
    """Business Rule: Busca por spec_id não deve confundir SPEC-016 com SPEC-0160."""
    pr_list_payload = json.dumps(
        [
            {
                "number": 99,
                "url": "https://github.com/eduardosan/harness-spec-hub/pull/99",
                "title": "docs(spec): [SPEC-0160] Outra spec",
                "headRefName": "spec/spec-0160-other",
            }
        ]
    )
    with (
        patch("harness_state.git_ops.is_github_repo", return_value=True),
        patch(
            "harness_state.git_ops.subprocess.run",
            side_effect=[
                MagicMock(returncode=1, stdout="", stderr="no pull requests found"),
                MagicMock(returncode=0, stdout=pr_list_payload, stderr=""),
            ],
        ),
    ):
        pr_num, pr_url = get_active_pr_info(
            tmp_path,
            "spec/spec-016",
            spec_id="SPEC-016",
        )

    assert pr_num is None
    assert pr_url is None


def test_get_active_pr_info_ignores_closed_or_merged_branch_pr(
    tmp_path: Path,
) -> None:
    """Business Rule: PR fechado ou merged na branch não deve ser tratado como PR aberto ativo."""
    closed_pr_payload = json.dumps(
        {
            "number": 54,
            "url": "https://github.com/eduardosan/harness-spec-hub/pull/54",
            "state": "CLOSED",
        }
    )
    with (
        patch("harness_state.git_ops.is_github_repo", return_value=True),
        patch(
            "harness_state.git_ops.subprocess.run",
            side_effect=[
                MagicMock(returncode=0, stdout=closed_pr_payload, stderr=""),
                MagicMock(returncode=0, stdout="[]", stderr=""),
            ],
        ),
    ):
        pr_num, pr_url = get_active_pr_info(
            tmp_path,
            "spec/spec-015",
            spec_id="SPEC-015",
        )

    assert pr_num is None
    assert pr_url is None


def test_publish_spec_hub_pr_reuses_existing_pr_before_creating_branch(
    tmp_path: Path,
) -> None:
    """Business Rule: publish_spec_hub_pr não deve criar branch nem duplicar PR quando já existe PR aberto para a spec."""
    hub_dir = tmp_path / "harness-spec-hub"
    (hub_dir / ".git").mkdir(parents=True, exist_ok=True)
    specs_dir = hub_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_file = specs_dir / "SPEC-016-centralized.md"
    spec_file.write_text("---\nspec_id: SPEC-016\n---\n", encoding="utf-8")

    with (
        patch(
            "harness_state.git_ops.get_active_pr_info",
            return_value=(
                57,
                "https://github.com/eduardosan/harness-spec-hub/pull/57",
            ),
        ) as mock_pr_info,
        patch(
            "harness_state.git_ops.ensure_working_branch",
            return_value=True,
        ) as mock_branch,
        patch("harness_state.git_ops.subprocess.run") as mock_run,
    ):
        pr_num, pr_url, msg = publish_spec_hub_pr(
            spec_hub_dir=hub_dir,
            spec_path=spec_file,
            spec_id="SPEC-016",
            spec_title="Centralização Completa",
        )

    assert pr_num == 57
    assert pr_url == "https://github.com/eduardosan/harness-spec-hub/pull/57"
    assert "PR central #57" in msg
    mock_pr_info.assert_called_once_with(
        hub_dir,
        "spec/spec-016",
        spec_id="SPEC-016",
    )
    mock_branch.assert_not_called()
    mock_run.assert_not_called()
