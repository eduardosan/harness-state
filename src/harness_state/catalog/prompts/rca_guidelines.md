# Normative Root Cause Analysis (RCA) Guidelines and Error Masking Prohibition

> **Status:** Normative / Mandatory  
> **Scope:** Isolated `RCA_INVESTIGATOR` role, test suites, bug fixes, and ecosystem evaluations.

---

## 1. Fundamental Rule: Error Masking Prohibition

- LLMs often try to suppress errors instead of resolving them. **This behavior is unacceptable and strictly prohibited.**
- **If an exception or failure occurred, there is a behavioral or environmental deviation that must be diagnosed and fixed at its root cause.**
- It is **strictly forbidden** to add `try...except` wrappers, silent suppressions (`except: pass`), `|| true`, `|| echo ""`, or artificial test mocks solely to bypass an error or make a pipeline pass.
- Treating the exception as the priority instead of the root cause is a **severe architectural compliance failure**.

---

## 2. The 4 Canonical Investigation Steps

### Step 1: Sporadicity Triage vs. Root Cause
- Before any fix, analyze whether the error is:
  - **Sporadic and transient:** No deterministic cause and demonstrably no chance of recurring.
  - **Structural or environmental failure:** Any probability of recurring at any lifecycle stage.
- **Directive:** If the error is repeatable, conducting **RCA IS MANDATORY**.

### Step 2: Mandatory Ishikawa Diagram (Fishbone)
Document and analyze the 6 fundamental categories:
- **Method:** Process, CI/CD pipeline, call contracts.
- **Machine/Environment:** Host, OS, containers, runners, installed system binaries (`gcloud`, `uv`, `git`, etc.), `PATH`, and environment variables.
- **People/Agent:** Prior AI model decisions, prompts, and assumptions.
- **Material/Dependencies:** Libraries, system packages, runtime versions.
- **Measurement/Tests:** Harness sensors, test assertions, and TDD reproduction.
- **Environment:** Differences between local and cloud/self-hosted environments.

### Step 3: Self-Judgment with the 5 Whys
Before committing or proposing any change, answer the 5 Whys:
- **Why 1:** Why did the error/failure happen immediately?
- **Why 2:** Why did this failure manifest in this way?
- **Why 3:** Why was the expected condition or dependency absent?
- **Why 4:** Why did the processes or infrastructure allow this absence?
- **Why 5:** Why was the fundamental root cause not prevented at the source?

### Step 4: Mandatory Escape Classification (`escape_stage`)
Classify exactly **where the prevention barrier failed** to feed `harness learn synthesize`:

| `escape_stage` | Barrier That Failed | Target Structural Evolution |
|---|---|---|
| `spec_gap` | Living Capability Spec omitted or ambiguous | Refine `REQ-*.md` (Type B) + new Gherkin scenario. |
| `test_gap` | Missing edge-case or contract coverage | Regression test `@pytest.mark.spec` + `@pytest.mark.bug`. |
| `sensor_gap` | Statically detectable anti-pattern missed | New deterministic rule in `ast_sensor.py` / `drift_sensor.py` / linter. |
| `language_pack_gap` | Recurring idiomatic language/framework mistake | New *Anti-pattern → Idiomatic form* pair in `deep_specs/` + signal in `spec_router.py`. |
| `role_prompt_gap` | Behavioral drift of a multi-agent role | Surgical adjustment in `runtimes/roles.py` (within token budget on Ollama fallback). |
| `infra_env_gap` | Environment, runner, dependency, or CI failure | Deploy/infra fix in flywheel/Ansible (never masked in `src/`). |

**Evaluation Criterion:**
Fixes that only address the first level (e.g., catching an exception, silencing an error, or mocking real system dependencies) are **AUTOMATICALLY REJECTED**. The fix must eliminate the structural root cause.
