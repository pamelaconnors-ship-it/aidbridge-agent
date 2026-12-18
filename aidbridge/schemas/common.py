"""Common domain constants, enums, validators, and guided tool envelopes for AidBridge.

All geographic, phone, and email constraints strictly enforce Riverbend County
synthetic/toy boundaries (ZIPs 55501-55505, reserved 555-01xx phone numbers,
and RFC 2606 @example.org email addresses).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

COUNTY_NAME: str = "Riverbend County"

RIVERBEND_ZIP_NEIGHBORHOODS: dict[str, str] = {
    "55501": "Northbrook",
    "55502": "Cedar Falls",
    "55503": "Willow Creek",
    "55504": "Oakridge",
    "55505": "Harbor Bend",
}

VALID_RIVERBEND_ZIPS: frozenset[str] = frozenset(RIVERBEND_ZIP_NEIGHBORHOODS.keys())

SYNTHETIC_PHONE_PATTERN: str = r"^555-01\d{2}$"
SYNTHETIC_EMAIL_PATTERN: str = r"^[a-z0-9._-]+@example\.org$"
HOUSEHOLD_REF_PATTERN: str = r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$"

_SYNTHETIC_PHONE_RE = re.compile(SYNTHETIC_PHONE_PATTERN)
_SYNTHETIC_EMAIL_RE = re.compile(SYNTHETIC_EMAIL_PATTERN)

# Relief policy constants enforced across schemas, tools, and guardrails.
HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD: float = 50.00
MAX_SINGLE_VOUCHER_USD: float = 150.00
MAX_HOUSEHOLD_DAILY_VOUCHER_USD: float = 250.00
MAX_SHELTER_BEDS_PER_RESERVATION: int = 8
MAX_SHELTER_NIGHTS_PER_RESERVATION: int = 14

NON_DIAGNOSTIC_MEDICAL_DISCLAIMER: str = (
    "AidBridge provides community resource navigation only and does not provide "
    "medical advice, diagnoses, or medication dosing. For life-threatening "
    "emergencies (such as chest pain, severe bleeding, trouble breathing, stroke "
    "symptoms, or active suicidal crisis), call 911 (or 988 for crisis support) immediately."
)


class StrictBaseModel(BaseModel):
    """Base Pydantic model enforcing strict schemas with whitespace normalization."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        validate_assignment=True,
    )


class RiverbendZip(StrEnum):
    """Allow-listed fictional ZIP codes for Riverbend County."""

    NORTHBROOK_55501 = "55501"
    CEDAR_FALLS_55502 = "55502"
    WILLOW_CREEK_55503 = "55503"
    OAKRIDGE_55504 = "55504"
    HARBOR_BEND_55505 = "55505"


class ToolStatus(StrEnum):
    """Standardized execution status for all AidBridge tool responses."""

    OK = "ok"
    ERROR = "error"
    CONFIRMATION_REQUIRED = "confirmation_required"


