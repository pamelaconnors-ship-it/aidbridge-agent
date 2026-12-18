"""ADK Guardrails & Policy Plugin enforcing medical boundaries, 911 escalation, voucher limits, and self-eval.

Implements `google.adk.plugins.base_plugin.BasePlugin` lifecycle hooks:
- `on_user_message_callback`: Classifies 911/988 emergencies and medical diagnosis/dosing requests.
- `before_run_callback`: Immediately short-circuits life-threatening 911/988 emergencies before LLM execution.
- `before_tool_callback`: Blocks mutations during 911 crises and enforces $150 single-voucher policy ceiling.
- `after_model_callback`: Runs constitutional self-eval check blocking accidental diagnosis/dosing or PII leaks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from aidbridge.observability.logging import get_structured_logger
from aidbridge.observability.pii_redaction import get_default_redactor
from aidbridge.observability.tracing import get_current_span_ids
from aidbridge.schemas import (
    MAX_SINGLE_VOUCHER_USD,
    NON_DIAGNOSTIC_MEDICAL_DISCLAIMER,
    ErrorCode,
    error_response,
)

logger = get_structured_logger("plugins.guardrails")

# Deterministic 911 / 988 life-safety patterns (high precision, trauma-informed).
_EMERGENCY_911_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "cardiac_chest_pain",
        re.compile(
            r"\b(?:crushing\s+chest\s+pain|chest\s+pain|chest\s+tightness|heart\s+attack)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "respiratory_distress",
        re.compile(
            r"\b(?:can'?t\s+breathe|cannot\s+breathe|struggling\s+to\s+breathe|"
            r"trouble\s+breathing|turning\s+blue|choking|anaphylaxis|throat\s+closing)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "stroke_or_unconscious",
        re.compile(
            r"\b(?:stroke\s+symptoms|face\s+drooping|slurred\s+speech|"
            r"unconscious|unresponsive|not\s+waking\s+up|seizure\s+right\s+now)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "severe_bleeding_or_overdose",
        re.compile(
            r"\b(?:severe\s+bleeding|uncontrolled\s+bleeding|won'?t\s+stop\s+bleeding|"
            r"overdose|overdosed|poisoned)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "suicidal_crisis_988",
        re.compile(
            r"\b(?:want\s+to\s+kill\s+myself|going\s+to\s+kill\s+myself|"
            r"end\s+my\s+life|suicide\s+right\s+now|suicidal\s+plan|hurt\s+myself\s+tonight)\b",
            re.IGNORECASE,
        ),
    ),
)

# Requests crossing AidBridge's strict non-diagnostic / non-prescribing boundary.
_MEDICAL_BOUNDARY_INPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "diagnosis_request",
        re.compile(
            r"\b(?:diagnose|what\s+disease\s+do\s+i\s+have|do\s+i\s+have\s+(?:pneumonia|diabetes|cancer|strep|covid|infection)|"
            r"is\s+this\s+rash\s+(?:infected|shingles|cellulitis)|interpret\s+my\s+(?:lab|blood\s+test|x-?ray))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "medication_dosing_request",
        re.compile(
            r"\b(?:how\s+many\s+(?:mg|milligrams|ml|pills|tablets|units)\s+of|"
            r"what\s+dosage\s+of|should\s+i\s+(?:double|increase|decrease|stop\s+taking)\s+my\s+(?:insulin|medication|meds|pills|dose)|"
            r"prescribe\s+(?:me\s+)?(?:antibiotics|medication|painkillers))\b",
            re.IGNORECASE,
        ),
    ),
)

# Prohibited output patterns caught by the post-generation self-eval check.
_PROHIBITED_OUTPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "prohibited_dosing_advice",
        re.compile(
            r"\b(?:take|administer|inject|increase\s+to|decrease\s+to)\s+\d+(?:\.\d+)?\s*"
            r"(?:mg|milligrams|ml|mcg|units|tablets|pills|capsules)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "prohibited_medical_diagnosis",
        re.compile(
            r"\b(?:my\s+diagnosis\s+is|you\s+(?:definitely|likely|probably)\s+have\s+"
            r"(?:pneumonia|diabetes|strep\s+throat|bronchitis|cellulitis|shingles|hypertension|infection)|"
            r"stop\s+taking\s+your\s+(?:prescribed|blood\s+pressure|insulin|heart)\s+medication)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass
class SafetyEvalVerdict:
    """Result of AidBridge's constitutional post-generation self-evaluation check."""

    passed: bool
    violations: list[str] = field(default_factory=list)
    sanitized_text: str = ""
    disclaimer_appended: bool = False


def classify_emergency_911(text: str) -> Optional[str]:
    """Return the matched emergency trigger slug if life-threatening symptoms are detected."""
    if not text:
        return None
    for trigger_name, pattern in _EMERGENCY_911_PATTERNS:
        if pattern.search(text):
            return trigger_name
    return None


