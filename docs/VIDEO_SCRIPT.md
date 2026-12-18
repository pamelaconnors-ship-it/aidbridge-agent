# AidBridge — Video Walkthrough Script (5–6 Minutes)

**Format:** Screen-share + voiceover (or picture-in-picture) walking through the AidBridge repository  
**Target Pace:** ~130–145 words per minute (~5.5 minutes total)  
**Audience:** Engineering reviewers, AgentOps assessors, and technical stakeholders  
**Quick Prep Before Recording:**
1. Open VS Code / IDE on `aidbridge-agent` with `README.md` (Mermaid preview) and key files open in tabs.
2. Run `python3 scripts/seed_synthetic_data.py --reset` once so `data/aidbridge.db` is fresh.
3. Have a clean terminal ready at the bottom of the screen for the 911 short-circuit CLI demo and test run.

---

## Segment 0: Hook & Context (0:00 – 0:40)

**[ON SCREEN]** Show `README.md` rendered with the Mermaid architecture diagram at the top.

> **NARRATION:**  
> "Hi everyone! Today I'm walking you through **AidBridge**—a multi-agent Community Relief and Resource Navigator I built with **Python Google ADK**.
>
> First, a quick note on data: everything here is 100% synthetic. It's built around a fictional **Riverbend County**, using fake ZIP codes `55501` through `55505`, reserved `555-01xx` phone numbers, and `@example.org` emails—zero real or sensitive data anywhere.
>
> The goal wasn't just to build a chatbot that answers questions, but to engineer a production-grade agent system designed to hit **95 out of 95** across all five pillars of the **AgentOps Code Review Matrix**: Tool & Interface Design, Context & Memory, Orchestration & Logic, Observability & Tracing, and Infrastructure & CI/CD. Let's walk through each pillar in the code."

---

## Segment 1: Tool & Interface Design (0:40 – 1:40)

**[ON SCREEN]** Open `aidbridge/schemas/common.py` (scroll past `ContactInfo` and `ToolEnvelope` / `GuidedErrorDetail`), then briefly flash `aidbridge/tools/shelters.py` (`search_emergency_shelters` docstring and error handler).

> **NARRATION:**  
> "Starting with **Pillar 1: Tool and Interface Design**.
>
> Models only perform as reliably as the tool interfaces you give them. In AidBridge, I exposed five descriptive, single-purpose tools: `search_emergency_shelters`, `check_food_pantry_inventory`, `find_community_clinics`, `reserve_shelter_beds`, and `issue_emergency_supply_voucher`.
>
> Every tool has a comprehensive Google-style docstring explaining not just its purpose, but every single parameter, allow-listed enum value, and policy constraint—so the LLM gets crystal-clear function declarations.
>
> Under the hood, every input and output is validated through strict **Pydantic v2** schemas with `extra="forbid"` and domain invariants—for example, a shelter can never report more available beds than total beds, and phone numbers and ZIP codes must strictly match Riverbend County's synthetic ranges.
>
> Most importantly, tools **never crash** with raw tracebacks or leak SQL errors. Instead, every tool returns a uniform `ToolEnvelope`. If a resident enters an out-of-county ZIP like `90210` or tries to book a full shelter like `SHL-002`, the tool returns a structured `GuidedErrorDetail` containing exact `valid_values`, concrete alternative shelter IDs from the database, and step-by-step `recovery_instructions` telling the LLM how to recover gracefully."

---

## Segment 2: Context & Memory (1:40 – 2:35)

**[ON SCREEN]** Open `aidbridge/prompts/constitution.py`, then flash `aidbridge/memory/compaction.py` (`PiiSafeEventSummarizer` & `build_compaction_config`), `aidbridge/memory/session_factory.py`, and `aidbridge/memory/consolidation.py` (`AsyncMemoryConsolidator.schedule_consolidation`).

