"""Food pantry inventory discovery tool (`check_food_pantry_inventory`) for AidBridge."""

from __future__ import annotations

from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from aidbridge.observability.tracing import get_current_span_ids, traced_span
from aidbridge.schemas import (
    COUNTY_NAME,
    VALID_RIVERBEND_ZIPS,
    CheckFoodPantryInventoryInput,
    CheckFoodPantryInventoryOutput,
    DietaryOption,
    ErrorCode,
    error_response,
    ok_response,
)
from aidbridge.tools.db import RepositoryError, get_repository


def check_food_pantry_inventory(
    zip_code: Optional[str] = None,
    dietary_needs: Optional[list[str]] = None,
    requires_infant_formula: bool = False,
    requires_delivery: bool = False,
    household_size: int = 1,
    include_low_stock: bool = True,
    max_results: int = 5,
    tool_context: Optional[ToolContext] = None,
) -> dict[str, Any]:
    """Check live synthetic shelf inventory across Riverbend County food pantries.

    Matches household dietary needs (such as halal, kosher, diabetic-friendly, or
    infant formula), delivery availability, and low-barrier access rules against
    the seeded Riverbend County SQLite inventory. Automatically returns guided
    recovery instructions if an item (like infant formula) is out of stock in the
    requested ZIP code.

    Args:
        zip_code: Optional Riverbend County ZIP code ('55501' through '55505').
            Omit or pass None to search pantries county-wide.
        dietary_needs: Optional list of dietary accommodation slugs. Allowed values:
            'halal', 'kosher', 'vegetarian', 'vegan', 'gluten_free',
            'diabetic_friendly', 'low_sodium', 'infant_formula', 'allergy_safe_nut_free'.
        requires_infant_formula: Set True to require in-stock infant formula canisters.
        requires_delivery: Set True to filter exclusively to pantries offering home delivery.
        household_size: Number of people in the household (1 to 15, default 1).
        include_low_stock: Whether to include items currently marked 'low_stock' (default True).
        max_results: Maximum pantry records to return (1 to 20, default 5).
        tool_context: ADK runtime ToolContext injected automatically (not supplied by LLM).

    Returns:
        Strict JSON dict serialized from `ToolEnvelope[CheckFoodPantryInventoryOutput]`
        with matching pantries and live inventory items, or structured `GuidedErrorDetail`
        recovery steps on validation/database errors.
    """
    del tool_context
    tool_name = "check_food_pantry_inventory"
    with traced_span(
        f"tool.{tool_name}",
        attributes={
            "aidbridge.zip_code": zip_code or "all",
            "aidbridge.requires_infant_formula": requires_infant_formula,
            "aidbridge.requires_delivery": requires_delivery,
        },
    ):
        trace_id, _ = get_current_span_ids()
        try:
            validated = CheckFoodPantryInventoryInput.model_validate(
                {
                    "zip_code": zip_code,
                    "dietary_needs": dietary_needs or [],
                    "requires_infant_formula": requires_infant_formula,
                    "requires_delivery": requires_delivery,
                    "household_size": household_size,
                    "include_low_stock": include_low_stock,
                    "max_results": max_results,
                }
            )
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            field = ".".join(str(p) for p in first.get("loc", ())) or None
            msg = first.get("msg", "Invalid pantry query parameter.")
            if field == "zip_code":
                return error_response(
                    tool_name,
                    code=ErrorCode.UNSUPPORTED_ZIP_CODE,
                    message=f"Unsupported ZIP code for {COUNTY_NAME}: {msg}",
                    field="zip_code",
                    retryable=True,
                    recovery_instructions=[
                        "Ask the resident for a Riverbend County ZIP (55501-55505) or omit zip_code to search county-wide."
                    ],
                    valid_values=sorted(VALID_RIVERBEND_ZIPS),
                    trace_id=trace_id,
                ).model_dump(mode="json")
            if field and "dietary" in field:
                return error_response(
                    tool_name,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Unrecognized dietary_needs tag: {msg}",
                    field=field,
                    retryable=True,
                    recovery_instructions=[
                        "Retry check_food_pantry_inventory using only allow-listed DietaryOption values."
                    ],
                    valid_values=[d.value for d in DietaryOption],
                    trace_id=trace_id,
                ).model_dump(mode="json")
            return error_response(
                tool_name,
                code=ErrorCode.VALIDATION_ERROR,
                message=f"Parameter validation failed for '{field or 'input'}': {msg}",
                field=field,
                retryable=True,
                recovery_instructions=[
                    "Correct the invalid parameter using the docstring constraints and retry."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        try:
            pantries = get_repository().search_food_pantries(validated)
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Inform the resident of a temporary food pantry lookup issue and suggest calling 555-0120."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        notes: list[str] = []
        if not pantries:
            if validated.zip_code is not None:
                notes.append(
                    f"No pantries in ZIP {validated.zip_code.value} currently have matching stock. "
                    "Retry check_food_pantry_inventory with zip_code=None to find neighboring pantries with county-wide delivery."
                )
            else:
                notes.append(
                    "No pantries matched every combined filter. Consider relaxing requires_delivery or recommending a grocery/baby_supplies emergency voucher."
                )
        else:
            low_stock_names = [
                f"{p.name}: {item.item_name} ({item.quantity_available} left)"
                for p in pantries
                for item in p.matching_items
                if item.stock_status == "low_stock"
            ]
            if low_stock_names:
                notes.append(
                    "Low-stock alert (call ahead to hold): " + "; ".join(low_stock_names[:3])
                )

        output = CheckFoodPantryInventoryOutput(
            county=COUNTY_NAME,
            query_zip=validated.zip_code,
            total_matches=len(pantries),
            pantries=pantries,
            inventory_notes=notes,
        )
        return ok_response(tool_name, output, trace_id=trace_id).model_dump(mode="json")