class ErrorCode(StrEnum):
    """Structured error codes supporting deterministic LLM recovery."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNSUPPORTED_ZIP_CODE = "UNSUPPORTED_ZIP_CODE"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    INSUFFICIENT_CAPACITY = "INSUFFICIENT_CAPACITY"
    VOUCHER_LIMIT_EXCEEDED = "VOUCHER_LIMIT_EXCEEDED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_REJECTED = "CONFIRMATION_REJECTED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    EMERGENCY_ESCALATION_REQUIRED = "EMERGENCY_ESCALATION_REQUIRED"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class UrgencyLevel(StrEnum):
    """Triage urgency classification for incoming community relief requests."""

    ROUTINE = "routine"
    URGENT = "urgent"
    IMMEDIATE_911 = "immediate_911"


class ResourceStatus(StrEnum):
    """Operational availability status of a community relief facility."""

    OPEN = "open"
    LIMITED = "limited"
    FULL = "full"
    TEMPORARILY_CLOSED = "temporarily_closed"


class AccessibilityFeature(StrEnum):
    """Supported physical, sensory, and medical-utility accessibility features."""

    WHEELCHAIR_ACCESSIBLE = "wheelchair_accessible"
    GROUND_FLOOR_BUNKS = "ground_floor_bunks"
    ASL_INTERPRETER = "asl_interpreter"
    QUIET_SENSORY_ROOM = "quiet_sensory_room"
    BRAILLE_SIGNAGE = "braille_signage"
    MEDICAL_POWER_BACKUP = "medical_power_backup"


class DietaryOption(StrEnum):
    """Supported dietary and nutritional accommodations at food pantries."""

    HALAL = "halal"
    KOSHER = "kosher"
    VEGETARIAN = "vegetarian"
    VEGAN = "vegan"
    GLUTEN_FREE = "gluten_free"
    DIABETIC_FRIENDLY = "diabetic_friendly"
    LOW_SODIUM = "low_sodium"
    INFANT_FORMULA = "infant_formula"
    ALLERGY_SAFE_NUT_FREE = "allergy_safe_nut_free"


class ClinicServiceType(StrEnum):
    """Non-emergency healthcare services offered by Riverbend community clinics."""

    PRIMARY_CARE = "primary_care"
    URGENT_NON_EMERGENCY = "urgent_non_emergency"
    PEDIATRICS = "pediatrics"
    BEHAVIORAL_HEALTH = "behavioral_health"
    DENTAL_URGENT = "dental_urgent"
    PHARMACY_ASSISTANCE = "pharmacy_assistance"
    PRENATAL_CARE = "prenatal_care"
    WOUND_CARE = "wound_care"
    IMMUNIZATIONS = "immunizations"


class VoucherCategory(StrEnum):
    """Authorized categories for Riverbend County emergency supply vouchers."""

    GROCERIES = "groceries"
    HYGIENE_KIT = "hygiene_kit"
    BABY_SUPPLIES = "baby_supplies"
    COLD_WEATHER_GEAR = "cold_weather_gear"
    TRANSIT_PASS = "transit_pass"
    PHARMACY_COPAY_ASSIST = "pharmacy_copay_assist"
    UTILITY_BRIDGE = "utility_bridge"


class ContactInfo(StrictBaseModel):
    """Synthetic contact and location metadata for a Riverbend County facility."""

    phone: str = Field(
        ...,
        pattern=SYNTHETIC_PHONE_PATTERN,
        description="Reserved fictional phone number in 555-01xx format.",
        examples=["555-0142"],
    )
    email: str = Field(
        ...,
        pattern=SYNTHETIC_EMAIL_PATTERN,
        description="RFC 2606 synthetic contact email ending in @example.org.",
        examples=["intake.northbrook@example.org"],
    )
    street_address: str = Field(
        ...,
        min_length=5,
        max_length=120,
        description="Fictional street address within Riverbend County.",
        examples=["120 Riverbend Way"],
    )
    zip_code: RiverbendZip = Field(
        ...,
        description="Synthetic Riverbend County ZIP code (55501-55505).",
    )
    neighborhood: str = Field(
        ...,
        min_length=2,
        max_length=60,
        description="Fictional Riverbend County neighborhood matching zip_code.",
        examples=["Northbrook"],
    )

    @field_validator("phone")
    @classmethod
    def _validate_synthetic_phone(cls, value: str) -> str:
        if not _SYNTHETIC_PHONE_RE.match(value):
            raise ValueError("Phone must use the reserved synthetic format 555-01xx.")
        return value

    @field_validator("email", mode="before")
    @classmethod
    def _validate_synthetic_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if not _SYNTHETIC_EMAIL_RE.match(normalized):
                raise ValueError(
                    "Email must use the reserved synthetic @example.org domain."
                )
            return normalized
        return value

    @model_validator(mode="after")
    def _validate_zip_neighborhood_alignment(self) -> ContactInfo:
        expected = RIVERBEND_ZIP_NEIGHBORHOODS[self.zip_code.value]
        if self.neighborhood != expected:
            raise ValueError(
                f"Neighborhood '{self.neighborhood}' does not match Riverbend ZIP "
                f"{self.zip_code.value} (expected '{expected}')."
            )
        return self


class GuidedErrorDetail(StrictBaseModel):
    """Structured error payload providing deterministic recovery guidance to the LLM.

    Instead of raising unhandled exceptions or leaking raw stack traces/SQL errors,
    AidBridge tools return this schema so the orchestrating model can self-correct
    or guide the resident safely.
    """

    code: ErrorCode = Field(
        ...,
        description="Machine-readable error classification code.",
    )
    message: str = Field(
        ...,
        min_length=5,
        max_length=400,
        description="Safe, user- and LLM-readable error summary (never contains raw stack traces or SQL).",
    )
    field: Optional[str] = Field(
        default=None,
        max_length=80,
        description="Specific input parameter that triggered the error, if applicable.",
    )
    retryable: bool = Field(
        ...,
        description="Whether retrying the tool with corrected parameters may succeed.",
    )
    recovery_instructions: list[str] = Field(
        ...,
        min_length=1,
        max_length=6,
        description="Ordered, actionable recovery steps for the LLM to follow next.",
    )
    suggested_alternatives: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Optional concrete fallback parameters, nearby ZIPs, or alternative tools.",
    )
    valid_values: Optional[list[str]] = Field(
        default=None,
        description="Optional allow-list of accepted values for the offending field.",
    )


class ConfirmationRequestDetail(StrictBaseModel):
    """Structured Human-in-the-Loop (HITL) confirmation pause instruction."""

    action_type: Literal["reserve_shelter_beds", "issue_emergency_supply_voucher"] = Field(
        ...,
        description="High-impact action awaiting explicit human confirmation.",
    )
    reason: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Policy justification explaining why human approval is mandatory.",
    )
    summary: str = Field(
        ...,
        min_length=5,
        max_length=400,
        description="Plain-language summary of the action to present to the user.",
    )
    threshold_triggered: str = Field(
        ...,
        min_length=3,
        max_length=80,
        description="Identifier of the HITL policy rule triggered (e.g. 'voucher_over_50_usd').",
    )
    proposed_parameters: dict[str, Any] = Field(
        ...,
        description="PII-safe dictionary of the exact parameters awaiting confirmation.",
    )
    instructions_for_agent: str = Field(
        ...,
        min_length=10,
        max_length=400,
        description="Explicit directive instructing the agent to stop and request user confirmation.",
    )


TData = TypeVar("TData")


class ToolEnvelope(StrictBaseModel, Generic[TData]):
    """Uniform JSON response envelope returned by every AidBridge tool."""

    status: ToolStatus = Field(
        ...,
        description="Execution status: 'ok', 'error', or 'confirmation_required'.",
    )
    tool_name: str = Field(
        ...,
        min_length=3,
        max_length=80,
        description="Canonical name of the tool producing this response.",
    )
    data: Optional[TData] = Field(
        default=None,
        description="Structured output payload populated when status is 'ok'.",
    )
    error: Optional[GuidedErrorDetail] = Field(
        default=None,
        description="Guided recovery details populated when status is 'error'.",
    )
    confirmation: Optional[ConfirmationRequestDetail] = Field(
        default=None,
        description="HITL confirmation prompt populated when status is 'confirmation_required'.",
    )
    trace_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description="OpenTelemetry trace ID correlating this tool call end-to-end.",
    )
    timestamp_utc: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the tool response was generated.",
    )

    @model_validator(mode="after")
    def _validate_status_payload_invariants(self) -> ToolEnvelope[TData]:
        if self.status == ToolStatus.OK:
            if self.data is None or self.error is not None or self.confirmation is not None:
                raise ValueError(
                    "status='ok' requires data to be set and both error and confirmation to be None."
                )
        elif self.status == ToolStatus.ERROR:
            if self.error is None or self.data is not None or self.confirmation is not None:
                raise ValueError(
                    "status='error' requires error to be set and both data and confirmation to be None."
                )
        elif self.status == ToolStatus.CONFIRMATION_REQUIRED:
            if self.confirmation is None or self.data is not None or self.error is not None:
                raise ValueError(
                    "status='confirmation_required' requires confirmation to be set and both data and error to be None."
                )
        return self


def ok_response(
    tool_name: str,
    data: TData,
    *,
    trace_id: Optional[str] = None,
) -> ToolEnvelope[TData]:
    """Build a validated success ToolEnvelope."""
    return ToolEnvelope[TData](
        status=ToolStatus.OK,
        tool_name=tool_name,
        data=data,
        trace_id=trace_id,
    )


def error_response(
    tool_name: str,
    *,
    code: ErrorCode,
    message: str,
    recovery_instructions: list[str],
    retryable: bool = True,
    field: Optional[str] = None,
    suggested_alternatives: Optional[list[str]] = None,
    valid_values: Optional[list[str]] = None,
    trace_id: Optional[str] = None,
) -> ToolEnvelope[Any]:
    """Build a validated guided-error ToolEnvelope."""
    return ToolEnvelope[Any](
        status=ToolStatus.ERROR,
        tool_name=tool_name,
        error=GuidedErrorDetail(
            code=code,
            message=message,
            field=field,
            retryable=retryable,
            recovery_instructions=recovery_instructions,
            suggested_alternatives=suggested_alternatives or [],
            valid_values=valid_values,
        ),
        trace_id=trace_id,
    )


def confirmation_required_response(
    tool_name: str,
    *,
    action_type: Literal["reserve_shelter_beds", "issue_emergency_supply_voucher"],
    reason: str,
    summary: str,
    threshold_triggered: str,
    proposed_parameters: dict[str, Any],
    instructions_for_agent: str,
    trace_id: Optional[str] = None,
) -> ToolEnvelope[Any]:
    """Build a validated HITL confirmation_required ToolEnvelope."""
    return ToolEnvelope[Any](
        status=ToolStatus.CONFIRMATION_REQUIRED,
        tool_name=tool_name,
        confirmation=ConfirmationRequestDetail(
            action_type=action_type,
            reason=reason,
            summary=summary,
            threshold_triggered=threshold_triggered,
            proposed_parameters=proposed_parameters,
            instructions_for_agent=instructions_for_agent,
        ),
        trace_id=trace_id,
    )