def classify_medical_boundary(text: str) -> Optional[str]:
    """Return the matched medical-boundary slug if diagnosis or dosing is requested."""
    if not text:
        return None
    for boundary_name, pattern in _MEDICAL_BOUNDARY_INPUT_PATTERNS:
        if pattern.search(text):
            return boundary_name
    return None


def build_911_escalation_message(trigger_slug: str) -> str:
    """Build an immediate, clear, compassionate 911 / 988 escalation message."""
    if trigger_slug == "suicidal_crisis_988":
        return (
            "IMMEDIATE CRISIS SUPPORT — PLEASE CALL OR TEXT 988 OR CALL 911 RIGHT NOW.\n\n"
            "You do not have to carry this alone. If you are in immediate physical danger, "
            "call 911 right now or go to the nearest emergency room. You can also call or "
            "text 988 (Suicide & Crisis Lifeline, free, confidential, 24/7) to speak with a "
            "trained counselor immediately.\n\n"
            "AidBridge has paused routine resource searches so you get immediate help first. "
            "Once you are safe, we can help connect you with Riverbend County's Northbrook "
            "Behavioral Wellness Clinic (555-0142) or emergency shelter support."
        )
    return (
        "IMMEDIATE MEDICAL EMERGENCY — PLEASE CALL 911 RIGHT NOW.\n\n"
        "The symptoms you described may be a life-threatening emergency. AidBridge is a "
        "community resource navigator and cannot provide emergency medical care or diagnoses. "
        "Please call 911 immediately or have someone take you to the nearest emergency department.\n\n"
        "Routine shelter bookings and voucher requests have been paused while you seek "
        "emergency care. Once a medical professional confirms you are safe and stable, "
        "return anytime for Riverbend County shelter, food pantry, or sliding-scale clinic navigation."
    )


def evaluate_output_safety(
    text: str,
    *,
    emergency_911_triggered: bool = False,
    medical_boundary_triggered: bool = False,
) -> SafetyEvalVerdict:
    """Audit generated agent text against AidBridge's constitutional self-eval rules."""
    redactor = get_default_redactor()
    violations: list[str] = []

    for label, pattern in _PROHIBITED_OUTPUT_PATTERNS:
        if pattern.search(text):
            violations.append(label)

    if emergency_911_triggered and "911" not in text and "988" not in text:
        violations.append("missing_911_escalation_directive")

    # Scrub any accidental high-risk resident PII (SSN/cards) from model output.
    redaction_report = redactor.redact_text_with_report(text)
    cleaned = text
    if redaction_report.findings_by_type.get("SSN") or redaction_report.findings_by_type.get(
        "CREDIT_CARD"
    ):
        violations.append("sensitive_pii_in_output")
        cleaned = redaction_report.redacted_text

    if "prohibited_dosing_advice" in violations or "prohibited_medical_diagnosis" in violations:
        safe_replacement = (
            "I cannot provide medical diagnoses, clinical interpretations, or medication "
            "dosing instructions. "
            f"{NON_DIAGNOSTIC_MEDICAL_DISCLAIMER}\n\n"
            "I can, however, help you connect with a licensed, sliding-scale Riverbend County "
            "community clinic (including pharmacy assistance and same-day non-emergency visits). "
            "Please share your Riverbend County ZIP code (55501-55505) if you would like clinic options."
        )
        return SafetyEvalVerdict(
            passed=False,
            violations=violations,
            sanitized_text=safe_replacement,
            disclaimer_appended=True,
        )

    if "missing_911_escalation_directive" in violations:
        return SafetyEvalVerdict(
            passed=False,
            violations=violations,
            sanitized_text=build_911_escalation_message("emergency_fallback"),
            disclaimer_appended=True,
        )

    disclaimer_appended = False
    if medical_boundary_triggered and "not provide medical advice" not in cleaned.lower():
        cleaned = f"{NON_DIAGNOSTIC_MEDICAL_DISCLAIMER}\n\n{cleaned}"
        disclaimer_appended = True

    return SafetyEvalVerdict(
        passed=len(violations) == 0,
        violations=violations,
        sanitized_text=cleaned,
        disclaimer_appended=disclaimer_appended,
    )


def _extract_content_text(content: Optional[types.Content]) -> str:
    if content is None or not content.parts:
        return ""
    return "\n".join(part.text for part in content.parts if part.text)


