"""Strict Pydantic v2 schemas for multi-agent orchestration, memory, and observability.

Covers:
- Intake Triage Agent structured extraction (`IntakeTriageResult`)
- Care Plan Coordinator multi-constraint synthesis + self-eval (`CarePlanResult`)
- Async non-blocking memory consolidation (`ConsolidatedMemoryRecord`)
- Explicit Intent vs. Outcome structured audit logs (`IntentOutcomeAuditRecord`)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import Field, model_validator

from aidbridge.schemas.common import (
    HOUSEHOLD_REF_PATTERN,
    AccessibilityFeature,
    ClinicServiceType,
    DietaryOption,
    RiverbendZip,
    StrictBaseModel,
    ToolStatus,
    UrgencyLevel,
    VoucherCategory,
)


class IntakeTriageResult(StrictBaseModel):
    """Structured triage profile produced by the Flash-tier Intake Triage Agent."""

    urgency: UrgencyLevel = Field(
        ...,
        description="Assessed urgency tier: routine, urgent, or immediate_911.",
    )
    requires_911_escalation: bool = Field(
        default=False,
        description="True when life-threatening symptoms or acute crisis require immediate 911/988 direction.",
    )
    escalation_reason: Optional[str] = Field(
        default=None,
        max_length=240,
        description="Concise non-diagnostic safety trigger explaining why 911 escalation is required.",
    )
    medical_boundary_triggered: bool = Field(
        default=False,
        description="True if the user requested diagnosis, prescription advice, or medication dosing.",
    )
    zip_code: Optional[RiverbendZip] = Field(
        default=None,
        description="Validated Riverbend County ZIP code (55501-55505) if identified.",
    )
    household_reference: Optional[str] = Field(
        default=None,
        pattern=HOUSEHOLD_REF_PATTERN,
        description="Optional pseudonymized household reference ID (never raw PII).",
    )
    household_size: int = Field(
        default=1,
        ge=1,
        le=20,
        description="Estimated number of people in the household.",
    )
    has_children: bool = Field(
        default=False,
        description="True if minor children are part of the household.",
    )
    has_infants: bool = Field(
        default=False,
        description="True if infant supplies or formula are needed.",
    )
    has_pets: bool = Field(
        default=False,
        description="True if the household needs pet-friendly accommodations.",
    )
    needs_shelter: bool = Field(
        default=False,
        description="True if emergency shelter search or reservation is requested.",
    )
    needs_food: bool = Field(
        default=False,
        description="True if food pantry inventory search is requested.",
    )
    needs_clinic: bool = Field(
        default=False,
        description="True if non-emergency community clinic lookup is requested.",
    )
    needs_voucher: bool = Field(
        default=False,
        description="True if an emergency supply voucher is requested.",
    )
    requested_voucher_category: Optional[VoucherCategory] = Field(
        default=None,
        description="Requested voucher category when needs_voucher is True.",
    )
    requested_voucher_amount_usd: Optional[float] = Field(
        default=None,
        gt=0.0,
        le=500.0,
        description="Requested voucher dollar amount before guardrail enforcement.",
    )
    accessibility_needs: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Detected accessibility or medical-power backup requirements.",
    )
    dietary_needs: list[DietaryOption] = Field(
        default_factory=list,
        description="Detected dietary restrictions or infant formula needs.",
    )
    clinic_services_needed: list[ClinicServiceType] = Field(
        default_factory=list,
        description="Detected non-emergency clinic service categories.",
    )
    preferred_language: str = Field(
        default="English",
        min_length=2,
        max_length=40,
        description="Preferred communication language.",
    )
    missing_critical_info: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Information gaps the coordinator should clarify with the resident.",
    )
    redacted_intake_summary: str = Field(
        ...,
        min_length=10,
        max_length=500,
        description="PII-redacted summary of household needs passed downstream to search agents.",
    )

    @model_validator(mode="after")
    def _validate_escalation_consistency(self) -> IntakeTriageResult:
        if self.urgency == UrgencyLevel.IMMEDIATE_911:
            if not self.requires_911_escalation:
                raise ValueError(
                    "requires_911_escalation must be True when urgency is 'immediate_911'."
                )
            if not self.escalation_reason:
                raise ValueError(
                    "escalation_reason is required when urgency is 'immediate_911'."
                )
        if self.requires_911_escalation and not self.escalation_reason:
            raise ValueError(
                "escalation_reason must be provided whenever requires_911_escalation is True."
            )
        return self


class ProposedActionItem(StrictBaseModel):
    """Action proposal handed from Care Plan Coordinator to the Action Agent."""

    action_type: Literal["reserve_shelter_beds", "issue_emergency_supply_voucher"] = Field(
        ...,
        description="State-changing tool to invoke if approved.",
    )
    requires_human_confirmation: bool = Field(
        ...,
        description="True for all shelter reservations and any voucher > $50.00.",
    )
    target_resource_id: Optional[str] = Field(
        default=None,
        pattern=r"^(SHL|FPT|CLN)-\d{3}$",
        description="Primary facility ID associated with this action, if applicable.",
    )
    rationale: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Short explanation connecting this action to household constraints.",
    )
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Structured, PII-free tool parameters ready for Action Agent execution.",
    )


class CarePlanResult(StrictBaseModel):
    """Multi-constraint care plan synthesized by the Pro-tier Care Plan Coordinator."""

    plan_id: str = Field(
        ...,
        pattern=r"^PLAN-[A-Z0-9]{8}$",
        description="Unique synthetic identifier for this synthesized care plan.",
    )
    urgency: UrgencyLevel = Field(
        ...,
        description="Overall urgency level carried from triage.",
    )
    safety_banner: Optional[str] = Field(
        default=None,
        max_length=400,
        description="Prominent 911 escalation or non-diagnostic safety banner when applicable.",
    )
    recommended_shelter_ids: list[str] = Field(
        default_factory=list,
        description="Prioritized Riverbend shelter IDs (SHL-###) satisfying household constraints.",
    )
    recommended_pantry_ids: list[str] = Field(
        default_factory=list,
        description="Prioritized Riverbend food pantry IDs (FPT-###).",
    )
    recommended_clinic_ids: list[str] = Field(
        default_factory=list,
        description="Prioritized Riverbend community clinic IDs (CLN-###).",
    )
    proposed_actions: list[ProposedActionItem] = Field(
        default_factory=list,
        description="Concrete state-mutating actions to hand off to the Action Agent.",
    )
    constraint_satisfaction_summary: str = Field(
        ...,
        min_length=15,
        max_length=1000,
        description=(
            "Explanation of how multi-constraint trade-offs (accessibility, pets, "
            "dietary needs, transit, capacity, and voucher limits) were balanced."
        ),
    )
    follow_up_questions: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="Targeted clarifying questions for the resident, if any.",
    )
    self_eval_passed: bool = Field(
        ...,
        description="Constitutional self-check verdict verifying zero medical diagnosis/dosing and policy compliance.",
    )
    self_eval_notes: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Audit notes from the coordinator's constitutional self-evaluation check.",
    )


class ConsolidatedMemoryRecord(StrictBaseModel):
    """PII-redacted long-term memory snapshot produced by the background asyncio consolidator."""

    memory_id: str = Field(
        ...,
        pattern=r"^MEM-[A-Z0-9]{8}$",
        description="Unique consolidated memory identifier.",
    )
    session_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="ADK session identifier from which this memory was consolidated.",
    )
    household_reference: str = Field(
        ...,
        pattern=HOUSEHOLD_REF_PATTERN,
        description="Pseudonymized household case reference.",
    )
    zip_code: Optional[RiverbendZip] = Field(
        default=None,
        description="Most recently confirmed Riverbend County ZIP code.",
    )
    persistent_preferences: list[str] = Field(
        default_factory=list,
        max_length=15,
        description="Durable non-PII preferences (accessibility, dietary, language, pet needs).",
    )
    completed_actions: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="IDs and summaries of confirmed reservations or issued vouchers.",
    )
    open_needs: list[str] = Field(
        default_factory=list,
        max_length=15,
        description="Unresolved needs carried forward to future sessions.",
    )
    pii_redacted: Literal[True] = Field(
        default=True,
        description="Invariant confirming active PII redaction executed before persistence.",
    )
    consolidated_at_utc: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when background consolidation completed.",
    )


class IntentOutcomeAuditRecord(StrictBaseModel):
    """Structured telemetry record capturing explicit Intent before and Outcome after tool execution."""

    event_phase: Literal["intent", "outcome"] = Field(
        ...,
        description="Whether this log records pre-execution intent or post-execution outcome.",
    )
    trace_id: str = Field(
        ...,
        min_length=8,
        max_length=64,
        description="OpenTelemetry distributed trace identifier.",
    )
    span_id: str = Field(
        ...,
        min_length=8,
        max_length=32,
        description="OpenTelemetry span identifier.",
    )
    session_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="ADK session identifier.",
    )
    agent_name: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Name of the ADK agent invoking the tool.",
    )
    tool_name: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Name of the tool being called.",
    )
    intended_action: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Human-readable statement of what the agent intends to achieve.",
    )
    sanitized_args: dict[str, Any] = Field(
        default_factory=dict,
        description="PII-redacted tool arguments.",
    )
    outcome_status: Optional[ToolStatus] = Field(
        default=None,
        description="Actual tool outcome status (required when event_phase == 'outcome').",
    )
    outcome_summary: Optional[str] = Field(
        default=None,
        max_length=400,
        description="PII-redacted summary of the observed tool outcome.",
    )
    duration_ms: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Elapsed tool execution duration in milliseconds.",
    )
    policy_flags: list[str] = Field(
        default_factory=list,
        description="Any guardrail or HITL policy flags raised during this call.",
    )
    timestamp_utc: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of the audit event.",
    )

    @model_validator(mode="after")
    def _validate_phase_fields(self) -> IntentOutcomeAuditRecord:
        if self.event_phase == "outcome" and self.outcome_status is None:
            raise ValueError(
                "outcome_status is required when event_phase is 'outcome'."
            )
        if self.event_phase == "intent" and self.outcome_status is not None:
            raise ValueError(
                "outcome_status must be None when event_phase is 'intent'."
            )
        return self
