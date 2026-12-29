# Spec: Global Specification Governance Guidelines (SDD)

## Objective
This document defines the absolute architecture, technical feasibility, and governance rules for every technical specification (`SPEC-XXX`) created, planned, refined, or approved in the federated ecosystem. Violating these rules blocks or rejects the Specification Gate.

## 1. Technical Feasibility and SDK Compatibility (Mandatory)
- **No Hallucinated Feature Parity:** Never assume real-time APIs (such as Gemini Live API / Google ADK Live) share identical capabilities or interfaces with synchronous or REST APIs (e.g., arbitrary tool calling, structured file uploads, strict JSON schemas).
- **Mandatory Feasibility Section (3.1):** Any specification proposing new contracts or depending on external SDKs/real-time APIs MUST include subsection `3.1. Technical Feasibility and External SDK / API Compatibility`.
- **Explicit Limitation Disclosure:** The spec must list:
  1. Minimum library versions in `pyproject.toml` or module manifest.
  2. Method signatures and transport mode (REST, gRPC, bidirectional WebSocket).
  3. Protocol limitations and known provider constraints (codecs, reconnection, context limits).
  4. Architectural fallback plan if the external API cannot satisfy runtime requirements.

## 2. Spike Protocol (Wave 0)
- **Technical Uncertainty = Spike First:** Whenever a feature depends on a beta, experimental, or unvalidated external library, the spec MUST start with a Spike task (`wave: 0`, `role: spike`).
- **Executable Proof of Concept:** The Spike must produce a minimal script or feasibility test in `tests/` proving the SDK supports the operation before subsequent waves implement business logic.

## 3. Prompt Governance (SPEC-PROMPT-01)
- **Prompt Declaration for AI Agents:** Whenever a target repository is an AI agent (`role: ai-agent`) or the spec modifies `prompts.py`, all affected prompts MUST be declared in YAML frontmatter and documented in Section 3.5 in strict English.
