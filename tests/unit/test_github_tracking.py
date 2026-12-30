"""Testes unitários de Issues de rastreamento GitHub para CHG/BUG (REQ-LC-03)."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from harness_state.change_orchestrator import finish_change_wave
from harness_state.cli import main
from harness_state.github_tracking import (
    close_artifact_tracking_issue,
    close_tracking_issue,
    comment_artifact_tracking_issue,
    ensure_change_tracking_issue,
    extract_tracking_issue,
    record_tracking_issue_in_frontmatter,
    resolve_hub_github_repo,
    sync_artifact_tracking_issue,
)
from harness_state.spec.proposals import extract_yaml_frontmatter


def make_change_file(
    spec_hub_dir: Path,
    change_id: str = "CHG-099",
    change_type: str = "feature",
    extra_frontmatter: str = "",
) -> Path:
    """Cria arquivo de Change Proposal mínimo para testes."""
    active_dir = spec_hub_dir / "changes" / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    change_path = active_dir / f"{change_id}-demo.md"
    change_path.write_text(
        f"---\n"
        f"type: change\n"
        f"change_id: {change_id}\n"
        f"change_type: {change_type}\n"
        f"status: APPROVED\n"
        f"primary_capability: spec-lifecycle\n"
        f"affected_capabilities:\n"
        f"- capability: '[[spec-lifecycle]]'\n"
        f"  role: primary\n"
        f"  requirements:\n"
        f"  - '[[REQ-LC-01]]'\n"
        f"prompts: []\n"
        f"{extra_frontmatter}"
        f"execution_waves:\n"
        f"- wave: 1\n"
        f"  phase: 2\n"
        f"  capability: spec-lifecycle\n"
        f"  repo: eduardosan/harness-state\n"
        f"  requirements:\n"
        f"  - REQ-LC-01\n"
        f"  depends_on: []\n"
        f"  release_gate: false\n"
        f"  required_release: null\n"
        f"  status: PENDING\n"
        f"---\n\n"
        f"# {change_id}: Demo de Rastreamento GitHub\n\n"
        f"Corpo do Change Proposal.\n",
        encoding="utf-8",
    )
    return change_path


def make_minimal_hub_for_finish(tmp_path: Path) -> Path:
    """Monta estrutura mínima de Spec Hub para consolidar onda final."""
    cap_dir = tmp_path / "capabilities" / "spec-lifecycle"
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "spec-lifecycle.md").write_text(
        "---\n"
        "type: capability\n"
        "capability_id: spec-lifecycle\n"
        "product: harness\n"
        "status: active\n"
        "requirements:\n"
        "- '[[REQ-LC-01]]'\n"
        "---\n\n"
        "# Spec Lifecycle\n",
        encoding="utf-8",
    )
    (cap_dir / "REQ-LC-01.md").write_text(
        "---\n"
        "type: requirement\n"
        "req_id: REQ-LC-01\n"
        "capability: '[[spec-lifecycle]]'\n"
        "status: active\n"
        "---\n\n"
        "# REQ-LC-01\n",
        encoding="utf-8",
    )
    (tmp_path / "manifest.yaml").write_text(
        "ecosystem: demo\nrepositories: []\n",
        encoding="utf-8",
    )
    return tmp_path


class RecordingGhRunner:
    """Executor fake para comandos `gh` em testes de tracking."""

    def __init__(
        self,
        *,
        list_payload: list[dict[str, object]] | None = None,
        create_url: str = "",
        forbid_create: bool = False,
    ) -> None:
        """Configura respostas e grava comandos executados."""
        self.calls: list[list[str]] = []
        self.list_payload = list(list_payload) if list_payload is not None else []
        self.create_url = create_url
        self.forbid_create = forbid_create

    def __call__(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        """Retorna saída determinística para list/create/edit/comment/close."""
        self.calls.append(cmd)
        if cmd[:3] == ["gh", "issue", "list"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps(self.list_payload), stderr=""
            )
        if cmd[:3] == ["gh", "issue", "create"]:
            if self.forbid_create:
                raise AssertionError(f"Não deve criar Issue duplicada: {cmd}")
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"{self.create_url}\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


class RecordingIssueCloser:
    """Stub chamável para registrar fechamentos no Gate 5."""

    def __init__(self) -> None:
        """Inicializa histórico de fechamentos."""
        self.closed: list[tuple[int, str, str]] = []

    def __call__(self, issue_number: int, repo: str, comment: str) -> bool:
        """Registra tentativa de fechamento e retorna sucesso."""
        self.closed.append((issue_number, repo, comment))
        return True


@pytest.mark.spec("REQ-LC-03")
def test_ensure_change_tracking_issue_creates_issue_and_updates_frontmatter(
    tmp_path: Path,
) -> None:
    """Business Rule: Cria Issue com label correta e grava no frontmatter."""
    change_path = make_change_file(tmp_path, change_id="CHG-042", change_type="feature")
    fake_runner = RecordingGhRunner(
        create_url="https://github.com/eduardosan/harness-spec-hub/issues/321"
    )

    num, url = ensure_change_tracking_issue(
        change_path,
        repo="eduardosan/harness-spec-hub",
        spec_hub_dir=tmp_path,
        runner=fake_runner,
    )

    assert num == 321
    assert url == "https://github.com/eduardosan/harness-spec-hub/issues/321"
    create_cmd = next(
        c for c in fake_runner.calls if c[:3] == ["gh", "issue", "create"]
    )
    assert "[CHG-042]" in create_cmd[create_cmd.index("--title") + 1]
    assert "spec" in create_cmd
    assert extract_tracking_issue(change_path) == (321, url)
    frontmatter, body = extract_yaml_frontmatter(change_path.read_text(encoding="utf-8"))
    assert frontmatter["tracking_issue"] == 321
    assert frontmatter["tracking_issue_url"] == url
    assert "Corpo do Change Proposal." in body


@pytest.mark.spec("REQ-LC-03")
def test_ensure_change_tracking_issue_reuses_existing_open_issue(
    tmp_path: Path,
) -> None:
    """Business Rule: Reutiliza Issue existente sem duplicar criação."""
    change_path = make_change_file(tmp_path, change_id="BUG-017", change_type="bug")
    fake_runner = RecordingGhRunner(
        list_payload=[
            {
                "number": 88,
                "url": "https://github.com/eduardosan/harness-spec-hub/issues/88",
                "title": "[BUG-017] Falha no timeout",
            }
        ],
        forbid_create=True,
    )

    num, url = ensure_change_tracking_issue(
        change_path,
        repo="eduardosan/harness-spec-hub",
        spec_hub_dir=tmp_path,
        runner=fake_runner,
    )

    assert num == 88
    assert url == "https://github.com/eduardosan/harness-spec-hub/issues/88"
    assert extract_tracking_issue(change_path) == (88, url)
    assert all(c[:3] != ["gh", "issue", "create"] for c in fake_runner.calls)

    record_tracking_issue_in_frontmatter(change_path, 88, url)
    num2, url2 = ensure_change_tracking_issue(
        change_path,
        repo="eduardosan/harness-spec-hub",
        spec_hub_dir=tmp_path,
        runner=lambda c: (_ for _ in ()).throw(AssertionError(f"Sem chamada: {c}")),
    )
    assert (num2, url2) == (88, url)


@pytest.mark.spec("REQ-LC-03")
def test_ensure_change_tracking_issue_gracefully_skips_non_github_dir(
    tmp_path: Path,
) -> None:
    """Business Rule: Sem remote GitHub ou repo explícito, degrada sem erro."""
    change_path = make_change_file(tmp_path, change_id="CHG-050")
    assert resolve_hub_github_repo(tmp_path) is None
    num, url = ensure_change_tracking_issue(change_path, spec_hub_dir=tmp_path)
    assert (num, url) == (None, None)


@pytest.mark.spec("REQ-LC-03")
def test_finish_change_wave_closes_tracking_issue_on_consolidation(
    tmp_path: Path,
) -> None:
    """Business Rule: Consolidação final do Gate 5 fecha a Issue vinculada."""
    hub_dir = make_minimal_hub_for_finish(tmp_path)
    change_path = make_change_file(
        hub_dir,
        change_id="CHG-077",
        extra_frontmatter=(
            "tracking_issue: 55\n"
            "tracking_issue_url: https://github.com/eduardosan/harness-spec-hub/issues/55\n"
        ),
    )
    fake_closer = RecordingIssueCloser()

    outcome = finish_change_wave(
        change_path=change_path,
        spec_hub_dir=hub_dir,
        wave_number=1,
        hub_repo="eduardosan/harness-spec-hub",
        issue_closer=fake_closer,
    )

    assert outcome["should_close_origin_issue"] is True
    assert outcome["closed_tracking_issue"] == 55
    assert len(fake_closer.closed) == 1
    assert fake_closer.closed[0][0] == 55
    assert fake_closer.closed[0][1] == "eduardosan/harness-spec-hub"

    fake_runner = RecordingGhRunner()

    assert (
        close_tracking_issue(
            55, "eduardosan/harness-spec-hub", "Fechado no Gate 5", runner=fake_runner
        )
        is True
    )
    assert fake_runner.calls[0][:4] == ["gh", "issue", "close", "55"]


@pytest.mark.spec("REQ-LC-03")
def test_spec_artifact_sync_comment_and_close(tmp_path: Path) -> None:
    """Business Rule: SPEC-*.md suporta create, sync_body, comment e close."""
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_path = specs_dir / "SPEC-123-demo.md"
    spec_path.write_text(
        "---\n"
        "spec_id: SPEC-123\n"
        "title: Demo Spec\n"
        "status: DRAFT\n"
        "prompts: []\n"
        "---\n\n"
        "# SPEC-123: Demo Spec\n\n"
        "Conteúdo inicial da spec.\n",
        encoding="utf-8",
    )
    fake_runner = RecordingGhRunner(
        create_url="https://github.com/eduardosan/harness-spec-hub/issues/512"
    )

    num, url = ensure_change_tracking_issue(
        spec_path,
        repo="eduardosan/harness-spec-hub",
        spec_hub_dir=tmp_path,
        runner=fake_runner,
    )
    assert num == 512
    assert url == "https://github.com/eduardosan/harness-spec-hub/issues/512"
    create_cmd = next(
        c for c in fake_runner.calls if c[:3] == ["gh", "issue", "create"]
    )
    assert "spec" in create_cmd
    assert "[SPEC-123]" in create_cmd[create_cmd.index("--title") + 1]

    # Atualiza o corpo e sincroniza via sync_artifact_tracking_issue
    updated_text = spec_path.read_text(encoding="utf-8") + "\nSeção refinada.\n"
    spec_path.write_text(updated_text, encoding="utf-8")
    sync_num, sync_url = sync_artifact_tracking_issue(
        spec_path,
        repo="eduardosan/harness-spec-hub",
        spec_hub_dir=tmp_path,
        comment="✏️ Refinada na thread",
        runner=fake_runner,
    )
    assert (sync_num, sync_url) == (512, url)
    edit_cmd = next(c for c in fake_runner.calls if c[:3] == ["gh", "issue", "edit"])
    assert "Seção refinada." in edit_cmd[edit_cmd.index("--body") + 1]
    comment_cmd = next(
        c for c in fake_runner.calls if c[:3] == ["gh", "issue", "comment"]
    )
    assert "Refinada" in comment_cmd[comment_cmd.index("--body") + 1]

    assert (
        comment_artifact_tracking_issue(
            spec_path,
            "Gate 2 aprovado",
            repo="eduardosan/harness-spec-hub",
            spec_hub_dir=tmp_path,
            runner=fake_runner,
        )
        is True
    )
    assert (
        close_artifact_tracking_issue(
            spec_path,
            "Gate 5 concluído",
            repo="eduardosan/harness-spec-hub",
            spec_hub_dir=tmp_path,
            runner=fake_runner,
        )
        == 512
    )
    assert any(c[:4] == ["gh", "issue", "close", "512"] for c in fake_runner.calls)


@pytest.mark.spec("REQ-LC-03")
def test_cli_issue_sync_json_output(tmp_path: Path) -> None:
    """Business Rule: `harness issue sync --json-output` emite contrato JSON."""
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_path = specs_dir / "SPEC-200-cli.md"
    spec_path.write_text(
        "---\nspec_id: SPEC-200\ntitle: CLI Sync\n---\n\n# SPEC-200: CLI Sync\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    with patch(
        "harness_state.cli_spec_hub.sync_artifact_tracking_issue",
        return_value=(77, "https://github.com/eduardosan/harness-spec-hub/issues/77"),
    ) as mock_sync:
        result = runner.invoke(
            main,
            [
                "issue",
                "sync",
                str(spec_path),
                "--repo",
                "eduardosan/harness-spec-hub",
                "--comment",
                "Atualizado",
                "--json-output",
            ],
        )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload == {
        "tracking_issue": 77,
        "tracking_issue_url": "https://github.com/eduardosan/harness-spec-hub/issues/77",
        "synced": True,
    }
    mock_sync.assert_called_once()


@pytest.mark.spec("REQ-LC-03")
def test_cli_issue_sync_emits_warning_on_oserror(tmp_path: Path) -> None:
    """Business Rule: Falha OSError ao sincronizar Issue emite aviso sem mascarar."""
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_path = specs_dir / "SPEC-201-err.md"
    spec_path.write_text(
        "---\nspec_id: SPEC-201\ntitle: CLI Err\n---\n\n# SPEC-201: CLI Err\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    with patch(
        "harness_state.cli_spec_hub.sync_artifact_tracking_issue",
        side_effect=OSError("gh unavailable"),
    ):
        result = runner.invoke(
            main,
            [
                "issue",
                "sync",
                str(spec_path),
                "--repo",
                "eduardosan/harness-spec-hub",
                "--json-output",
            ],
        )

    assert result.exit_code == 0, result.output
    assert "gh unavailable" in result.output
    assert '"synced": false' in result.output
