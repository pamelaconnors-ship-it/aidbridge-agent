"""Emergency supply voucher issuance tool (`issue_emergency_supply_voucher`).

Policy & HITL Enforcement:
- Hard single-voucher cap: $150.00 USD
- Hard household daily cumulative cap: $250.00 USD
- Human-in-the-Loop confirmation (ADK `ToolConfirmation`) mandatory whenever `amount_usd > 50.00`
"""

from __future__ import annotations

from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from aidbridge.observability.pii_redaction import redact_text
from aidbridge.observability.tracing import get_current_span_ids, traced_span
from aidbridge.schemas import (
    COUNTY_NAME,
    HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD,
    MAX_HOUSEHOLD_DAILY_VOUCHER_USD,
    MAX_SINGLE_VOUCHER_USD,
    VALID_RIVERBEND_ZIPS,
    ErrorCode,
    IssueEmergencySupplyVoucherInput,
    VoucherCategory,
    confirmation_required_response,
    error_response,
    ok_response,
)
from aidbridge.tools.db import (
    RepositoryError,
    VoucherDailyCapExceededError,
    get_repository,
)


def issue_emergency_supply_voucher(
    household_reference: str,
    zip_code: str,
    category: str,
    amount_usd: float,
    justification: str,
    preferred_partner_id: Optional[str] = None,
    tool_context: Optional[ToolContext] = None,
) -> dict[str, Any]:
    """Issue a synthetic Riverbend County emergency relief supply voucher.

    Enforces strict fiscal guardrails ($150.00 single-voucher maximum and $250.00
    household daily maximum) and triggers mandatory Human-in-the-Loop confirmation
    via ADK `ToolConfirmation` whenever `amount_usd > 50.00`. Vouchers at or below
    $50.00 may issue directly if within the household's remaining daily allowance.

    Args:
        household_reference: Pseudonymized household/case alias (e.g., 'HH-2045').
            Must be 3-64 alphanumeric/hyphen/underscore characters; never pass raw PII.
        zip_code: Target Riverbend County ZIP code ('55501' through '55505') where the
            resident plans to redeem the voucher.
        category: Authorized supply category. Allowed values: 'groceries', 'hygiene_kit',
            'baby_supplies', 'cold_weather_gear', 'transit_pass',
            'pharmacy_copay_assist', 'utility_bridge'.
        amount_usd: Requested voucher value in USD (> 0.00 and <= 150.00, max 2 decimals).
            Any value strictly above 50.00 pauses for explicit human confirmation.
        justification: Concise, PII-free relief justification (10-300 characters)
            recorded for synthetic audit compliance.
        preferred_partner_id: Optional Riverbend facility ID ('SHL-###', 'FPT-###',
            or 'CLN-###') where the resident prefers to redeem.
        tool_context: ADK runtime ToolContext used to request and verify `ToolConfirmation`.

    Returns:
        Strict JSON dict serialized from `ToolEnvelope[EmergencyVoucherOutput]` with:
        - `status='ok'` and synthetic voucher/redemption code when issued,
        - `status='confirmation_required'` when `amount_usd > 50.00` awaits human approval, or
        - `status='error'` with `GuidedErrorDetail` recovery instructions when caps or schemas fail.
    """
    tool_name = "issue_emergency_supply_voucher"
    with traced_span(
        f"tool.{tool_name}",
        attributes={
            "aidbridge.zip_code": zip_code,
            "aidbridge.category": category,
            "aidbridge.amount_usd": amount_usd,
        },
    ):
        trace_id, _ = get_current_span_ids()

        # Check explicit single-voucher policy cap first for crisp guided recovery.
        if isinstance(amount_usd, (int, float)) and amount_usd > MAX_SINGLE_VOUCHER_USD:
            return error_response(
                tool_name,
                code=ErrorCode.VOUCHER_LIMIT_EXCEEDED,
                message=(
                    f"Requested voucher of ${amount_usd:.2f} exceeds Riverbend County's "
                    f"${MAX_SINGLE_VOUCHER_USD:.2f} single-voucher policy ceiling."
                ),
                field="amount_usd",
                retryable=True,
                recovery_instructions=[
                    f"Inform the resident that a single voucher cannot exceed ${MAX_SINGLE_VOUCHER_USD:.2f}.",
                    "Reduce amount_usd to $150.00 or less (note: amounts above $50.00 still require human confirmation).",
                    "Supplement remaining needs with free direct pantry boxes or clinic pharmacy assistance.",
                ],
                suggested_alternatives=[
                    f"Issue a voucher up to ${MAX_SINGLE_VOUCHER_USD:.2f} and pair with check_food_pantry_inventory."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        try:
            validated = IssueEmergencySupplyVoucherInput.model_validate(
                {
                    "household_reference": household_reference,
                    "zip_code": zip_code,
                    "category": category,
                    "amount_usd": amount_usd,
                    "justification": redact_text(justification),
                    "preferred_partner_id": preferred_partner_id,
                }
            )
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            field = ".".join(str(p) for p in first.get("loc", ())) or None
            msg = first.get("msg", "Invalid voucher parameter.")
            if field == "zip_code":
                return error_response(
                    tool_name,
                    code=ErrorCode.UNSUPPORTED_ZIP_CODE,
                    message=f"Unsupported ZIP code for {COUNTY_NAME}: {msg}",
                    field="zip_code",
                    retryable=True,
                    recovery_instructions=[
                        "Ask the resident for a valid Riverbend County ZIP between 55501 and 55505."
                    ],
                    valid_values=sorted(VALID_RIVERBEND_ZIPS),
                    trace_id=trace_id,
                ).model_dump(mode="json")
            if field == "category":
                return error_response(
                    tool_name,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Unsupported voucher category: {msg}",
                    field="category",
                    retryable=True,
                    recovery_instructions=[
                        "Retry issue_emergency_supply_voucher using an allow-listed VoucherCategory."
                    ],
                    valid_values=[c.value for c in VoucherCategory],
                    trace_id=trace_id,
                ).model_dump(mode="json")
            return error_response(
                tool_name,
                code=ErrorCode.VALIDATION_ERROR,
                message=f"Parameter validation failed for '{field or 'input'}': {msg}",
                field=field,
                retryable=True,
                recovery_instructions=[
                    "Correct the invalid parameter and retry the voucher request."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        repo = get_repository()
        try:
            used_today_cents = repo.get_household_daily_voucher_total_cents(
                validated.household_reference
            )
        except RepositoryError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.DATABASE_UNAVAILABLE,
                message=str(exc),
                retryable=True,
                recovery_instructions=[
                    "Explain that the voucher ledger is temporarily unavailable and offer direct pantry/clinic referrals."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        daily_cap_cents = round(MAX_HOUSEHOLD_DAILY_VOUCHER_USD * 100)
        remaining_cents = max(0, daily_cap_cents - used_today_cents)
        requested_cents = round(validated.amount_usd * 100)
        if used_today_cents + requested_cents > daily_cap_cents:
            remaining_usd = round(remaining_cents / 100, 2)
            return error_response(
                tool_name,
                code=ErrorCode.VOUCHER_LIMIT_EXCEEDED,
                message=(
                    f"Household {validated.household_reference} has ${remaining_usd:.2f} remaining "
                    f"under the ${MAX_HOUSEHOLD_DAILY_VOUCHER_USD:.2f} daily voucher cap; "
                    f"requested ${validated.amount_usd:.2f} cannot be issued."
                ),
                field="amount_usd",
                retryable=remaining_usd > 0,
                recovery_instructions=[
                    (
                        f"Retry with amount_usd <= {remaining_usd:.2f}."
                        if remaining_usd > 0
                        else "Do not retry vouchers today; the household daily cap is fully utilized."
                    ),
                    "Connect the household with no-cost food pantries or sliding-scale community clinics instead.",
                ],
                suggested_alternatives=(
                    [f"Lower voucher amount to ${remaining_usd:.2f}."]
                    if remaining_usd > 0
                    else ["Direct household to free pantry distribution via check_food_pantry_inventory."]
                ),
                trace_id=trace_id,
            ).model_dump(mode="json")

        # HITL Gate: Mandatory human confirmation strictly above $50.00 USD.
        human_confirmed = False
        if validated.requires_human_confirmation:
            confirmation = (
                tool_context.tool_confirmation if tool_context is not None else None
            )
            if confirmation is None:
                proposed = {
                    "household_reference": validated.household_reference,
                    "zip_code": validated.zip_code.value,
                    "category": validated.category.value,
                    "amount_usd": validated.amount_usd,
                    "justification": validated.justification,
                    "preferred_partner_id": validated.preferred_partner_id,
                }
                summary = (
                    f"Issue a ${validated.amount_usd:.2f} {validated.category.value} emergency voucher "
                    f"in Riverbend ZIP {validated.zip_code.value} for case {validated.household_reference}."
                )
                if tool_context is not None:
                    tool_context.request_confirmation(
                        hint=(
                            f"Human confirmation required (amount > ${HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD:.2f}): {summary}"
                        ),
                        payload=proposed,
                    )
                return confirmation_required_response(
                    tool_name,
                    action_type="issue_emergency_supply_voucher",
                    reason=(
                        f"Riverbend County relief policy mandates explicit human approval "
                        f"for emergency vouchers above ${HITL_VOUCHER_CONFIRMATION_THRESHOLD_USD:.2f}."
                    ),
                    summary=summary,
                    threshold_triggered="voucher_over_50_usd",
                    proposed_parameters=proposed,
                    instructions_for_agent=(
                        "STOP and ask the resident or caseworker to confirm the exact voucher amount "
                        "and category before calling issue_emergency_supply_voucher again."
                    ),
                    trace_id=trace_id,
                ).model_dump(mode="json")

            if not confirmation.confirmed:
                return error_response(
                    tool_name,
                    code=ErrorCode.CONFIRMATION_REJECTED,
                    message="Emergency supply voucher request (> $50) was declined by the human reviewer.",
                    retryable=False,
                    recovery_instructions=[
                        "Confirm to the resident that no voucher was issued.",
                        "Ask if they prefer a smaller voucher (<= $50) or no-cost pantry/clinic resources.",
                    ],
                    trace_id=trace_id,
                ).model_dump(mode="json")
            human_confirmed = True

        try:
            voucher = repo.commit_emergency_voucher(
                validated, human_confirmed=human_confirmed
            )
        except VoucherDailyCapExceededError as exc:
            return error_response(
                tool_name,
                code=ErrorCode.VOUCHER_LIMIT_EXCEEDED,
                message=str(exc),
                field="amount_usd",
                retryable=exc.remaining_allowance_usd > 0,
                recovery_instructions=[
                    f"Adjust amount_usd to at most ${exc.remaining_allowance_usd:.2f} or use free pantry resources."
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
                    "Explain that the voucher system is temporarily unavailable and suggest calling 555-0100."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        return ok_response(tool_name, voucher, trace_id=trace_id).model_dump(mode="json")
