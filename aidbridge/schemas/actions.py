"""Strict Pydantic v2 schemas for state-mutating relief actions & HITL confirmations.

Covers:
- `reserve_shelter_beds` (ALWAYS requires Human-in-the-Loop confirmation)
- `issue_emergency_supply_voucher` (enforces policy caps; HITL confirmation > $50)
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional

from pydantic import Field, field_validator

from aidbridge.schemas.common import (
    HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD,
    HOUSEHOLD_REF_PATTERN,
    MAX_SHELTER_BEDS_PER_RESERVATION,
    MAX_SHELTER_NIGHTS_PER_RESERVATION,
    MAX_SINGLE_VOUCHER_USD,
    SYNTHETIC_PHONE_PATTERN,
    AccessibilityFeature,
    RiverbendZip,
    StrictBaseModel,
    VoucherCategory,
)


def _validate_currency_precision(value: float) -> float:
    """Validate that a USD amount is finite and has at most two decimal places."""
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("amount_usd must be a valid finite decimal number.") from exc
    if not dec.is_finite():
        raise ValueError("amount_usd must be a finite number.")
    exponent = dec.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValueError("amount_usd may have at most 2 decimal places (cents).")
    return float(dec.quantize(Decimal("0.01")))


# ---------------------------------------------------------------------------
# Shelter Bed Reservations
# ---------------------------------------------------------------------------


class ReserveShelterBedsInput(StrictBaseModel):
    """Strict JSON input schema for `reserve_shelter_beds`.

    Policy: Every shelter reservation mutates live community bed capacity and
    MUST pass explicit Human-in-the-Loop (ADK ToolConfirmation) approval before
    persisting to the database.
    """

    shelter_id: str = Field(
        ...,
        pattern=r"^SHL-\d{3}$",
        description="Target Riverbend County shelter ID (e.g., SHL-001).",
    )
    household_reference: str = Field(
        ...,
        pattern=HOUSEHOLD_REF_PATTERN,
        description=(
            "Pseudonymized case or household reference ID (e.g., HH-1042). "
            "Never pass SSNs, full legal names, or raw medical records."
        ),
    )
    beds_requested: int = Field(
        ...,
        ge=1,
        le=MAX_SHELTER_BEDS_PER_RESERVATION,
        description=f"Number of beds to hold (1-{MAX_SHELTER_BEDS_PER_RESERVATION}).",
    )
    nights: int = Field(
        default=1,
        ge=1,
        le=MAX_SHELTER_NIGHTS_PER_RESERVATION,
        description=f"Number of consecutive nights requested (1-{MAX_SHELTER_NIGHTS_PER_RESERVATION}).",
    )
    requires_family_unit: bool = Field(
        default=False,
        description="Whether a private family unit is required for minors/dependents.",
    )
    has_pets: bool = Field(
        default=False,
        description="Whether the household is arriving with companion pets.",
    )
    accessibility_needs: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Accessibility features required for the reserved beds.",
    )
    check_in_date: date = Field(
        ...,
        description="ISO-8601 check-in date (YYYY-MM-DD).",
    )
    special_notes: str = Field(
        default="",
        max_length=300,
        description=(
            "Optional non-diagnostic logistical notes (e.g., late bus arrival). "
            "PII is actively scrubbed prior to logging or storage."
        ),
    )


class ShelterReservationOutput(StrictBaseModel):
    """Strict JSON output schema for a confirmed `reserve_shelter_beds` call."""

    reservation_id: str = Field(
        ...,
        pattern=r"^RES-[A-Z0-9]{8}$",
        description="Unique synthetic reservation confirmation code.",
    )
    shelter_id: str = Field(
        ...,
        pattern=r"^SHL-\d{3}$",
        description="Reserved shelter identifier.",
    )
    shelter_name: str = Field(
        ...,
        min_length=3,
        max_length=120,
        description="Name of the reserved Riverbend County shelter.",
    )
    household_reference: str = Field(
        ...,
        pattern=HOUSEHOLD_REF_PATTERN,
        description="Pseudonymized household case reference.",
    )
    beds_reserved: int = Field(
        ...,
        ge=1,
        le=MAX_SHELTER_BEDS_PER_RESERVATION,
        description="Confirmed number of reserved beds.",
    )
    nights: int = Field(
        ...,
        ge=1,
        le=MAX_SHELTER_NIGHTS_PER_RESERVATION,
        description="Confirmed number of nights.",
    )
    check_in_date: date = Field(
        ...,
        description="Confirmed ISO-8601 check-in date.",
    )
    check_in_window: str = Field(
        ...,
        description="Intake arrival window for the reserved shelter.",
    )
    shelter_phone: str = Field(
        ...,
        pattern=SYNTHETIC_PHONE_PATTERN,
        description="Synthetic shelter desk phone (555-01xx).",
    )
    shelter_address: str = Field(
        ...,
        description="Synthetic Riverbend County street address and ZIP.",
    )
    remaining_beds_at_shelter: int = Field(
        ...,
        ge=0,
        description="Updated bed availability at the shelter after this reservation.",
    )
    status: Literal["confirmed", "cancelled"] = Field(
        default="confirmed",
        description="Reservation lifecycle state.",
    )
    human_confirmed: bool = Field(
        ...,
        description="Confirms explicit human approval was captured before committing.",
    )
    created_at_utc: datetime = Field(
        ...,
        description="UTC timestamp when the reservation was persisted.",
    )


# ---------------------------------------------------------------------------
# Emergency Supply Vouchers
# ---------------------------------------------------------------------------


class IssueEmergencySupplyVoucherInput(StrictBaseModel):
    """Strict JSON input schema for `issue_emergency_supply_voucher`.

    Policy:
    - Single voucher hard ceiling: $150.00 USD
    - Household daily cumulative hard ceiling: $250.00 USD
    - Human-in-the-Loop confirmation required whenever `amount_usd > 50.00`
    """

    household_reference: str = Field(
        ...,
        pattern=HOUSEHOLD_REF_PATTERN,
        description="Pseudonymized household case reference (e.g., HH-1042).",
    )
    zip_code: RiverbendZip = Field(
        ...,
        description="Riverbend County ZIP code (55501-55505) where the voucher will be redeemed.",
    )
    category: VoucherCategory = Field(
        ...,
        description="Authorized emergency relief supply category.",
    )
    amount_usd: float = Field(
        ...,
        gt=0.0,
        le=MAX_SINGLE_VOUCHER_USD,
        description=(
            f"Requested voucher value in USD (strictly > 0.00 and <= {MAX_SINGLE_VOUCHER_USD:.2f}). "
            f"Amounts above ${HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD:.2f} require explicit human confirmation."
        ),
    )
    justification: str = Field(
        ...,
        min_length=10,
        max_length=300,
        description=(
            "Brief, PII-free relief justification for audit compliance "
            "(e.g., 'Cold-weather coats for household of 3 in 55502')."
        ),
    )
    preferred_partner_id: Optional[str] = Field(
        default=None,
        pattern=r"^(SHL|FPT|CLN)-\d{3}$",
        description="Optional Riverbend facility ID where the resident plans to redeem.",
    )

    @field_validator("amount_usd")
    @classmethod
    def _check_amount_precision(cls, value: float) -> float:
        return _validate_currency_precision(value)

    @property
    def requires_human_confirmation(self) -> bool:
        """Return True when the requested voucher exceeds the $50 HITL threshold."""
        return self.amount_usd > HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD


class EmergencyVoucherOutput(StrictBaseModel):
    """Strict JSON output schema for an issued `issue_emergency_supply_voucher` call."""

    voucher_id: str = Field(
        ...,
        pattern=r"^VCH-[A-Z0-9]{8}$",
        description="Unique synthetic voucher identifier.",
    )
    redemption_code: str = Field(
        ...,
        pattern=r"^RB-[A-Z0-9]{4}-[A-Z0-9]{4}$",
        description="Synthetic redemption code accepted at Riverbend partner desks.",
    )
    household_reference: str = Field(
        ...,
        pattern=HOUSEHOLD_REF_PATTERN,
        description="Pseudonymized household case reference.",
    )
    zip_code: RiverbendZip = Field(
        ...,
        description="Target Riverbend County ZIP code for redemption.",
    )
    category: VoucherCategory = Field(
        ...,
        description="Authorized emergency supply category.",
    )
    amount_usd: float = Field(
        ...,
        gt=0.0,
        le=MAX_SINGLE_VOUCHER_USD,
        description="Approved voucher amount in USD.",
    )
    remaining_household_daily_allowance_usd: float = Field(
        ...,
        ge=0.0,
        description="Remaining household voucher allowance for the current UTC day.",
    )
    expires_at_utc: datetime = Field(
        ...,
        description="UTC expiration timestamp (default 72 hours from issuance).",
    )
    redemption_locations: list[str] = Field(
        ...,
        min_length=1,
        description="List of synthetic Riverbend County partner desks accepting this voucher.",
    )
    human_confirmed: bool = Field(
        ...,
        description="Whether explicit HITL approval was recorded for this voucher.",
    )
    confirmation_threshold_applied: bool = Field(
        ...,
        description="True if amount_usd exceeded the $50 HITL confirmation threshold.",
    )
    status: Literal["issued", "redeemed", "voided"] = Field(
        default="issued",
        description="Current voucher status.",
    )
    issued_at_utc: datetime = Field(
        ...,
        description="UTC timestamp of voucher issuance.",
    )

    @field_validator("amount_usd", "remaining_household_daily_allowance_usd")
    @classmethod
    def _check_currency_fields(cls, value: float) -> float:
        return _validate_currency_precision(value)


# ---------------------------------------------------------------------------
# Human-in-the-Loop Confirmation Payload (ADK ToolConfirmation.payload)
# ---------------------------------------------------------------------------


class HumanConfirmationPayload(StrictBaseModel):
    """Typed confirmation audit payload stored alongside ADK ToolConfirmation."""

    approved: bool = Field(
        ...,
        description="True if the human reviewer approved the action, False if rejected.",
    )
    confirmed_by: str = Field(
        default="resident_or_caseworker",
        min_length=2,
        max_length=64,
        description="Role identifier of the human approving the action (no raw PII).",
    )
    confirmation_channel: Literal["adk_tool_confirmation", "cli_prompt", "web_ui"] = Field(
        default="adk_tool_confirmation",
        description="Mechanism through which explicit consent was captured.",
    )
    reviewed_beds: Optional[int] = Field(
        default=None,
        ge=1,
        le=MAX_SHELTER_BEDS_PER_RESERVATION,
        description="Optional reviewed bed count for shelter reservations.",
    )
    reviewed_amount_usd: Optional[float] = Field(
        default=None,
        gt=0.0,
        le=MAX_SINGLE_VOUCHER_USD,
        description="Optional reviewed voucher USD amount.",
    )
    reviewer_note: str = Field(
        default="",
        max_length=200,
        description="Optional brief PII-free note from the human approver.",
    )

    @field_validator("reviewed_amount_usd")
    @classmethod
    def _check_reviewed_amount(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        return _validate_currency_precision(value)
