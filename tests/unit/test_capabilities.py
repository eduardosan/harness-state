"""Testes unitários para o extrator de capacidades da plataforma."""

import ast
import tempfile
from pathlib import Path

import pytest
import yaml

from harness_state import (
    capabilities,
    capability_inspector,
    capability_manifest,
    judge,
    judge_local,
)
from harness_state.capabilities import (
    BusinessCapability,
    CapabilityExtractor,
    CapabilityModel,
    DomainInspector,
    ProductModel,
    build_catalog,
    generate_obsidian_base,
    load_all_products,
    load_business_capability,
    load_capability_markdown,
    load_manifest,
    load_product,
    load_requirement_markdown,
    resolve_code_owner,
    save_business_capability,
)
from harness_state.models import CapabilityNode, CodeOwnerRef
from harness_state.sensors import (
    modularity_ast,
    modularity_graph,
    modularity_metrics,
    modularity_types,
)
from harness_state.spec import (
    fanout,
    fanout_filter,
    fanout_merge,
    fanout_reconcile,
    fanout_slices,
)


def test_load_manifest_valid() -> None:
    """Business Rule: Deve carregar repos e dependências do manifest.yaml."""
    content = {
        "version": "1.0",
        "project": "paralax-ia",
        "repositories": [
            {
                "name": "paralax-evo-crm",
                "repo": "paralax-ia/paralax-evo-crm",
                "role": "sdk",
                "language": "python",
                "depends_on": [],
            },
            {
                "name": "customer-support-vehicles",
                "repo": "paralax-ia/customer-support-vehicles",
                "role": "ai-agent",
                "language": "python",
                "depends_on": ["paralax-evo-crm"],
            },
        ],
    }
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(content, f)
        temp_path = Path(f.name)

    manifest = load_manifest(temp_path)
    assert manifest.project == "paralax-ia"
    assert len(manifest.repositories) == 2
    assert manifest.repositories[0].name == "paralax-evo-crm"
    assert manifest.repositories[1].depends_on == ["paralax-evo-crm"]


def test_extract_python_classes_and_functions() -> None:
    """Business Rule: Extrai classes, métodos e docstrings públicas de módulos."""
    code = '''
class CRMAPIClient:
    """Cliente HTTP para comunicação assíncrona com o CRM."""

    async def health_check(self) -> dict:
        """Verifica a saúde do serviço."""
        return {"status": "healthy"}

    def _private_method(self):
        pass

def calculate_checksum(data: str) -> str:
    """Calcula o checksum SHA256 dos dados."""
    return "abc"
'''
    with tempfile.TemporaryDirectory() as tmpdir:
        repo_dir = Path(tmpdir)
        src_file = repo_dir / "client.py"
        src_file.write_text(code, encoding="utf-8")

        extractor = CapabilityExtractor()
        cap = extractor.inspect_python_repo(
            repo_name="paralax-evo-crm",
            role="sdk",
            repo_dir=repo_dir,
        )

        assert cap.name == "paralax-evo-crm"
        assert cap.role == "sdk"
        assert len(cap.classes) == 1
        assert cap.classes[0]["name"] == "CRMAPIClient"
        assert len(cap.classes[0]["methods"]) == 1
        assert cap.classes[0]["methods"][0]["name"] == "health_check"
        assert len(cap.functions) == 1
        assert cap.functions[0]["name"] == "calculate_checksum"


