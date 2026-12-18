"""Flash-tier Action Agent executing HITL-gated shelter reservations and emergency vouchers."""

from __future__ import annotations

from google.adk.agents.llm_agent import LlmAgent
from google.adk.tools.function_tool import FunctionTool

from aidbridge.prompts import ACTION_AGENT_INSTRUCTION
from aidbridge.tools import issue_emergency_supply_voucher, reserve_shelter_beds


def build_action_agent(*, model: str) -> LlmAgent:
    """Create the fast-tier Action Execution LlmAgent with HITL-gated mutating tools."""
    return LlmAgent(
        name="action_execution_agent",
        model=model,
        description=(
            "Presents the coordinated Riverbend County Care Plan and executes approved "
            "shelter reservations or emergency supply vouchers under strict HITL confirmation."
        ),
        instruction=ACTION_AGENT_INSTRUCTION,
        tools=[
            FunctionTool(reserve_shelter_beds),
            FunctionTool(issue_emergency_supply_voucher),
        ],
    )
