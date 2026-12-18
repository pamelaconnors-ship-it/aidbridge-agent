"""Flash-tier Intake Triage Agent extracting PII-free constraints and safety triggers."""

from __future__ import annotations

from google.adk.agents.llm_agent import LlmAgent

from aidbridge.prompts import INTAKE_TRIAGE_INSTRUCTION


def build_intake_triage_agent(*, model: str) -> LlmAgent:
    """Create the fast-tier Intake Triage LlmAgent."""
    return LlmAgent(
        name="intake_triage_agent",
        model=model,
        description=(
            "Rapidly classifies urgency, 911/medical boundaries, Riverbend ZIP, "
            "accessibility, dietary, pet, and clinical needs into a PII-free triage profile."
        ),
        instruction=INTAKE_TRIAGE_INSTRUCTION,
        output_key="triage_profile",
    )