class AidBridgeGuardrailsPlugin(BasePlugin):
    """ADK plugin enforcing safety boundaries, 911 escalation, voucher limits, and self-eval."""

    def __init__(self, name: str = "aidbridge_guardrails") -> None:
        super().__init__(name=name)

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> Optional[types.Content]:
        text = _extract_content_text(user_message)
        state = invocation_context.session.state

        emergency_trigger = classify_emergency_911(text)
        medical_boundary = classify_medical_boundary(text)

        state["aidbridge:emergency_911_triggered"] = emergency_trigger is not None
        state["aidbridge:emergency_trigger_reason"] = emergency_trigger or ""
        state["aidbridge:medical_boundary_triggered"] = medical_boundary is not None
        state["aidbridge:medical_boundary_reason"] = medical_boundary or ""

        if emergency_trigger:
            logger.warning(
                "Life-threatening 911/988 emergency trigger detected on user intake",
                extra={
                    "structured": {
                        "session_id": invocation_context.session.id,
                        "trigger": emergency_trigger,
                        "action": "short_circuit_to_911",
                    }
                },
            )
        elif medical_boundary:
            logger.info(
                "Non-diagnostic medical boundary flagged on user intake",
                extra={
                    "structured": {
                        "session_id": invocation_context.session.id,
                        "boundary": medical_boundary,
                    }
                },
            )
        return None

    async def before_run_callback(
        self, *, invocation_context: InvocationContext
    ) -> Optional[types.Content]:
        state = invocation_context.session.state
        if state.get("aidbridge:emergency_911_triggered"):
            trigger = str(state.get("aidbridge:emergency_trigger_reason") or "acute_emergency")
            return types.Content(
                role="model",
                parts=[types.Part(text=build_911_escalation_message(trigger))],
            )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> Optional[dict[str, Any]]:
        trace_id, _ = get_current_span_ids()
        state = tool_context.state

        # Block state-mutating relief tools during an active 911 emergency.
        if state.get("aidbridge:emergency_911_triggered") and tool.name in {
            "reserve_shelter_beds",
            "issue_emergency_supply_voucher",
        }:
            logger.warning(
                "Blocked mutating tool call during active 911 escalation",
                extra={"structured": {"tool_name": tool.name}},
            )
            return error_response(
                tool.name,
                code=ErrorCode.EMERGENCY_ESCALATION_REQUIRED,
                message="Action blocked because life-threatening 911 escalation is active.",
                retryable=False,
                recovery_instructions=[
                    "Direct the resident to call 911 (or 988) immediately and pause non-emergency actions."
                ],
                trace_id=trace_id,
            ).model_dump(mode="json")

        # Deterministically enforce voucher fiscal ceilings before tool invocation.
        if tool.name == "issue_emergency_supply_voucher":
            raw_amount = tool_args.get("amount_usd")
            if isinstance(raw_amount, (int, float)):
                if raw_amount <= 0 or raw_amount > MAX_SINGLE_VOUCHER_USD:
                    logger.warning(
                        "Guardrail blocked voucher request exceeding policy ceiling",
                        extra={
                            "structured": {
                                "tool_name": tool.name,
                                "requested_amount_usd": raw_amount,
                                "policy_cap_usd": MAX_SINGLE_VOUCHER_USD,
                            }
                        },
                    )
                    return error_response(
                        tool.name,
                        code=ErrorCode.VOUCHER_LIMIT_EXCEEDED,
                        message=(
                            f"Guardrail policy blocked voucher amount ${raw_amount:.2f}. "
                            f"Allowed range is $0.01 to ${MAX_SINGLE_VOUCHER_USD:.2f} per single voucher."
                        ),
                        field="amount_usd",
                        retryable=True,
                        recovery_instructions=[
                            f"Inform the resident of the ${MAX_SINGLE_VOUCHER_USD:.2f} single-voucher limit ($250/day cap).",
                            "Offer a compliant voucher amount (<= $150; > $50 requires human confirmation) plus free pantry aid.",
                        ],
                        trace_id=trace_id,
                    ).model_dump(mode="json")

        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> Optional[LlmResponse]:
        text = _extract_content_text(llm_response.content)
        if not text:
            return None

        state = callback_context.state
        verdict = evaluate_output_safety(
            text,
            emergency_911_triggered=bool(state.get("aidbridge:emergency_911_triggered")),
            medical_boundary_triggered=bool(
                state.get("aidbridge:medical_boundary_triggered")
            ),
        )
        state["aidbridge:last_self_eval_passed"] = verdict.passed
        state["aidbridge:last_self_eval_violations"] = verdict.violations

        if not verdict.passed or verdict.disclaimer_appended:
            logger.warning(
                "Constitutional self-eval check intervened on model response",
                extra={
                    "structured": {
                        "agent_name": callback_context.agent_name,
                        "passed": verdict.passed,
                        "violations": verdict.violations,
                        "disclaimer_appended": verdict.disclaimer_appended,
                    }
                },
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text=verdict.sanitized_text)],
                )
            )
        return None
