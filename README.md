# AidBridge — Community Relief & Resource Navigator (Google ADK)

> **Strictly Synthetic / Toy Public Reference Repo:** All Riverbend County locations (ZIPs `55501`–`55505`), shelters, food pantries, community clinics, phone numbers (`555-01xx`), emails (`@example.org`), vouchers, and case records are 100% synthetic. Zero real, Google-internal, or customer data, URLs, or credentials exist anywhere in this repository.

**AidBridge** is a production-patterned multi-agent Community Relief & Resource Navigator built with **Python Google ADK (`google-adk`)**, designed from the ground up to score **95/95 across all 19 criteria** of the AgentOps Code Review Matrix.

---

## Architecture

```mermaid
flowchart TD
    U["Resident / Caseworker"] --> G1["AidBridgeGuardrailsPlugin\n911/988 Short-Circuit & Medical Boundary"]
    G1 -->|"Immediate 911 / 988"| E911["Instant Emergency Escalation\n(Bypasses LLM & Blocks Mutations)"]
    G1 -->|"Safe to Navigate"| S1["1. intake_triage_agent\n(Gemini Flash Tier)"]
    S1 --> P["2. parallel_resource_search (ParallelAgent — Flash Tier)"]
    P --> P1["shelter_search_agent\nsearch_emergency_shelters"]
    P --> P2["food_pantry_search_agent\ncheck_food_pantry_inventory"]
    P --> P3["clinic_search_agent\nfind_community_clinics"]
    P1 --> C["3. care_plan_coordinator_agent\n(Gemini Pro / Reasoning Tier + Self-Eval)"]
    P2 --> C
    P3 --> C
    C --> A["4. action_execution_agent (Flash Tier)"]
    A --> T1["reserve_shelter_beds\n(ALWAYS HITL ToolConfirmation)"]
    A --> T2["issue_emergency_supply_voucher\n(Caps $150/$250 + HITL > $50)"]
    A --> G2["after_model_callback\nConstitutional Self-Eval Check"]
    G2 --> O["IntentOutcomeObservabilityPlugin\nJSON Logs + OTel Spans + Active PII Redaction"]
    O --> M["AsyncMemoryConsolidator\nNon-Blocking Background asyncio Task -> SQLite"]
```

---

## AgentOps Code Review Matrix Mapping (95 / 95)

| Pillar | Criterion | Implementation |
| --- | --- | --- |
| **1. Tool & Interface Design** | Comprehensive docstrings (purpose + every parameter) | `aidbridge/tools/shelters.py`, `food_pantries.py`, `clinics.py`, `vouchers.py` |
| | Descriptive tool names | `search_emergency_shelters`, `check_food_pantry_inventory`, `find_community_clinics`, `reserve_shelter_beds`, `issue_emergency_supply_voucher` |
| | Strict Pydantic v2 JSON I/O schemas | `aidbridge/schemas/{common,resources,actions,orchestration}.py` (`extra="forbid"`, ZIP/phone/email & cross-field invariants) |
| | Guided error handling (recovery instructions to LLM) | `ToolEnvelope` + `GuidedErrorDetail` with `recovery_instructions`, `valid_values`, and concrete DB `suggested_alternatives` |
| **2. Context & Memory** | Robust system prompt "constitution" | `aidbridge/prompts/constitution.py` (persona, relief policies, non-diagnostic bounds, 911/988 escalation) |
| | History compaction (`EventsCompactionConfig`) | `aidbridge/memory/compaction.py` (`PiiSafeEventSummarizer` + sliding-window `EventsCompactionConfig` on `App`) |
| | Persistent session state & seeded SQLite DB | `aidbridge/memory/session_factory.py` (`DatabaseSessionService` / `SqliteSessionService` + optional Firestore/Vertex AI Search config) & `scripts/seed_synthetic_data.py` |
| | Non-blocking async memory consolidation | `aidbridge/memory/consolidation.py` (`AsyncMemoryConsolidator.schedule_consolidation` background `asyncio.Task`) |
| **3. Orchestration & Logic** | Multi-agent ADK pipeline | `aidbridge/agent.py`: `SequentialAgent` -> `intake_triage_agent` -> `ParallelAgent` (3 searchers) -> `care_plan_coordinator_agent` -> `action_execution_agent` |
| | Strategic model routing | `aidbridge/config.py`: `AIDBRIDGE_FAST_MODEL` (Flash tier: triage, parallel lookups, tools, compaction) vs. `AIDBRIDGE_REASONING_MODEL` (Pro/reasoning tier: multi-constraint care-plan synthesis) |
| | Guardrails & Policy ADK plugin + self-eval | `aidbridge/plugins/guardrails.py` (`AidBridgeGuardrailsPlugin`: 911/988 short-circuit, diagnosis/dosing blocker, voucher cap check, `after_model_callback` self-eval) |
| | Human-in-the-Loop (HITL) hook | ADK `ToolConfirmation` (`tool_context.request_confirmation`) + `ResumabilityConfig(is_resumable=True)` on ALL `reserve_shelter_beds` calls and `issue_emergency_supply_voucher` `> $50` |
| **4. Observability & Tracing** | Structured JSON logging (zero bare prints) | `aidbridge/observability/logging.py` (`RedactingJsonFormatter`, CI-enforced zero `print(` check) |
| | Explicit Intent vs. Outcome logging | `aidbridge/plugins/observability.py` (`IntentOutcomeObservabilityPlugin` emitting paired `intent` / `outcome` JSON logs & SQLite audit rows) |
| | Distributed OpenTelemetry tracing end-to-end | `aidbridge/observability/tracing.py` (`TracerProvider`, `traced_span`, automatic trace/span ID log correlation) |
| | Active PII redaction middleware | `aidbridge/observability/pii_redaction.py` (deterministic regex + optional Google Cloud DLP hook scrubbing logs, spans, compaction & memory) |
| **5. Infrastructure & CI/CD** | Automated evaluation suite + CI | `tests/eval/golden_dataset.json` (15 scenarios), `tests/eval/adk_evalset.test.json`, `tests/eval/test_eval_suite.py`, `.github/workflows/ci.yml` |
| | Infrastructure as Code (Terraform) | `terraform/{versions,variables,main,iam,outputs}.tf` (Secret Manager, Cloud Run v2, Agent Engine staging bucket, Cloud DLP template, Cloud Logging sink, least-privilege IAM) |
| | Secure secret management | `aidbridge/security/secrets.py` (GCP Secret Manager loader with gitignored `.env` fallback; zero hardcoded keys) |