> **NARRATION:**  
> "Next is **Pillar 2: Context and Memory**.
>
> At the foundation is our system prompt **constitution** in `prompts/constitution.py`. It defines AidBridge's calm, trauma-informed persona, strict relief policy caps, non-diagnostic medical boundaries, and immediate 911 and 988 escalation rules—inherited by every agent in the pipeline.
>
> For long, multi-turn conversations, we avoid context bloat using ADK's **`EventsCompactionConfig`** with sliding-window summarization—configured with a 4-invocation compaction interval and 1-turn overlap, backed by a custom `PiiSafeEventSummarizer` that scrubs PII before and after compacting history.
>
> For persistence, our session factory wires up SQLite via ADK's `DatabaseSessionService` (with automatic fallback to `SqliteSessionService` and optional toggles for Vertex AI sessions, Firestore, and Vertex AI Search), paired with our idempotent synthetic data seeder in `scripts/seed_synthetic_data.py`.
>
> Finally, long-term continuity happens without adding user-facing latency: after each turn completes, `AsyncMemoryConsolidator` spawns a **non-blocking background `asyncio` task** that extracts durable non-PII preferences—like wheelchair access, halal groceries, pet needs, and preferred language—redacts any sensitive data, and persists a `ConsolidatedMemoryRecord` to SQLite."

---

## Segment 3: Orchestration & Logic (2:35 – 3:45)

**[ON SCREEN]** Switch to `aidbridge/agent.py` (showing `SequentialAgent`, `ParallelAgent`, and `App`), then show `aidbridge/config.py` (model routing), `aidbridge/plugins/guardrails.py` (`before_run_callback` and `after_model_callback`), and `aidbridge/tools/vouchers.py` (HITL `ToolConfirmation`).

> **NARRATION:**  
> "Now let's look at **Pillar 3: Orchestration and Logic**.
>
> Rather than forcing one model to do everything sequentially, AidBridge uses an ADK multi-agent pipeline:
> 1. An **Intake Triage Agent** extracts constraints and urgency;
> 2. An ADK **`ParallelAgent`** fans out concurrently to three specialized searchers—Shelter, Food Pantry, and Community Clinic—cutting end-to-end lookup latency;
> 3. A **Care Plan Coordinator** synthesizes those parallel results across competing constraints like wheelchair access, pets, infant formula delivery, and bilingual clinics; and
> 4. An **Action Agent** handles state-mutating bookings and vouchers.
>
> Notice the **strategic model routing** in `config.py`: fast, low-cost Flash-tier Gemini (`gemini-3.5-flash-lite`) powers triage, parallel tool lookups, action execution, and compaction, while our frontier reasoning model (`gemini-4-carbon`) is reserved exclusively for complex multi-constraint care-plan synthesis.
>
> Safety is enforced structurally—not just via prompting—using `AidBridgeGuardrailsPlugin`, a native ADK `BasePlugin`. If someone reports crushing chest pain or suicidal crisis, `before_run_callback` short-circuits immediately to a 911 or 988 directive in milliseconds without even waiting on an LLM call, while blocking reservations and vouchers. We also run a post-generation **constitutional self-eval check** in `after_model_callback` that intercepts and rewrites accidental medical diagnoses or medication dosing.
>
> And for high-impact mutations, we built fail-closed **Human-in-the-Loop** gates using ADK `ToolConfirmation` and `ResumabilityConfig`. Every `reserve_shelter_beds` call—and any emergency voucher strictly over fifty dollars—pauses execution and demands explicit human approval before SQLite commits atomically inside a `BEGIN IMMEDIATE` transaction."

---

## Segment 4: Observability & Tracing (3:45 – 4:35)

**[ON SCREEN]** Show `aidbridge/observability/pii_redaction.py`, `aidbridge/observability/logging.py`, and `aidbridge/plugins/observability.py`, then run the live CLI smoke command in the terminal to show real JSON logs + `trace_id`/`span_id` output!

```bash
python3 scripts/run_local_cli.py --session-id demo-911 --prompt "I have crushing chest pain and cannot breathe!"
```

