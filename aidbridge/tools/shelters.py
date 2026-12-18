"""Emergency shelter discovery and HITL-gated bed reservation tools for AidBridge.

Tools:
- `search_emergency_shelters`
- `reserve_shelter_beds` (ALWAYS requires ADK ToolConfirmation before committing)
"""

from __future__ import annotations

from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from aidbridge.observability.pii_redaction import redact_text
from aidbridge.observability.tracing import get_current_span_ids, traced_span
from aidbridge.schemas import (
    COUNTY_NAME,
    VALID_RIVERBEND_ZIPS,
    AccessibilityFeature,
    ErrorCode,
    ReserveShelterBedsInput,
    SearchEmergencySheltersInput,
    SearchEmergencySheltersOutput,
    confirmation_required_response,
    error_response,
    ok_response,
)
from aidbridge.tools.db import (
    InsufficientCapacityError,
    RepositoryError,
    ResourceNotFoundError,
    get_repository,
)


def _format_validation_error(tool_name: str, exc: ValidationError, trace_id: str) -> dict[str, Any]:
    """Translate a Pydantic ValidationError into structured LLM recovery guidance."""
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(part) for part in first.get("loc", ())) or None
    msg = first.get("msg", "Invalid tool parameter value.")

    if field == "zip_code":
        return error_response(
            tool_name,
            code=ErrorCode.UNSUPPORTED_ZIP_CODE,
            message=f"Unsupported ZIP code for {COUNTY_NAME}: {msg}",
            field="zip_code",
            retryable=True,
            recovery_instructions=[
                "Inform the resident that AidBridge covers synthetic Riverbend County ZIPs 55501-55505.",
                "Retry with a valid Riverbend County ZIP (55501-55505), or omit zip_code to search county-wide.",
            ],
            suggested_alternatives=["Omit zip_code to search all five Riverbend neighborhoods."],
            valid_values=sorted(VALID_RIVERBEND_ZIPS),
            trace_id=trace_id,
        ).model_dump(mode="json")

    if field and "accessibility" in field:
        return error_response(
            tool_name,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Unrecognized accessibility feature: {msg}",
            field=field,
            retryable=True,
            recovery_instructions=[
                "Retry using only allow-listed AccessibilityFeature enum values.",
            ],
            valid_values=[f.value for f in AccessibilityFeature],
            trace_id=trace_id,
        ).model_dump(mode="json")

    return error_response(
        tool_name,
        code=ErrorCode.VALIDATION_ERROR,
        message=f"Parameter validation failed for '{field or 'input'}': {msg}",
        field=field,
        retryable=True,
        recovery_instructions=[
            f"Correct the '{field or 'input'}' parameter according to the tool docstring schema.",
            "Retry the tool call with valid typed values, or ask the resident to clarify missing details.",
        ],
        trace_id=trace_id,
    ).model_dump(mode="json")