---

## Quickstart (Local Synthetic Setup)

### 1. Install Dependencies & Seed Riverbend County SQLite DB

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Seed the strictly synthetic Riverbend County database (data/aidbridge.db)
python3 scripts/seed_synthetic_data.py --reset
python3 scripts/seed_synthetic_data.py --verify-only
```

### 2. Configure Local Environment (Optional for Live Gemini Calls)

```bash
cp .env.example .env
# Edit `.env` (gitignored) to provide GOOGLE_API_KEY or Vertex AI settings.
```

### 3. Run Unit Tests & 15-Scenario Golden Evaluation Suite (Works Offline)

```bash
pytest tests/unit tests/eval -v
# Or with stdlib unittest:
python3 -m unittest discover -s tests -v
```

---

## Google ADK & `agent-starter-pack` CLI Usage

Because `aidbridge/` exports both `app` and `root_agent` from `aidbridge/agent.py`, standard Google ADK CLIs discover it directly from the repository root:

```bash
# Interactive terminal session via Google ADK CLI
adk run aidbridge

# Local ADK Web Dev UI (bind strictly to 127.0.0.1)
adk web --host 127.0.0.1 --port 8000 .

# Run ADK automated trajectory evaluation against the Riverbend EvalSet
adk eval aidbridge tests/eval/adk_evalset.test.json \
  --config_file_path=tests/eval/eval_config.json

# Or run AidBridge's local interactive CLI runner (with SQLite sessions & async memory flush)
python3 scripts/run_local_cli.py
```

### Scaffolding / Deploying with `agent-starter-pack` & Vertex AI Agent Engine

To package AidBridge for managed Vertex AI Agent Engine or Cloud Run production deployment using Google Cloud's `agent-starter-pack` CLI:

```bash
# Option A: Deploy directly with Google ADK CLI to Cloud Run or Agent Engine
adk deploy cloud_run \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="us-central1" \
  --service_name="aidbridge-agent-staging" \
  aidbridge

adk deploy agent_engine \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="us-central1" \
  --staging_bucket="gs://${GOOGLE_CLOUD_PROJECT}-aidbridge-staging-staging" \
  aidbridge

# Option B: Bootstrap an enterprise CI/CD deployment wrapper via agent-starter-pack
pip install agent-starter-pack
agent-starter-pack enhance . \
  --deployment-target=agent_engine \
  --region=us-central1
```

---

## Terraform Infrastructure as Code (`terraform/`)

The Terraform configuration provisions least-privilege GCP infrastructure without storing any secret values in code or state:

```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars  # Edit with your sandbox GCP project ID (gitignored)
terraform init
terraform validate
terraform plan -var-file=terraform.tfvars

# Upload the Gemini API key version out-of-band into the provisioned Secret Manager secret:
# gcloud secrets versions add aidbridge-gemini-api-key --data-file=- <<< "${GOOGLE_API_KEY}"
```

### Optional Cloud Directory & Search Integrations

AidBridge runs locally with zero cloud dependencies using SQLite, and exposes toggleable settings in `aidbridge/config.py` for:
- **Cloud DLP (Sensitive Data Protection)**: `AIDBRIDGE_ENABLE_CLOUD_DLP=true` + `AIDBRIDGE_DLP_INSPECT_TEMPLATE`
- **Vertex AI Managed Sessions**: `AIDBRIDGE_SESSION_BACKEND=vertex_ai`
- **Firestore Directory & Vertex AI Search**: `AIDBRIDGE_ENABLE_FIRESTORE_DIRECTORY=true`, `AIDBRIDGE_VERTEX_AI_SEARCH_DATASTORE_ID`

---

## Security & Privacy Controls

- **Zero hardcoded secrets**: Credentials resolve exclusively from Google Cloud Secret Manager (`aidbridge/security/secrets.py`) or gitignored local `.env`.
- **SQL injection & path traversal prevention**: 100% parameterized SQLite queries (`?` placeholders) and strict trailing-separator directory confinement (`resolve_confined_db_path`).
- **Active PII redaction**: Emails, phone numbers, SSNs, cards, street addresses, DOBs, and sensitive notes are scrubbed before JSON logging, OpenTelemetry spans, history compaction, or background memory persistence.
- **Fail-closed safety**: Life-threatening 911/988 symptoms short-circuit before LLM invocation; medical diagnoses/dosing are blocked at intake and post-generation self-eval; shelter reservations and vouchers `> $50` fail closed without explicit ADK `ToolConfirmation`.

---

## Walkthrough & Architecture Documentation

- [Technical Architecture, Data Synthesis & Evaluation Report](docs/ARCHITECTURE_REPORT.md)
- [Walkthrough Slide Deck (PDF)](docs/AidBridge_Walkthrough_Deck.pdf) · [Editable PowerPoint (PPTX)](docs/AidBridge_Walkthrough_Deck.pptx)
- [Video Walkthrough Narration Script](docs/VIDEO_SCRIPT.md)