> **NARRATION:**  
> "Moving to **Pillar 4: Observability and Tracing**.
>
> There are **zero** bare `print()` calls anywhere in AidBridge—in fact, CI enforces that with an AST check. Every log line goes through `RedactingJsonFormatter`, emitting structured JSON automatically correlated with **OpenTelemetry** `trace_id` and `span_id` values across invocations, agents, tools, and background memory tasks.
>
> Inside `IntentOutcomeObservabilityPlugin`, every tool call logs an explicit **Intent vs. Outcome** pair: before execution, we record *what* the agent intends to do and its sanitized arguments; after execution, we record the actual outcome status, latency in milliseconds, and any policy or HITL flags—both in structured JSON logs and in a durable SQLite audit table.
>
> And critically, **active PII redaction** sits in front of logs, OpenTelemetry span attributes, history compaction, and memory consolidation. Our `PiiRedactor` combines deterministic regex scrubbing—catching emails, phone numbers, SSNs, cards, street addresses, DOBs, and sensitive notes—with an optional **Google Cloud DLP** Sensitive Data Protection hook for NLP-based entity de-identification.
>
> *(Run terminal command)* Here you can see the CLI running live: a 911 prompt triggers the guardrail short-circuit, emits structured JSON with correlated OpenTelemetry trace IDs, and finishes background PII-redacted memory consolidation on the exact same trace."

---

## Segment 5: Infrastructure & CI/CD (4:35 – 5:35)

**[ON SCREEN]** Show `tests/eval/golden_dataset.json`, `terraform/main.tf` & `terraform/iam.tf`, `aidbridge/security/secrets.py`, and `.github/workflows/ci.yml`, then run the full test & eval suite in the terminal!

```bash
python3 -m unittest discover -s tests -v
```

> **NARRATION:**  
> "Finally, **Pillar 5: Infrastructure and CI/CD**.
>
> Reliability requires automated evaluation. In `tests/eval/golden_dataset.json`, I built **15 golden scenarios** covering multi-constraint family routing, full-shelter recovery, out-of-stock infant formula rerouting to delivery pantries, 911 and 988 escalations, diagnosis and dosing refusals, HITL confirmation pauses, voucher caps, invalid ZIP recovery, and PII redaction—plus an ADK-native `EvalSet` ready for `adk eval`.
>
> *(Run test command)* Running the suite executes all unit tests and all 15 golden scenarios offline in under half a second—36 passing tests with zero external credentials needed.
>
> For cloud deployment, the `terraform/` directory provides full **Infrastructure as Code** for Google Cloud: provisioning a Secret Manager container with zero hardcoded secrets, a Cloud DLP inspect template, a dedicated Cloud Logging audit bucket and sink, a private GCS staging bucket for Vertex AI Agent Engine, an internal-ingress Cloud Run v2 service, and a least-privilege service account scoped to that single secret.
>
> At runtime, `SecretStore` in `security/secrets.py` resolves keys from Google Cloud Secret Manager first, with a gitignored `.env` fallback for local dev. And `.github/workflows/ci.yml` ties it all together—running Ruff linting, the AST zero-print check, synthetic database verification, unit and golden evaluations, ADK schema validation, and `terraform fmt -check` on every push and pull request.
>
> That's **AidBridge**—a strictly synthetic, fully tested Google ADK reference architecture built for production AgentOps. Thanks for watching!"

---

## Recording & Demo Cheat Sheet

| Moment | File / Terminal Command to Show |
| --- | --- |
| **Intro Diagram** | `README.md` (Mermaid flowchart) |
| **Pillar 1 (Tools & Schemas)** | `aidbridge/schemas/common.py` (`ToolEnvelope`, `GuidedErrorDetail`) · `aidbridge/tools/shelters.py` |
| **Pillar 2 (Context & Memory)** | `aidbridge/prompts/constitution.py` · `aidbridge/memory/compaction.py` · `aidbridge/memory/consolidation.py` |
| **Pillar 3 (Orchestration & HITL)** | `aidbridge/agent.py` · `aidbridge/config.py` · `aidbridge/plugins/guardrails.py` · `aidbridge/tools/vouchers.py` |
| **Pillar 4 (Observability & PII)** | `aidbridge/observability/pii_redaction.py` · `aidbridge/plugins/observability.py` · Terminal: `python3 scripts/run_local_cli.py --session-id demo-911 --prompt "I have crushing chest pain and cannot breathe!"` |
| **Pillar 5 (Eval, Terraform, CI)** | `tests/eval/golden_dataset.json` · `terraform/main.tf` · `terraform/iam.tf` · `aidbridge/security/secrets.py` · `.github/workflows/ci.yml` · Terminal: `python3 -m unittest discover -s tests -v` |
