"""High-reasoning (Pro-tier) Care Plan Coordinator synthesizing multi-constraint plans."""

from __future__ import annotations

from google.adk.agents.llm_agent import LlmAgent

from aidbridge.prompts import CARE_PLAN_COORDINATOR_INSTRUCTION


def build_care_plan_coordinator_agent(*, model: str) -> LlmAgent:
    """Create the Pro/frontier-reasoning Care Plan Coordinator LlmAgent."""
    return LlmAgent(
        name="care_plan_coordinator_agent",
        model=model,
        description=(
            "Synthesizes complex multi-constraint Riverbend County care plans across "
            "shelters, food pantries, clinics, transit routes, and voucher policies, "
            "performing a mandatory constitutional self-eval check."
        ),
        instruction=CARE_PLAN_COORDINATOR_INSTRUCTION,
        output_key="care_plan",
    )
