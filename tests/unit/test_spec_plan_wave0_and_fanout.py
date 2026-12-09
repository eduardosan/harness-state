"""Testes TDD para plan com frontmatter target_repositories, Onda 0 e fanout fail-loud."""

from pathlib import Path

import pytest

from harness_state.cli import resolve_spec_file_context
from harness_state.models import SpecRun, SubTask
from harness_state.orchestrator import parse_spec_with_waves
from harness_state.spec.fanout import fanout_all_repository_specs


def write_sample_spec_and_manifest(tmp_path: Path) -> tuple[Path, Path]:
    """Cria spec com frontmatter target_repositories (incluindo wave: 0) e manifest."""
    hub_dir = tmp_path / "paralax-spec-hub"
    specs_dir = hub_dir / "specs"
    specs_dir.mkdir(parents=True)

    manifest = hub_dir / "manifest.yaml"
    manifest.write_text(
        "project: paralax\n"
        "repositories:\n"
        "  - name: paralax-agents-common\n"
        "    repo: paralax-ia/paralax-agents-common\n"
        "    depends_on: []\n"
        "  - name: customer-support-vehicles\n"
        "    repo: paralax-ia/customer-support-vehicles\n"
        "    depends_on:\n"
        "      - paralax-agents-common\n"
        "  - name: argocd\n"
        "    repo: paralax-ia/argocd\n"
        "    depends_on:\n"
        "      - customer-support-vehicles\n",
        encoding="utf-8",
    )

    spec_file = specs_dir / "SPEC-024-ttl-memoria.md"
    spec_file.write_text(
        "---\n"
        "spec_id: SPEC-024\n"
        "title: TTL 30 dias\n"
        "target_repositories:\n"
        "  - repo: paralax-ia/paralax-agents-common\n"
        "    wave: 0\n"
        "    role: spike\n"
        "  - repo: paralax-ia/argocd\n"
        "    wave: 0\n"
        "    role: spike\n"
        "  - repo: paralax-ia/paralax-agents-common\n"
        "    wave: 1\n"
        "    role: shared-library\n"
        "  - repo: paralax-ia/customer-support-vehicles\n"
        "    wave: 2\n"
        "    role: ai-agent\n"
        "  - repo: paralax-ia/argocd\n"
        "    wave: 3\n"
        "    role: gitops\n"
        "status: APPROVED\n"
        "---\n\n"
        "# SPEC-024: TTL 30 dias\n\n"
        "## Tarefas\n"
        "- [ ] Validar `VertexAiSessionService` e `expire_time` no `get_session`.\n"
        "- [ ] Implementar `TTLSessionService` com `app_name`.\n",
        encoding="utf-8",
    )
    return spec_file, manifest


def test_resolve_spec_file_context_uses_frontmatter_repos_and_preserves_wave_zero(
    tmp_path: Path,
) -> None:
    """Business Rule: `harness spec plan` usa target_repositories e preserva Onda 0."""
    spec_file, manifest = write_sample_spec_and_manifest(tmp_path)

    ctx = resolve_spec_file_context(str(spec_file), str(manifest))
    assert ctx is not None
    _, spec_id, _, subtasks = ctx
    assert spec_id == "SPEC-024"
    assert len(subtasks) == 5

    repos = {task.repo for task in subtasks.values()}
    assert repos == {
        "paralax-ia/paralax-agents-common",
        "paralax-ia/customer-support-vehicles",
        "paralax-ia/argocd",
    }
    assert "VertexAiSessionService" not in repos
    assert "expire_time" not in repos

    wave_zero_repos = {task.repo for task in subtasks.values() if task.wave == 0}
    assert wave_zero_repos == {
        "paralax-ia/paralax-agents-common",
        "paralax-ia/argocd",
    }


def test_fanout_ignores_polluted_specrun_symbols_and_fails_loud_when_strict(
    tmp_path: Path,
) -> None:
    """Business Rule: Fan-out usa frontmatter sem poluição e falha em modo strict."""
    spec_file, manifest = write_sample_spec_and_manifest(tmp_path)
    ws_root = tmp_path / "workspace"
    (ws_root / "paralax-agents-common").mkdir(parents=True)

    polluted_spec_run = SpecRun(
        spec_id="SPEC-024",
        title="TTL 30 dias",
        author="test",
        tasks={
            "task-1": SubTask(id="task-1", repo="expire_time", branch="b1", wave=1),
            "task-2": SubTask(id="task-2", repo="get_session", branch="b2", wave=1),
        },
    )

    generated = fanout_all_repository_specs(
        main_spec_path=spec_file,
        workspace_root=ws_root,
        main_spec=polluted_spec_run,
        manifest_path=manifest,
        fail_on_missing=False,
    )
    assert list(generated.keys()) == ["paralax-ia/paralax-agents-common"]

    with pytest.raises(FileNotFoundError) as exc_info:
        fanout_all_repository_specs(
            main_spec_path=spec_file,
            workspace_root=ws_root,
            main_spec=parse_spec_with_waves(spec_file, manifest_path=manifest),
            manifest_path=manifest,
            fail_on_missing=True,
        )
    assert "paralax-ia/argocd" in str(exc_info.value)
    assert "paralax-ia/customer-support-vehicles" in str(exc_info.value)
