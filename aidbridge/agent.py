"""ADK application entry point assembling AidBridge's multi-agent pipeline, plugins, and compaction.

Compatible with `adk run aidbridge`, `adk web`, and `adk eval`.

Architecture:
    SequentialAgent ("aidbridge_relief_pipeline")
      1. intake_triage_agent          [Fast/Flash tier]
      2. parallel_resource_search     [ParallelAgent — Fast/Flash tier]
         ├── shelter_search_agent     -> search_emergency_shelters
         ├── food_pantry_search_agent -> check_food_pantry_inventory
         └── clinic_search_agent      -> find_community_clinics
      3. care_plan_coordinator_agent  [Pro / Frontier Reasoning tier]
      4. action_execution_agent       [Fast/Flash tier — HITL ToolConfirmation]
         ├── reserve_shelter_beds
         └── issue_emergency_supply_voucher
"""

from __future__ import annotations

from typing import Optional

from google.adk.agents.sequential_agent import SequentialAgent
from google.adk.apps.app import App, ResumabilityConfig
from google.adk.runners import Runner

from aidbridge.agents import (
    build_action_agent,
    build_care_plan_coordinator_agent,
    build_intake_triage_agent,
    build_parallel_resource_search_agent,
)
from aidbridge.config import AidBridgeSettings, get_settings
from aidbridge.memory import (
    AsyncMemoryConsolidator,
    build_compaction_config,
    create_session_service,
)
from aidbridge.observability import configure_json_logging, configure_tracing
from aidbridge.plugins import (
    AidBridgeGuardrailsPlugin,
    IntentOutcomeObservabilityPlugin,
)


def build_root_agent(settings: Optional[AidBridgeSettings] = None) -> SequentialAgent:
    """Build AidBridge's multi-agent root SequentialAgent with strategic model routing."""
    cfg = settings or get_settings()

    intake_triage = build_intake_triage_agent(model=cfg.fast_model)
    parallel_search = build_parallel_resource_search_agent(model=cfg.fast_model)
    care_plan_coordinator = build_care_plan_coordinator_agent(model=cfg.reasoning_model)
    action_agent = build_action_agent(model=cfg.fast_model)

    return SequentialAgent(
        name="aidbridge_relief_pipeline",
        description=(
            "Riverbend County Community Relief & Resource Navigator: Intake Triage -> "
            "Parallel Resource Search (Shelter/Pantry/Clinic) -> Care Plan Synthesis -> "
            "HITL-Gated Relief Actions."
        ),
        sub_agents=[
            intake_triage,
            parallel_search,
            care_plan_coordinator,
            action_agent,
        ],
    )


def build_app(
    settings: Optional[AidBridgeSettings] = None,
    *,
    consolidator: Optional[AsyncMemoryConsolidator] = None,
    use_llm_compaction: bool = True,
    persist_audit_to_db: bool = True,
) -> App:
    """Assemble the complete ADK `App` with guardrails, observability, compaction, and resumability."""
    cfg = settings or get_settings()
    configure_json_logging(level=cfg.log_level)
    configure_tracing(
        service_name=f"{cfg.app_name}-agent",
        exporter_mode=cfg.otel_exporter,
        otlp_endpoint=cfg.otel_otlp_endpoint,
    )

    guardrails_plugin = AidBridgeGuardrailsPlugin()
    observability_plugin = IntentOutcomeObservabilityPlugin(
        consolidator=consolidator,
        enable_async_memory=cfg.enable_async_memory_consolidation,
        persist_audit_to_db=persist_audit_to_db,
    )

    return App(
        name=cfg.app_name,
        root_agent=build_root_agent(cfg),
        plugins=[guardrails_plugin, observability_plugin],
        events_compaction_config=build_compaction_config(
            cfg, use_llm=use_llm_compaction
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )


def build_runner(
    settings: Optional[AidBridgeSettings] = None,
    *,
    app_instance: Optional[App] = None,
) -> Runner:
    """Create an ADK `Runner` backed by AidBridge's persistent SQLite session service."""
    cfg = settings or get_settings()
    cfg.hydrate_api_credentials()
    target_app = app_instance or build_app(cfg)
    session_service = create_session_service(cfg)
    return Runner(
        app=target_app,
        session_service=session_service,
        auto_create_session=True,
    )


# Default ADK CLI discovery exports (`adk run aidbridge` / `adk web`)
app: App = build_app()
root_agent: SequentialAgent = app.root_agent  # type: ignore[assignment]
