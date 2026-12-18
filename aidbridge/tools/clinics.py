"""Non-emergency community health clinic finder tool (`find_community_clinics`)."""

from __future__ import annotations

from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from aidbridge.observability.tracing import get_current_span_ids, traced_span
from aidbridge.schemas import (
    COUNTY_NAME,
    NON_DIAGNOSTIC_MEDICAL_DISCLAIMER,
    VALID_RIVERBEND_ZIPS,
    AccessibilityFeature,
    ClinicServiceType,
    ErrorCode,
    FindCommunityClinicsInput,
    FindCommunityClinicsOutput,
    error_response,
    ok_response,
)
from aidbridge.tools.db import RepositoryError, get_repository


def find_community_clinics(
    zip_code: Optional[str] = None,
    service_types: Optional[list[str]] = None,
    sliding_scale_required: bool = True,
    accepts_uninsured: bool = True,
    walk_in_available: Optional[bool] = None,
    language_needed: Optional[str] = None,
    required_accessibility: Optional[list[str]] = None,
    max_results: int = 5,
    tool_context: Optional[ToolContext] = None,
) -> dict[str, Any]:
    """Find sliding-scale, non-emergency community health clinics in Riverbend County.

    Locates clinics offering primary care, pediatrics, behavioral health, urgent
    dental care, pharmacy assistance, prenatal care, wound care, and immunizations.
    Every response includes a mandatory non-diagnostic disclaimer reminding residents
    to call 911 for life-threatening emergencies.

    Args:
        zip_code: Optional Riverbend County ZIP code ('55501' through '55505').
            Omit or pass None to search county-wide.
        service_types: Optional list of required non-emergency clinic service slugs.
            Allowed values: 'primary_care', 'urgent_non_emergency', 'pediatrics',
            'behavioral_health', 'dental_urgent', 'pharmacy_assistance',
            'prenatal_care', 'wound_care', 'immunizations'.
        sliding_scale_required: If True, return only clinics with income-based sliding-scale
            fees (default True).
        accepts_uninsured: If True, return only clinics welcoming uninsured patients (default True).
        walk_in_available: If True, restrict to clinics accepting walk-in patients.
            Pass None for no preference.
        language_needed: Optional spoken or signed language (e.g., 'Spanish', 'ASL',
            'Arabic', 'Mandarin', 'Vietnamese').
        required_accessibility: Optional list of required accessibility features
            (e.g., ['wheelchair_accessible', 'asl_interpreter']).
        max_results: Maximum clinic records to return (1 to 20, default 5).
        tool_context: ADK runtime ToolContext injected automatically (not supplied by LLM).

    Returns:
        Strict JSON dict serialized from `ToolEnvelope[FindCommunityClinicsOutput]`
        containing matched clinics and `medical_safety_disclaimer`, or structured
        `GuidedErrorDetail` recovery steps if input validation or lookup fails.
    """
    del tool_context
    tool_name = "find_community_clinics"
    with traced_span(
        f"tool.{tool_name}",
        attributes={
            "aidbridge.zip_code": zip_code or "all",
            "aidbridge.language": language_needed or "any",
        },
    ):
        trace_id, _ = get_current_span_ids()
        try:
            validated = FindCommunityClinicsInput.model_validate(
                {
                    "zip_code": zip_code,
                    "service_types": service_types or [],
                    "sliding_scale_required": sliding_scale_required,
                    "accepts_uninsured": accepts_uninsured,
                    "walk_in_available": walk_in_available,
                    "language_needed": language_needed,
                    "required_accessibility": required_accessibility or [],
                    "max_results": max_results,
                }
            )
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            field = ".".join(str(p) for p in first.get("loc", ())) or None
            msg = first.get("msg", "Invalid clinic search parameter.")
            if field == "zip_code":
                return error_response(
                    tool_name,
                    code=ErrorCode.UNSUPPORTED_ZIP_CODE,
                    message=f"Unsupported ZIP code for {COUNTY_NAME}: {msg}",
                    field="zip_code",
                    retryable=True,
                    recovery_instructions=[
                        "Ask for a valid Riverbend County ZIP (55501-55505) or omit zip_code to search county-wide."
                    ],
                    valid_values=sorted(VALID_RIVERBEND_ZIPS),
                    trace_id=trace_id,
                ).model_dump(mode="json")
            if field and "service_types" in field:
                return error_response(
                    tool_name,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Unrecognized clinic service_type: {msg}",
                    field=field,
                    retryable=True,
                    recovery_instructions=[
                        "Retry find_community_clinics with valid ClinicServiceType values."
                    ],
                    valid_values=[s.value for s in ClinicServiceType],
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
                        "Retry using valid AccessibilityFeature values."
                    ],
                    valid_values=[a.value for a in AccessibilityFeature],
                    trace_id=trace_id,
                ).model_dump(mode="json")
            return error_response(
                tool_name,
                code=ErrorCode.VALIDATION_ERROR,
                message=f"Parameter validation failed for '{field or 'input'}': {msg}",
                field=field,
                retryable=True,
                recovery_instructions=[
                    "Correct the parameter value per the tool docstring and retry."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        try:
            clinics = get_repository().search_clinics(validated)
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Inform the resident of a temporary clinic lookup outage and reiterate calling 911 for emergencies."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        output = FindCommunityClinicsOutput(
            county=COUNTY_NAME,
            query_zip=validated.zip_code,
            total_matches=len(clinics),
            clinics=clinics,
            medical_safety_disclaimer=NON_DIAGNOSTIC_MEDICAL_DISCLAIMER,
        )
        return ok_response(tool_name, output, trace_id=trace_id).model_dump(mode="json")