def search_emergency_shelters(
    zip_code: Optional[str] = None,
    min_available_beds: int = 1,
    family_friendly: Optional[bool] = None,
    pets_allowed: Optional[bool] = None,
    required_accessibility: Optional[list[str]] = None,
    accepts_walk_ins: Optional[bool] = None,
    include_full: bool = False,
    max_results: int = 5,
    tool_context: Optional[ToolContext] = None,
) -> dict[str, Any]:
    """Search synthetic Riverbend County emergency shelters matching household constraints.

    Queries the parameterized local Riverbend County SQLite directory and returns
    strictly typed shelter availability, check-in windows, transit routes, and
    accessibility features. If no shelter matches within a single ZIP code, returns
    structured recovery guidance recommending a county-wide search or constraint adjustment.

    Args:
        zip_code: Optional Riverbend County ZIP code ('55501', '55502', '55503',
            '55504', or '55505'). Omit or pass None to search all of Riverbend County.
        min_available_beds: Minimum open beds needed for the household (1 to 20).
        family_friendly: If True, return only shelters equipped for families with children.
            Pass None for no preference.
        pets_allowed: If True, return only shelters accommodating companion pets
            (service animals are always welcomed). Pass None for no preference.
        required_accessibility: Optional list of required accessibility feature slugs.
            Allowed values: 'wheelchair_accessible', 'ground_floor_bunks',
            'asl_interpreter', 'quiet_sensory_room', 'braille_signage',
            'medical_power_backup'.
        accepts_walk_ins: If True, restrict to walk-in shelters requiring no advance hold.
        include_full: If True, include currently full or temporarily closed facilities
            so waitlist/redirect notes can be surfaced.
        max_results: Maximum shelter records to return (1 to 20, default 5).
        tool_context: ADK runtime ToolContext injected automatically (not supplied by LLM).

    Returns:
        Strict JSON dict serialized from `ToolEnvelope[SearchEmergencySheltersOutput]`
        with `status` ('ok' or 'error'), `data` (matching shelters), or `error`
        (`GuidedErrorDetail` containing actionable LLM recovery instructions).
    """
    del tool_context  # Read-only lookup; does not require confirmation state.
    tool_name = "search_emergency_shelters"
    with traced_span(
        f"tool.{tool_name}",
        attributes={
            "aidbridge.zip_code": zip_code or "all",
            "aidbridge.min_beds": min_available_beds,
        },
    ):
        trace_id, _ = get_current_span_ids()
        try:
            validated = SearchEmergencySheltersInput.model_validate(
                {
                    "zip_code": zip_code,
                    "min_available_beds": min_available_beds,
                    "family_friendly": family_friendly,
                    "pets_allowed": pets_allowed,
                    "required_accessibility": required_accessibility or [],
                    "accepts_walk_ins": accepts_walk_ins,
                    "include_full": include_full,
                    "max_results": max_results,
                }
            )
        except ValidationError as exc:
            return _format_validation_error(tool_name, exc, trace_id)

        try:
            repo = get_repository()
            shelters = repo.search_shelters(validated)
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Inform the resident of a temporary directory outage.",
                    "Provide Riverbend County's synthetic 24/7 intake hotline (555-0100) as a fallback.",
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        notes: list[str] = []
        if not shelters:
            if validated.zip_code is not None:
                notes.append(
                    f"No shelters in ZIP {validated.zip_code.value} matched all criteria. "
                    "Retry search_emergency_shelters with zip_code=None to search neighboring Riverbend ZIPs."
                )
            else:
                notes.append(
                    "No open shelters matched every constraint simultaneously. "
                    "Consider relaxing accepts_walk_ins or splitting beds across nearby shelters."
                )

        output = SearchEmergencySheltersOutput(
            county=COUNTY_NAME,
            query_zip=validated.zip_code,
            total_matches=len(shelters),
            shelters=shelters,
            search_notes=notes,
        )
        return ok_response(tool_name, output, trace_id=trace_id).model_dump(mode="json")