def test_export_capability_to_yaml() -> None:
    """Business Rule: Exporta especificação de capacidade em YAML padronizado."""
    cap = CapabilityModel(
        name="customer-support-vehicles",
        role="ai-agent",
        language="python",
        description="Agente de atendimento a clientes de concessionárias",
        classes=[
            {
                "name": "VehiclesAgent",
                "docstring": "Agente ADK",
                "methods": [{"name": "run", "docstring": "Executa fluxo"}],
            }
        ],
        functions=[],
        routes=[],
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        out_dir = Path(tmpdir)
        extractor = CapabilityExtractor()
        out_file = extractor.export_capability_yaml(cap, out_dir)

        assert out_file.is_file()
        with open(out_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        assert data["name"] == "customer-support-vehicles"
        assert data["role"] == "ai-agent"
        assert data["classes"][0]["name"] == "VehiclesAgent"


def test_load_and_save_business_capability() -> None:
    """Business Rule: Carrega e persiste Business Capabilities no formato DDD."""
    cap_data = {
        "version": "1.0",
        "capability_id": "customer-relationship-management",
        "name": "Gestão de CRM",
        "subdomain_type": "supporting",
        "description": "Gestão de contatos e conversas",
        "ubiquitous_language": {
            "Contact": "Pessoa física ou jurídica no CRM.",
            "WorkingHours": "Janela de expediente comercial.",
        },
        "context_map": {
            "upstream_authoritative": "evo-ai-crm-community",
            "sdk_layer": "paralax-evo-crm",
            "downstream_consumers": ["customer-support-vehicles"],
        },
        "specs": [
            {
                "id": "SPEC-001",
                "title": "Healthcheck",
                "status": "MERGED",
                "spec_path": "specs/SPEC-001.md",
            }
        ],
        "runtime_contracts": {
            "classes": [{"name": "CRMAPIClient", "methods": ["health_check"]}]
        },
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        cap_file = Path(tmpdir) / "capability.yaml"
        with open(cap_file, "w", encoding="utf-8") as f:
            yaml.dump(cap_data, f)

        loaded = load_business_capability(cap_file)
        assert loaded.capability_id == "customer-relationship-management"
        assert loaded.subdomain_type == "supporting"
        assert "Contact" in loaded.ubiquitous_language
        assert loaded.context_map["sdk_layer"] == "paralax-evo-crm"
        assert len(loaded.specs) == 1
        assert loaded.specs[0]["id"] == "SPEC-001"

        loaded.name = "CRM Atualizado"
        save_business_capability(loaded, cap_file)

        reloaded = load_business_capability(cap_file)
        assert reloaded.name == "CRM Atualizado"


def test_domain_inspector_audit_and_sync() -> None:
    """Business Rule: DomainInspector audita domínio e sincroniza contratos."""
    cap = BusinessCapability(
        version="1.0",
        capability_id="customer-relationship-management",
        name="CRM",
        subdomain_type="supporting",
        description="Domínio de CRM",
        ubiquitous_language={
            "Contact": "Identidade do contato.",
            "WorkingHours": "Janela de atendimento.",
            "Invoice": "Fatura financeira.",
        },
        context_map={
            "sdk_layer": "paralax-evo-crm",
            "downstream_consumers": [],
        },
        specs=[],
        runtime_contracts={},
    )

    sample_code = '''
class ContactClient:
    """Cliente para manipulação de Contact e WorkingHours."""

    def get_contact(self, contact_id: str):
        """Retorna os dados do Contact."""
        return {}

    def check_working_hours(self):
        """Valida WorkingHours."""
        return True
'''
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace_dir = Path(tmpdir)
        sdk_dir = workspace_dir / "paralax-evo-crm"
        sdk_dir.mkdir(parents=True)
        (sdk_dir / "client.py").write_text(sample_code, encoding="utf-8")

        inspector = DomainInspector()
        audit_result = inspector.audit_capability(cap, workspace_dir)

        assert "Contact" in audit_result["terms_covered"]
        assert "WorkingHours" in audit_result["terms_covered"]
        assert "Invoice" in audit_result["terms_missing"]
        assert len(audit_result["classes"]) >= 1

        cap_file = workspace_dir / "capability.yaml"
        synced_cap = inspector.sync_capability(cap, workspace_dir, cap_file)

        assert cap_file.is_file()
        assert len(synced_cap.runtime_contracts["classes"]) >= 1
        assert synced_cap.runtime_contracts["classes"][0]["name"] == "ContactClient"


def test_domain_inspector_update_spec_status() -> None:
    """Business Rule: Atualiza o status de spec em sua capability."""
    cap_data = {
        "version": "1.0",
        "capability_id": "customer-relationship-management",
        "name": "CRM",
        "subdomain_type": "supporting",
        "description": "CRM",
        "ubiquitous_language": {},
        "context_map": {},
        "specs": [
            {
                "id": "SPEC-002",
                "title": "Messaging",
                "status": "PROPOSED",
                "spec_path": "specs/SPEC-002.md",
            }
        ],
        "runtime_contracts": {},
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        spec_hub_dir = Path(tmpdir)
        cap_dir = spec_hub_dir / "capabilities" / "customer-relationship-management"
        cap_dir.mkdir(parents=True)
        cap_file = cap_dir / "capability.yaml"
        with open(cap_file, "w", encoding="utf-8") as f:
            yaml.dump(cap_data, f)

        inspector = DomainInspector()
        updated = inspector.update_spec_status(spec_hub_dir, "SPEC-002", "MERGED")
        assert updated is True

        with open(cap_file, "r", encoding="utf-8") as f:
            updated_data = yaml.safe_load(f)

        assert updated_data["specs"][0]["status"] == "MERGED"


def test_domain_inspector_map_all_repositories() -> None:
    """Business Rule: Mapeia repositórios do manifesto e detecta órfãos."""
    manifest_content = {
        "version": "1.0",
        "project": "paralax-ia",
        "repositories": [
            {
                "name": "paralax-evo-crm",
                "repo": "paralax-ia/paralax-evo-crm",
                "role": "sdk",
                "language": "python",
            },
            {
                "name": "unmapped-service",
                "repo": "paralax-ia/unmapped-service",
                "role": "microservice",
                "language": "python",
            },
        ],
    }

    cap_data = {
        "version": "1.0",
        "capability_id": "customer-relationship-management",
        "name": "CRM",
        "subdomain_type": "supporting",
        "description": "CRM",
        "ubiquitous_language": {"Contact": "Contato"},
        "context_map": {
            "sdk_layer": "paralax-evo-crm",
            "downstream_consumers": [],
        },
        "specs": [],
        "runtime_contracts": {},
    }

    crm_code = '''
class CRMClient:
    """Cliente para Contact."""

    def get_contact(self):
        """Busca Contact."""
        return {}
'''
    unmapped_code = '''
class UnmappedWorker:
    """Worker sem capability."""

    def execute(self):
        pass
'''

    with tempfile.TemporaryDirectory() as tmpdir:
        root_dir = Path(tmpdir)
        spec_hub_dir = root_dir / "paralax-spec-hub"
        workspace_dir = root_dir / "workspace"

        spec_hub_dir.mkdir()
        workspace_dir.mkdir()

        with open(spec_hub_dir / "manifest.yaml", "w", encoding="utf-8") as f:
            yaml.dump(manifest_content, f)

        cap_dir = spec_hub_dir / "capabilities" / "customer-relationship-management"
        cap_dir.mkdir(parents=True)
        cap_file = cap_dir / "capability.yaml"
        with open(cap_file, "w", encoding="utf-8") as f:
            yaml.dump(cap_data, f)

        crm_repo = workspace_dir / "paralax-evo-crm"
        crm_repo.mkdir()
        (crm_repo / "client.py").write_text(crm_code, encoding="utf-8")

        unmapped_repo = workspace_dir / "unmapped-service"
        unmapped_repo.mkdir()
        (unmapped_repo / "worker.py").write_text(unmapped_code, encoding="utf-8")

        inspector = DomainInspector()
        report = inspector.map_all_repositories(spec_hub_dir, workspace_dir)

        assert report["project_name"] == "paralax-ia"
        assert report["total_repositories"] == 2
        assert "paralax-evo-crm" in report["inspected_repositories"]
        assert "unmapped-service" in report["inspected_repositories"]
        assert "unmapped-service" in report["unmapped_repositories"]
        assert len(report["capabilities_mapped"]) == 1
        assert (
            report["capabilities_mapped"][0]["capability_id"]
            == "customer-relationship-management"
        )
        assert len(report["capabilities_mapped"][0]["classes"]) >= 1

        with open(cap_file, "r", encoding="utf-8") as f:
            disk_cap = yaml.safe_load(f)
        assert len(disk_cap["runtime_contracts"]["classes"]) >= 1
        assert disk_cap["runtime_contracts"]["classes"][0]["name"] == "CRMClient"


def test_load_product_valid() -> None:
    """Business Rule: Carrega metadados e capacidades de um Produto a partir do YAML."""
    product_data = {
        "version": "1.0",
        "product_id": "customer-support-vehicles",
        "name": "Dealership Support",
        "client_segment": "Automotive Dealerships",
        "description": "Atendimento automatizado para concessionárias.",
        "repositories": ["customer-support-vehicles"],
        "capabilities": ["conversational-ai-agent", "customer-relationship-management"],
    }
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(product_data, f)
        temp_path = Path(f.name)

    product = load_product(temp_path)
    assert isinstance(product, ProductModel)
    assert product.product_id == "customer-support-vehicles"
    assert product.name == "Dealership Support"
    assert product.client_segment == "Automotive Dealerships"
    assert "customer-support-vehicles" in product.repositories
    assert "conversational-ai-agent" in product.capabilities


def test_load_all_products() -> None:
    """Business Rule: Carrega produtos na pasta products/ do spec hub."""
    with tempfile.TemporaryDirectory() as tmpdir:
        spec_hub_dir = Path(tmpdir)
        products_dir = spec_hub_dir / "products"
        products_dir.mkdir()

        p1_data = {
            "version": "1.0",
            "product_id": "dealership-support",
            "name": "Dealership Support",
            "client_segment": "Automotive",
            "description": "Vendas e pós-vendas",
            "repositories": ["dealership-repo"],
            "capabilities": ["crm"],
        }
        p2_data = {
            "version": "1.0",
            "product_id": "clinic-support",
            "name": "Clinic Support",
            "client_segment": "Health",
            "description": "Agendamentos de saúde",
            "repositories": ["clinic-repo"],
            "capabilities": ["scheduling"],
        }
        with open(products_dir / "dealership.yaml", "w", encoding="utf-8") as f:
            yaml.dump(p1_data, f)
        with open(products_dir / "clinic.yaml", "w", encoding="utf-8") as f:
            yaml.dump(p2_data, f)

        loaded_products = load_all_products(spec_hub_dir)
        assert len(loaded_products) == 2
        product_ids = [p[0].product_id for p in loaded_products]
        assert "dealership-support" in product_ids
        assert "clinic-support" in product_ids


def test_business_capability_scope_and_supported_products() -> None:
    """Business Rule: Valida scope e supported_products na BusinessCapability."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cap_file = Path(tmpdir) / "capability.yaml"
        cap = BusinessCapability(
            capability_id="appointment-scheduling",
            name="Agendamento",
            scope="product-specific",
            supported_products=["duo-dermato-support"],
            subdomain_type="core",
            description="Agendamento médico",
        )
        save_business_capability(cap, cap_file)

        loaded = load_business_capability(cap_file)
        assert loaded.scope == "product-specific"
        assert loaded.supported_products == ["duo-dermato-support"]


def test_map_all_repositories_with_products() -> None:
    """Business Rule: map_all_repositories organiza dados por Produto."""
    manifest_content = {
        "version": "1.0",
        "project": "paralax-ia",
        "repositories": [
            {
                "name": "customer-support-vehicles",
                "repo": "paralax-ia/customer-support-vehicles",
                "role": "ai-agent",
                "language": "python",
                "depends_on": [],
            }
        ],
    }
    cap_data = {
        "version": "1.0",
        "capability_id": "customer-relationship-management",
        "name": "CRM",
        "scope": "platform",
        "supported_products": ["customer-support-vehicles"],
        "subdomain_type": "supporting",
        "description": "Gestão de CRM",
        "ubiquitous_language": {"Contact": "Contato"},
        "context_map": {
            "upstream_authoritative": "customer-support-vehicles",
            "downstream_consumers": [],
        },
        "specs": [],
        "runtime_contracts": {},
    }
    product_data = {
        "version": "1.0",
        "product_id": "customer-support-vehicles",
        "name": "Dealership Support",
        "client_segment": "Automotive Dealerships",
        "description": "Atendimento para concessionárias.",
        "repositories": ["customer-support-vehicles"],
        "capabilities": ["customer-relationship-management"],
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        root_dir = Path(tmpdir)
        spec_hub_dir = root_dir / "paralax-spec-hub"
        workspace_dir = root_dir / "workspace"

        spec_hub_dir.mkdir()
        workspace_dir.mkdir()

        with open(spec_hub_dir / "manifest.yaml", "w", encoding="utf-8") as f:
            yaml.dump(manifest_content, f)

        products_dir = spec_hub_dir / "products"
        products_dir.mkdir()
        with open(products_dir / "vehicles.yaml", "w", encoding="utf-8") as f:
            yaml.dump(product_data, f)

        cap_dir = spec_hub_dir / "capabilities" / "customer-relationship-management"
        cap_dir.mkdir(parents=True)
        with open(cap_dir / "capability.yaml", "w", encoding="utf-8") as f:
            yaml.dump(cap_data, f)

        repo_dir = workspace_dir / "customer-support-vehicles"
        repo_dir.mkdir()
        (repo_dir / "agent.py").write_text(
            "class Contact:\n    pass\n", encoding="utf-8"
        )

        inspector = DomainInspector()
        report = inspector.map_all_repositories(spec_hub_dir, workspace_dir)

        assert "products" in report
        assert len(report["products"]) == 1
        p_info = report["products"][0]
        assert p_info["product_id"] == "customer-support-vehicles"
        assert p_info["client_segment"] == "Automotive Dealerships"
        assert "customer-support-vehicles" in p_info["repositories"]
        assert "customer-relationship-management" in p_info["capabilities"]


@pytest.mark.spec("REQ-CR-01")
def test_load_capability_markdown_frontmatter() -> None:
    """Business Rule: load_capability_markdown deve converter frontmatter e wikilinks em CapabilityNode."""
    content = (
        "---\n"
        "type: capability\n"
        "capability_id: spec-lifecycle\n"
        "product: harness\n"
        "status: planned\n"
        'version: "0.2.0"\n'
        "phase: 2\n"
        "drift: false\n"
        "capability_hotspot: false\n"
        "depends_on_capabilities:\n"
        '  - "[[capability-registry|Registry]]"\n'
        "code_owners:\n"
        "  - repo: eduardosan/harness-state\n"
        "    path: src/harness_state/spec/discovery.py\n"
        "    symbols:\n"
        "      - SpecDiscoveryEngine\n"
        "contracts:\n"
        '  - symbol: "harness-state:src/harness_state/spec/discovery.py::SpecDiscoveryEngine"\n'
        '    signature: "(specs_dir: Path) -> None"\n'
        "requirements:\n"
        '  - "[[REQ-LC-01]]"\n'
        "---\n\n"
        "# Spec Lifecycle\n"
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        cap_file = Path(tmpdir) / "spec-lifecycle.md"
        cap_file.write_text(content, encoding="utf-8")

        node = load_capability_markdown(cap_file)
        assert node.capability_id == "spec-lifecycle"
        assert node.product == "harness"
        assert node.phase == 2
        assert node.depends_on_capabilities == ["capability-registry"]
        assert len(node.code_owners) == 1
        assert node.code_owners[0].repo == "eduardosan/harness-state"
        assert node.code_owners[0].symbols == ["SpecDiscoveryEngine"]
        assert len(node.contracts) == 1
        assert node.requirements == ["REQ-LC-01"]


@pytest.mark.spec("REQ-CR-01")
def test_load_requirement_markdown_frontmatter() -> None:
    """Business Rule: load_requirement_markdown deve normalizar wikilinks em RequirementSpec."""
    content = (
        "---\n"
        "type: requirement\n"
        "req_id: REQ-CR-01\n"
        'capability: "[[capability-registry]]"\n'
        "phase: 1\n"
        "status: planned\n"
        "contracts:\n"
        '  - "harness-state:src/harness_state/capabilities.py::load_capability_markdown"\n'
        "test_refs:\n"
        '  - "harness-state:tests/unit/test_capabilities.py::test_load_capability_markdown_frontmatter"\n'
        'last_change: "[[CHG-001-target-architecture-v2]]"\n'
        "---\n\n"
        "# REQ-CR-01\n"
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        req_file = Path(tmpdir) / "REQ-CR-01.md"
        req_file.write_text(content, encoding="utf-8")

        req = load_requirement_markdown(req_file)
        assert req.req_id == "REQ-CR-01"
        assert req.capability == "capability-registry"
        assert req.last_change == "CHG-001-target-architecture-v2"
        assert len(req.test_refs) == 1


@pytest.mark.spec("REQ-CR-01")
def test_audit_capability_supports_repo_keyed_context_map() -> None:
    """Business Rule: audit_capability deve inspecionar repositórios quando context_map usa nomes de repo como chaves."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ws_root = Path(tmpdir)
        repo_dir = ws_root / "repo-core"
        repo_dir.mkdir()
        (repo_dir / "service.py").write_text(
            'class SpecRegistry:\n    """Registry principal."""\n\n    def lookup(self) -> str:\n        return "ok"\n',
            encoding="utf-8",
        )
        cap = BusinessCapability(
            capability_id="capability-registry",
            name="Capability Registry",
            ubiquitous_language={"SpecRegistry": "Registro central de specs."},
            context_map={"repo-core": "Motor principal de registro"},
        )
        inspector = DomainInspector()
        report = inspector.audit_capability(cap, ws_root)
        assert "SpecRegistry" in report["terms_covered"]
        assert len(report["classes"]) == 1
        assert report["classes"][0]["name"] == "SpecRegistry"

        out_path = ws_root / "capability.yaml"
        synced = inspector.sync_capability(cap, ws_root, out_path)
        assert synced.runtime_contracts.get("classes") == [
            {"name": "SpecRegistry", "methods": ["lookup"]}
        ]


@pytest.mark.spec("REQ-CR-01")
def test_update_spec_status_matches_spec_id_and_id() -> None:
    """Business Rule: update_spec_status deve atualizar entradas identificadas por spec_id ou por id legado."""
    cap_data = {
        "version": "1.0",
        "capability_id": "agent-workflow-platform",
        "name": "Plataforma",
        "specs": [
            {"spec_id": "SPEC-012", "title": "Tag Gate", "status": "APPROVED"},
            {"id": "SPEC-002", "title": "Legado", "status": "IN_PROGRESS"},
        ],
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        hub_dir = Path(tmpdir)
        cap_dir = hub_dir / "capabilities" / "agent-workflow-platform"
        cap_dir.mkdir(parents=True)
        cap_file = cap_dir / "capability.yaml"
        cap_file.write_text(yaml.safe_dump(cap_data, sort_keys=False), encoding="utf-8")

        inspector = DomainInspector()
        assert inspector.update_spec_status(hub_dir, "SPEC-012", "MERGED") is True
        assert inspector.update_spec_status(hub_dir, "SPEC-002", "MERGED") is True
        assert inspector.update_spec_status(hub_dir, "SPEC-999", "MERGED") is False

        reloaded = load_business_capability(cap_file)
        assert reloaded.specs[0]["status"] == "MERGED"
        assert reloaded.specs[1]["status"] == "MERGED"


@pytest.mark.spec("REQ-CR-02")
def test_resolve_code_owner_by_repo_path_and_symbol() -> None:
    """Business Rule: resolve_code_owner deve resolver capabilities por nome curto/slug, arquivo, diretório e símbolo."""
    caps = [
        CapabilityNode(
            capability_id="capability-registry",
            code_owners=[
                CodeOwnerRef(
                    repo="eduardosan/harness-state",
                    path="src/harness_state/capabilities.py",
                    symbols=["DomainInspector", "build_catalog"],
                )
            ],
        ),
        CapabilityNode(
            capability_id="agent-runtime",
            code_owners=[
                CodeOwnerRef(
                    repo="eduardosan/harness-state",
                    path="src/harness_state/catalog/languages/",
                    symbols=[],
                )
            ],
        ),
    ]
    exact = resolve_code_owner(
        caps, "harness-state", "src/harness_state/capabilities.py", "build_catalog"
    )
    assert [c.capability_id for c in exact] == ["capability-registry"]

    mismatch_symbol = resolve_code_owner(
        caps, "eduardosan/harness-state", "src/harness_state/capabilities.py", "Other"
    )
    assert mismatch_symbol == []

    dir_match = resolve_code_owner(
        caps, "harness-state", "src/harness_state/catalog/languages/python/rules.md"
    )
    assert [c.capability_id for c in dir_match] == ["agent-runtime"]


@pytest.mark.spec("REQ-CR-02")
def test_build_catalog_emits_capability_and_repo_dags() -> None:
    """Business Rule: build_catalog deve gerar catalog.yaml com capability_dag, repo_dag e contagens determinísticas."""
    with tempfile.TemporaryDirectory() as tmpdir:
        hub_dir = Path(tmpdir)
        manifest = {
            "version": "1.0",
            "project": "harness",
            "repositories": [
                {"name": "repo-core", "repo": "org/repo-core", "role": "lib", "language": "python", "depends_on": []},
                {"name": "repo-app", "repo": "org/repo-app", "role": "app", "language": "python", "depends_on": ["repo-core"]},
            ],
        }
        (hub_dir / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

        cap_a = hub_dir / "capabilities" / "cap-a"
        cap_a.mkdir(parents=True)
        (cap_a / "cap-a.md").write_text(
            "---\ntype: capability\ncapability_id: cap-a\nphase: 1\nstatus: active\ndepends_on_capabilities: []\nrequirements:\n  - \"[[REQ-A-01]]\"\n---\n# Cap A\n",
            encoding="utf-8",
        )
        (cap_a / "REQ-A-01.md").write_text(
            "---\ntype: requirement\nreq_id: REQ-A-01\ncapability: \"[[cap-a]]\"\nphase: 1\nstatus: verified\ntest_refs:\n  - \"repo-core:tests/test_a.py::test_ok\"\n---\n# REQ-A-01\n",
            encoding="utf-8",
        )

        cap_b = hub_dir / "capabilities" / "cap-b"
        cap_b.mkdir(parents=True)
        (cap_b / "cap-b.md").write_text(
            "---\ntype: capability\ncapability_id: cap-b\nphase: 2\nstatus: planned\ndepends_on_capabilities:\n  - \"[[cap-a]]\"\nrequirements: []\n---\n# Cap B\n",
            encoding="utf-8",
        )

        catalog = build_catalog(hub_dir, write_file=True)
        catalog_path = hub_dir / "catalog.yaml"
        assert catalog_path.is_file()
        assert catalog["capability_dag"] == {"cap-a": [], "cap-b": ["cap-a"]}
        assert catalog["repo_dag"] == {"repo-core": [], "repo-app": ["repo-core"]}
        cap_a_entry = next(c for c in catalog["capabilities"] if c["capability_id"] == "cap-a")
        assert cap_a_entry["requirements_count"] == 1
        assert cap_a_entry["test_refs_count"] == 1


@pytest.mark.spec("REQ-CR-02")
def test_generate_obsidian_base_valid_yaml() -> None:
    """Business Rule: generate_obsidian_base deve gerar Dashboard.base YAML válido com prefixo note. e fórmulas definidas."""
    with tempfile.TemporaryDirectory() as tmpdir:
        hub_dir = Path(tmpdir)
        out_path = generate_obsidian_base(hub_dir)
        assert out_path == hub_dir / "Dashboard.base"
        assert out_path.is_file()

        data = yaml.safe_load(out_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        formulas = data.get("formulas", {})
        assert "health_badge" in formulas
        assert "hotspot_badge" in formulas
        assert "coverage_badge" in formulas
        for prop_key in data.get("properties", {}):
            assert prop_key.startswith(("note.", "formula."))
        view_names = [v["name"] for v in data.get("views", [])]
        assert "Business Capabilities" in view_names
        assert "Requirements (REQ-IDs)" in view_names
        assert "Active Changes & Bugs" in view_names


def test_sync_capability_preserves_existing_runtime_contracts_when_no_classes_extracted(
    tmp_path: Path,
) -> None:
    """Business Rule: sync_capability preserva runtime_contracts quando nenhuma classe é extraída pela AST.

    Em ambientes como o CI do Spec Hub onde os repositórios spokes não estão clonados
    localmente, `audit_capability` retorna zero classes; `sync_capability` não deve
    sobrescrever nem apagar contratos de runtime previamente catalogados.
    """
    existing_contracts = {
        "harness_state.spec.discovery": {
            "SpecDiscoveryEngine": {
                "discover_related_specs": "(query: str) -> list[SpecMatch]"
            }
        }
    }
    cap = BusinessCapability(
        version="1.0",
        capability_id="agent-workflow-platform",
        name="Plataforma de Governança",
        subdomain_type="core",
        description="Governança SDD",
        ubiquitous_language={"Spec Hub": "Repositório SSOT"},
        context_map={"harness-state": "Pacote canônico"},
        specs=[],
        runtime_contracts=existing_contracts,
    )
    cap_file = tmp_path / "capabilities" / "agent-workflow-platform" / "capability.yaml"
    save_business_capability(cap, cap_file)

    inspector = DomainInspector()
    synced = inspector.sync_capability(cap, tmp_path, cap_file)

    assert synced.runtime_contracts == existing_contracts
    reloaded = load_business_capability(cap_file)
    assert reloaded.runtime_contracts == existing_contracts


@pytest.mark.spec("REQ-AR-05")
def test_wave3_facades_preserve_reexports_and_contract_definitions() -> None:
    """Business Rule: Fachadas da Onda 3 (judge, spec.fanout, modularity_graph, capabilities) preservam re-exports e contratos AST."""
    for name in judge_local.__all__:
        if name == "evaluate_local_diff":
            continue
        assert getattr(judge, name) is getattr(judge_local, name)

    for source_mod in (fanout_merge, fanout_filter, fanout_reconcile, fanout_slices):
        for name in source_mod.__all__:
            assert getattr(fanout, name) is getattr(source_mod, name)

    for source_mod in (modularity_types, modularity_metrics, modularity_ast):
        for name in source_mod.__all__:
            assert getattr(modularity_graph, name) is getattr(source_mod, name)

    for source_mod in (capability_manifest, capability_inspector):
        for name in source_mod.__all__:
            assert getattr(capabilities, name) is getattr(source_mod, name)

    expected_defs = {
        judge: {"evaluate_requirement_diff", "evaluate_language_diff"},
        modularity_graph: {"GraphExtractor", "TreeSitterGraphExtractor"},
        capabilities: {
            "load_capability_markdown",
            "build_catalog",
            "generate_obsidian_base",
        },
    }
    for facade_mod, required in expected_defs.items():
        tree = ast.parse(Path(facade_mod.__file__ or "").read_text(encoding="utf-8"))
        defined = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        assert required.issubset(defined)
