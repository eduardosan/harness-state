"""Testes unitários do sensor determinístico de sincronização de prompts (Langfuse SSOT)."""

import hashlib
import json
from pathlib import Path

from harness_state.catalog.pipeline.sensors import prompt_sync_sensor

CATALOG_PIPELINE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "harness_state"
    / "catalog"
    / "pipeline"
)


def test_prompt_sync_sensor_passes_when_no_prompt_files_modified(tmp_path: Path) -> None:
    """Business Rule: diffs sem arquivos de prompt devem passar sem bloqueio."""
    violations = prompt_sync_sensor.check_prompt_files(
        repo_root=tmp_path,
        changed_files=["src/app/service.py", "tests/unit/test_prompts.py"],
    )
    assert violations == []


def test_prompt_sync_sensor_blocks_unsynced_prompt_modification(tmp_path: Path) -> None:
    """Business Rule: alterar arquivo de prompt sem recibo de sync no Langfuse bloqueia com PROMPT001."""
    prompt_file = tmp_path / "src" / "agent" / "prompts.py"
    prompt_file.parent.mkdir(parents=True)
    prompt_file.write_text('SYSTEM_PROMPT = "You are a helpful agent."\n', encoding="utf-8")

    violations = prompt_sync_sensor.check_prompt_files(
        repo_root=tmp_path,
        changed_files=["src/agent/prompts.py"],
    )
    assert len(violations) == 1
    assert "PROMPT001" in violations[0]
    assert "Langfuse" in violations[0]


def test_prompt_sync_sensor_passes_when_receipt_matches_current_sha256(
    tmp_path: Path,
) -> None:
    """Business Rule: recibo .harness/prompt_sync.json com sha256 atual libera o commit/verify."""
    prompt_file = tmp_path / "src" / "agent" / "coder_prompts.py"
    prompt_file.parent.mkdir(parents=True)
    content = 'CODER_PROMPT = "Follow TDD."\n'
    prompt_file.write_text(content, encoding="utf-8")

    receipt_path = tmp_path / ".harness" / "prompt_sync.json"
    receipt_path.parent.mkdir(parents=True)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    receipt_path.write_text(
        json.dumps(
            {
                "src/agent/coder_prompts.py": {
                    "sha256": digest,
                    "langfuse_status": "draft",
                }
            }
        ),
        encoding="utf-8",
    )

    violations = prompt_sync_sensor.check_prompt_files(
        repo_root=tmp_path,
        changed_files=["src/agent/coder_prompts.py"],
    )
    assert violations == []


def test_pre_commit_and_justfile_wire_prompt_sync_sensor() -> None:
    """Business Rule: pre-commit e python/justfile devem invocar prompt_sync_sensor.py."""
    pre_commit = (CATALOG_PIPELINE / "hooks" / "pre-commit").read_text(encoding="utf-8")
    justfile = (CATALOG_PIPELINE / "python" / "justfile").read_text(encoding="utf-8")

    assert "prompt_sync_sensor.py" in pre_commit
    assert "prompt_sync_sensor.py" in justfile
