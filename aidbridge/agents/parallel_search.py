"""ParallelAgent fanning out concurrent Shelter, Food Pantry, and Clinic lookups (Flash-tier)."""

from __future__ import annotations

from google.adk.agents.llm_agent import LlmAgent
from google.adk.agents.parallel_agent import ParallelAgent
from google.adk.tools.function_tool import FunctionTool

from aidbridge.prompts import (
    CLINIC_SEARCHER_INSTRUCTION,
    FOOD_PANTRY_SEARCHER_INSTRUCTION,
    SHELTER_SEARCHER_INSTRUCTION,
)
from aidbridge.tools import (
    check_food_pantry_inventory,
    find_community_clinics,
    search_emergency_shelters,
)


def build_parallel_resource_search_agent(*, model: str) -> ParallelAgent:
    """Create the Flash-tier ParallelAgent executing shelter, pantry, and clinic searches concurrently."""
    shelter_searcher = LlmAgent(
        name="shelter_search_agent",
        model=model,
        description="Searches Riverbend County emergency shelter availability matching household constraints.",
        instruction=SHELTER_SEARCHER_INSTRUCTION,
        tools=[FunctionTool(search_emergency_shelters)],
        output_key="shelter_search_results",
    )

    pantry_searcher = LlmAgent(
        name="food_pantry_search_agent",
        model=model,
        description="Checks live food pantry shelf inventory, dietary stock, and delivery availability.",
        instruction=FOOD_PANTRY_SEARCHER_INSTRUCTION,
        tools=[FunctionTool(check_food_pantry_inventory)],
        output_key="pantry_search_results",
    )

    clinic_searcher = LlmAgent(
        name="clinic_search_agent",
        model=model,
        description="Finds non-emergency sliding-scale community clinics in Riverbend County.",
        instruction=CLINIC_SEARCHER_INSTRUCTION,
        tools=[FunctionTool(find_community_clinics)],
        output_key="clinic_search_results",
    )

    return ParallelAgent(
        name="parallel_resource_search",
        description=(
            "Concurrently queries Riverbend County emergency shelters, food pantries, "
            "and sliding-scale community clinics using Flash-tier agents."
        ),
        sub_agents=[shelter_searcher, pantry_searcher, clinic_searcher],
    )