def reserve_shelter_beds(
    shelter_id: str,
    household_reference: str,
    beds_requested: int,
    check_in_date: str,
    nights: int = 1,
    requires_family_unit: bool = False,
    has_pets: bool = False,
    accessibility_needs: Optional[list[str]] = None,
    special_notes: str = "",
    tool_context: Optional[ToolContext] = None,
) -> dict[str, Any]:
    """Reserve emergency shelter beds in Riverbend County (HITL confirmation mandatory).

    Policy & Human-in-the-Loop (HITL) enforcement:
    Every shelter reservation mutates live community bed capacity and therefore
    REQUIRES explicit human confirmation via ADK `ToolConfirmation` before writing
    to SQLite. On the first invocation (when no confirmation is attached), this tool
    calls `tool_context.request_confirmation(...)` and returns a structured
    `confirmation_required` envelope instructing the agent to pause and obtain user approval.

    Args:
        shelter_id: Target Riverbend County shelter ID in format 'SHL-###' (e.g., 'SHL-001').
        household_reference: Pseudonymized household/case alias (e.g., 'HH-2045').
            Must be 3-64 alphanumeric/hyphen/underscore characters; never pass SSNs or raw PII.
        beds_requested: Number of beds to reserve (1 to 8).
        check_in_date: ISO-8601 check-in date string in 'YYYY-MM-DD' format.
        nights: Number of consecutive nights requested (1 to 14, default 1).
        requires_family_unit: Set True if a private family room is needed for minors.
        has_pets: Set True if the household will bring companion pets.
        accessibility_needs: Optional list of required accessibility feature slugs
            (e.g., ['wheelchair_accessible', 'medical_power_backup']).
        special_notes: Optional brief, non-diagnostic logistical note (max 300 chars;
            actively PII-redacted before storage).
        tool_context: ADK runtime ToolContext used to request and verify `ToolConfirmation`.

    Returns:
        Strict JSON dict serialized from `ToolEnvelope[ShelterReservationOutput]` with:
        - `status='confirmation_required'` when awaiting explicit human confirmation,
        - `status='ok'` with confirmed `ShelterReservationOutput` after approval, or
        - `status='error'` with `GuidedErrorDetail` and concrete fallback shelters on failure.
    """
    tool_name = "reserve_shelter_beds"
    with traced_span(
        f"tool.{tool_name}",
        attributes={
            "aidbridge.shelter_id": shelter_id,
            "aidbridge.beds_requested": beds_requested,
            "aidbridge.nights": nights,
        },
    ):
        trace_id, _ = get_current_span_ids()
        try:
            validated = ReserveShelterBedsInput.model_validate(
                {
                    "shelter_id": shelter_id,
                    "household_reference": household_reference,
                    "beds_requested": beds_requested,
                    "nights": nights,
                    "requires_family_unit": requires_family_unit,
                    "has_pets": has_pets,
                    "accessibility_needs": accessibility_needs or [],
                    "check_in_date": check_in_date,
                    "special_notes": redact_text(special_notes),
                }
            )
        except ValidationError as exc:
            return _format_validation_error(tool_name, exc, trace_id)

        repo = get_repository()
        try:
            shelter = repo.get_shelter_by_id(validated.shelter_id)
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Apologize for the temporary reservation outage and suggest calling the shelter desk directly."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        if shelter is None:
            return error_response(
                tool_name,
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message=f"Shelter ID '{validated.shelter_id}' does not exist in {COUNTY_NAME}.",
                field="shelter_id",
                retryable=True,
                recovery_instructions=[
                    "Call search_emergency_shelters to retrieve valid Riverbend County shelter IDs (SHL-001..SHL-008).",
                    "Retry reserve_shelter_beds with a verified shelter_id.",
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        # Fail-closed HITL Gate: ALWAYS verify explicit human confirmation before mutating capacity.
        confirmation = tool_context.tool_confirmation if tool_context is not None else None
        if confirmation is None:
            proposed = {
                "shelter_id": validated.shelter_id,
                "shelter_name": shelter.name,
                "household_reference": validated.household_reference,
                "beds_requested": validated.beds_requested,
                "nights": validated.nights,
                "check_in_date": validated.check_in_date.isoformat(),
                "requires_family_unit": validated.requires_family_unit,
                "has_pets": validated.has_pets,
                "accessibility_needs": [f.value for f in validated.accessibility_needs],
            }
            summary = (
                f"Reserve {validated.beds_requested} bed(s) for {validated.nights} night(s) at "
                f"{shelter.name} ({shelter.shelter_id}, ZIP {shelter.contact.zip_code.value}) "
                f"starting {validated.check_in_date.isoformat()} for case {validated.household_reference}."
            )
            if tool_context is not None:
                tool_context.request_confirmation(
                    hint=(
                        f"Human confirmation required before committing shelter reservation: {summary}"
                    ),
                    payload=proposed,
                )
            return confirmation_required_response(
                tool_name,
                action_type="reserve_shelter_beds",
                reason="Riverbend County relief policy mandates explicit human confirmation before holding emergency shelter beds.",
                summary=summary,
                threshold_triggered="all_shelter_reservations",
                proposed_parameters=proposed,
                instructions_for_agent=(
                    "STOP and present the exact reservation summary to the resident or caseworker. "
                    "Do NOT claim beds are reserved until explicit confirmation is granted."
                ),
                trace_id=trace_id,
            ).model_dump(mode="json")

        if not confirmation.confirmed:
            return error_response(
                tool_name,
                code=ErrorCode.CONFIRMATION_REJECTED,
                message="Shelter bed reservation was declined by the human reviewer.",
                retryable=False,
                recovery_instructions=[
                    "Acknowledge that no beds were reserved.",
                    "Ask whether the resident prefers a different shelter, fewer beds, or walk-in directions.",
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        try:
            reservation = repo.commit_shelter_reservation(validated, human_confirmed=True)
        except InsufficientCapacityError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.INSUFFICIENT_CAPACITY,
                message=str(exc),
                field="shelter_id",
                retryable=True,
                recovery_instructions=[
                    "Explain why the selected shelter cannot fulfill the requested beds or constraints.",
                    "Present the suggested alternative shelters or call search_emergency_shelters county-wide.",
                    "Ask the resident to confirm before reserving an alternative shelter.",
                ],
                suggested_alternatives=exc.alternatives,
                trace_id=trace_id,
            ).model_dump(mode="json")
        except ResourceNotFoundError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message=str(exc),
                field="shelter_id",
                retryable=True,
                recovery_instructions=[
                    "Call search_emergency_shelters to obtain an active shelter_id before retrying."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Explain that the reservation could not be saved right now and provide the shelter phone number."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        return ok_response(tool_name, reservation, trace_id=trace_id).model_dump(mode="json")
