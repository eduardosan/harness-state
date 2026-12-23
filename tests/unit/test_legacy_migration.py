"""Testes unitários do conversor determinístico `harness hub migrate`."""

from pathlib import Path

import pytest
import yaml

from harness_state.capabilities import load_all_capability_nodes, load_all_requirements
from harness_state.spec.legacy_migration import migrate_legacy_spec_hub


def _create_fake_hub_and_spokes(tmp_path: Path) -> tuple[Path, Path]:
    """Monta um hub legado mínimo com 2 capabilities, 3 specs, produto e 2 spokes Python."""
    ws = tmp_path / "ws"
    hub = ws / "demo-spec-hub"
    (hub / "capabilities" / "base-cap").mkdir(parents=True)
    (hub / "capabilities" / "crm-cap").mkdir(parents=True)
    (hub / "specs").mkdir(parents=True)
    (hub / "products").mkdir(parents=True)

    (hub / "manifest.yaml").write_text(
        'version: "1.0"\n'
        'project: "demo-org"\n'
        'ecosystem: "demo"\n'
        "repositories:\n"
        "  - name: base-lib\n    repo: demo-org/base-lib\n    role: shared-library\n"
        "    language: python\n    depends_on: []\n"
        "  - name: crm-sdk\n    repo: demo-org/crm-sdk\n    role: sdk\n"
        "    language: python\n    depends_on: [base-lib]\n",
        encoding="utf-8",
    )
    (hub / "capabilities" / "base-cap" / "capability.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "capability_id": "base-cap",
                "name": "Base Cap",
                "subdomain_type": "core",
                "scope": "platform",
                "supported_products": ["prod-a"],
                "description": "Base compartilhada.",
                "ubiquitous_language": {"Prompt": "Instrução gerenciada."},
                "context_map": {
                    "upstream_authoritative": "adk",
                    "sdk_layer": "base-lib",
                    "downstream_consumers": ["crm-sdk"],
                },
                "specs": [{"spec_id": "SPEC-001", "status": "MERGED", "title": "Base"}],
                "runtime_contracts": {"classes": [{"name": "Noise"}]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (hub / "capabilities" / "crm-cap" / "capability.yaml").write_text(
        yaml.safe_dump(
            {
                "version": "1.0",
                "capability_id": "crm-cap",
                "name": "CRM Cap",
                "subdomain_type": "supporting",
                "scope": "platform",
                "supported_products": ["prod-a"],
                "description": "Integração CRM.",
                "ubiquitous_language": {},
                "context_map": {
                    "upstream_authoritative": "crm",
                    "sdk_layer": "crm-sdk",
                    "downstream_consumers": [],
                },
                "specs": [{"spec_id": "SPEC-002", "status": "DRAFT", "title": "CRM"}],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    # Spec 1: sem frontmatter, resolvida pela lista specs da capability, sem seção de critérios
    (hub / "specs" / "SPEC-001-base.md").write_text(
        "# SPEC-001: Base sem frontmatter\n\n## 1. Contexto\n\nTexto inicial.\n",
        encoding="utf-8",
    )
    # Spec 2: com prompts em dict e seção de critérios Gherkin
    (hub / "specs" / "SPEC-002-crm-sync.md").write_text(
        "---\n"
        "spec_id: SPEC-002\n"
        "title: Sincronizacao CRM\n"
        "capability: crm-cap\n"
        "status: DRAFT\n"
        "target_repositories:\n"
        "  - repo: demo-org/crm-sdk\n"
        "prompts:\n"
        "  - name: crm/classifier\n"
        "    file: crm_pkg/prompts.py\n"
        "---\n\n"
        "# SPEC-002: Sincronizacao CRM\n\n"
        "## 4. Critérios de Aceitação (Gherkin)\n\n"
        "- Dado um contato Quando sincroniza Então persiste.\n",
        encoding="utf-8",
    )
    # Spec 3: com frontmatter e seção Critérios sem número
    (hub / "specs" / "SPEC-003-crm-audit.md").write_text(
        "---\n"
        "spec_id: SPEC-003\n"
        "title: Auditoria CRM\n"
        "capability: crm-cap\n"
        "status: APPROVED\n"
        "---\n\n"
        "# SPEC-003: Auditoria CRM\n\n"
        "## Critérios de Aceitação\n\n"
        "- Dado evento Quando grava Então registra log.\n",
        encoding="utf-8",
    )
    (hub / "products" / "prod-a.yaml").write_text(
        yaml.safe_dump(
            {
                "product_id": "prod-a",
                "name": "Produto A",
                "client_segment": "B2B",
                "description": "Descrição do produto.",
                "repositories": ["crm-sdk"],
                "capabilities": ["base-cap", "crm-cap"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    base_lib = ws / "base-lib"
    (base_lib / "base_pkg").mkdir(parents=True)
    (base_lib / "pyproject.toml").write_text(
        '[project]\nname = "base-lib"\ndependencies = []\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["base_pkg"]\n',
        encoding="utf-8",
    )
    crm_sdk = ws / "crm-sdk"
    (crm_sdk / "crm_pkg").mkdir(parents=True)
    (crm_sdk / "pyproject.toml").write_text(
        '[project]\nname = "crm-sdk"\ndependencies = ["base-lib>=0.1.0"]\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["crm_pkg"]\n',
        encoding="utf-8",
    )
    return hub, ws


@pytest.mark.spec("REQ-LC-01")
@pytest.mark.spec("REQ-CR-01")
def test_migrate_legacy_spec_hub_dry_run_does_not_write(tmp_path: Path) -> None:
    """Business Rule: --dry-run não deve gravar arquivos nem remover capability.yaml ou specs."""
    hub, ws = _create_fake_hub_and_spokes(tmp_path)
    report = migrate_legacy_spec_hub(
        spec_hub_dir=hub,
        workspace_root=ws,
        req_prefixes={"base-cap": "BASE", "crm-cap": "CRM"},
        dry_run=True,
    )
    assert len(report["specs_mapped"]) == 3
    assert report["specs_without_capability"] == []
    assert report["capability_dag"] == {"base-cap": [], "crm-cap": ["base-cap"]}
    assert (hub / "capabilities" / "base-cap" / "capability.yaml").is_file()
    assert (hub / "specs" / "SPEC-001-base.md").is_file()
    assert not (hub / "catalog.yaml").exists()


@pytest.mark.spec("REQ-LC-01")
@pytest.mark.spec("REQ-CR-01")
def test_migrate_legacy_spec_hub_converts_capabilities_reqs_and_archives(
    tmp_path: Path,
) -> None:
    """Business Rule: Migração deve converter capability.yaml em Living Capabilities, extrair Gherkin, arquivar specs e gerar catálogo."""
    hub, ws = _create_fake_hub_and_spokes(tmp_path)
    report = migrate_legacy_spec_hub(
        spec_hub_dir=hub,
        workspace_root=ws,
        req_prefixes={"base-cap": "BASE", "crm-cap": "CRM"},
        remove_legacy=True,
        dry_run=False,
    )
    assert report["ecosystem"] == "demo"
    assert not (hub / "capabilities" / "base-cap" / "capability.yaml").exists()
    assert not (hub / "specs" / "SPEC-001-base.md").exists()
    assert (hub / "specs" / "archive" / "SPEC-001-base.md").is_file()
    assert (hub / "products" / "prod-a.md").is_file()
    assert (hub / "catalog.yaml").is_file()
    assert (hub / "Dashboard.base").is_file()
    assert (hub / "changes" / "archive" / "CHG-001-living-capabilities-migration.md").is_file()

    caps = {cap.capability_id: cap for cap, _ in load_all_capability_nodes(hub)}
    assert caps["crm-cap"].depends_on_capabilities == ["base-cap"]
    assert any(owner.path == "crm_pkg/" for owner in caps["crm-cap"].code_owners)

    reqs = {req.req_id: (req, path) for req, path in load_all_requirements(hub)}
    assert set(reqs) == {"REQ-BASE-001", "REQ-CRM-002", "REQ-CRM-003"}
    assert "gherkin_missing: true" in reqs["REQ-BASE-001"][1].read_text(encoding="utf-8")
    assert "Dado um contato" in reqs["REQ-CRM-002"][1].read_text(encoding="utf-8")
    assert "crm/classifier" in reqs["REQ-CRM-002"][1].read_text(encoding="utf-8")
