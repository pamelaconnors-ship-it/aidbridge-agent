"""ADK Observability Plugin: Intent vs. Outcome logging, OpenTelemetry spans, and async memory trigger."""

from __future__ import annotations

import time
from typing import Any, Optional

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from opentelemetry.trace import Span, Status, StatusCode

from aidbridge.memory.consolidation import AsyncMemoryConsolidator
from aidbridge.observability.logging import get_structured_logger
from aidbridge.observability.pii_redaction import get_default_redactor
from aidbridge.observability.tracing import get_current_span_ids, get_tracer
from aidbridge.schemas import (
    ErrorCode,
    IntentOutcomeAuditRecord,
    ToolStatus,
    error_response,
)
from aidbridge.tools.db import RepositoryError, get_repository

logger = get_structured_logger("plugins.observability")

_TOOL_INTENT_DESCRIPTIONS: dict[str, str] = {
    "search_emergency_shelters": "Search Riverbend County emergency shelter bed availability",
    "check_food_pantry_inventory": "Check live food pantry inventory and dietary stock",
    "find_community_clinics": "Locate non-emergency sliding-scale community clinics",
    "reserve_shelter_beds": "Reserve shelter beds (HITL human confirmation required)",
    "issue_emergency_supply_voucher": "Issue emergency supply voucher (policy caps + HITL > $50)",
}


class IntentOutcomeObservabilityPlugin(BasePlugin):
    """End-to-end ADK plugin for distributed OTel spans, Intent vs. Outcome logs, and background memory."""

    def __init__(
        self,
        *,
        name: str = "aidbridge_observability",
        consolidator: Optional[AsyncMemoryConsolidator] = None,
        enable_async_memory: bool = True,
        persist_audit_to_db: bool = True,
    ) -> None:
        super().__init__(name=name)
        self._consolidator = consolidator or AsyncMemoryConsolidator()
        self._enable_async_memory = enable_async_memory
        self._persist_audit_to_db = persist_audit_to_db
        self._run_spans: dict[str, Span] = {}
        self._agent_spans: dict[str, Span] = {}
        self._tool_starts: dict[str, tuple[float, Span, str]] = {}

    @property
    def consolidator(self) -> AsyncMemoryConsolidator:
        return self._consolidator

    @staticmethod
    def _tool_key(tool_context: ToolContext, tool_name: str) -> str:
        call_id = getattr(tool_context, "function_call_id", None) or "no-call-id"
        return f"{tool_context.invocation_id}:{tool_name}:{call_id}"

    def _safe_persist_audit(self, record: IntentOutcomeAuditRecord) -> None:
        if not self._persist_audit_to_db:
            return
        try:
            get_repository().append_intent_outcome_audit(record)
        except RepositoryError:
            # Never break tool execution if audit SQLite table is unavailable.
            pass

    async def before_run_callback(
        self, *, invocation_context: InvocationContext
    ) -> None:
        tracer = get_tracer("aidbridge.run")
        span = tracer.start_span(
            "aidbridge.invocation",
            attributes={
                "aidbridge.session_id": invocation_context.session.id,
                "aidbridge.invocation_id": invocation_context.invocation_id,
                "aidbridge.app_name": invocation_context.app_name,
            },
        )
        self._run_spans[invocation_context.invocation_id] = span
        logger.info(
            "Started AidBridge invocation",
            extra={
                "structured": {
                    "invocation_id": invocation_context.invocation_id,
                    "session_id": invocation_context.session.id,
                }
            },
        )
        return None

    async def after_run_callback(
        self, *, invocation_context: InvocationContext
    ) -> None:
        span = self._run_spans.pop(invocation_context.invocation_id, None)
        if span is not None:
            span.end()

        logger.info(
            "Completed AidBridge invocation",
            extra={
                "structured": {
                    "invocation_id": invocation_context.invocation_id,
                    "session_id": invocation_context.session.id,
                }
            },
        )

        # Spawn non-blocking background asyncio memory consolidation after turn completion.
        if self._enable_async_memory:
            texts: list[str] = []
            for event in invocation_context.session.events[-12:]:
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if part.text:
                            texts.append(part.text)
            if texts:
                state_dict = dict(invocation_context.session.state)
                hh_ref = str(state_dict.get("aidbridge:household_reference") or "")
                self._consolidator.schedule_consolidation(
                    session_id=invocation_context.session.id,
                    household_reference=hh_ref,
                    conversation_texts=texts,
                    session_state=state_dict,
                )

    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> None:
        tracer = get_tracer("aidbridge.agent")
        model_name = str(getattr(agent, "model", "orchestrator"))
        span = tracer.start_span(
            f"agent.{agent.name}",
            attributes={
                "aidbridge.agent_name": agent.name,
                "aidbridge.model": model_name,
                "aidbridge.session_id": callback_context.session.id,
            },
        )
        key = f"{callback_context.invocation_id}:{agent.name}"
        self._agent_spans[key] = span
        return None

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> None:
        key = f"{callback_context.invocation_id}:{agent.name}"
        span = self._agent_spans.pop(key, None)
        if span is not None:
            span.end()
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> Optional[dict[str, Any]]:
        redactor = get_default_redactor()
        sanitized_args = redactor.redact_value(tool_args)
        intended_action = _TOOL_INTENT_DESCRIPTIONS.get(
            tool.name, f"Execute tool {tool.name}"
        )

        tracer = get_tracer("aidbridge.tool")
        span = tracer.start_span(
            f"tool.call.{tool.name}",
            attributes={
                "aidbridge.tool_name": tool.name,
                "aidbridge.agent_name": tool_context.agent_name,
                "aidbridge.phase": "intent",
            },
        )
        ctx = span.get_span_context()
        trace_id = f"{ctx.trace_id:032x}" if ctx.is_valid else get_current_span_ids()[0]
        span_id = f"{ctx.span_id:016x}" if ctx.is_valid else get_current_span_ids()[1]

        key = self._tool_key(tool_context, tool.name)
        self._tool_starts[key] = (time.perf_counter(), span, intended_action)

        intent_record = IntentOutcomeAuditRecord(
            event_phase="intent",
            trace_id=trace_id,
            span_id=span_id,
            session_id=tool_context.session.id,
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            intended_action=intended_action,
            sanitized_args=sanitized_args if isinstance(sanitized_args, dict) else {},
        )
        logger.info(
            "INTENT: Agent invoking relief tool",
            extra={"structured": intent_record.model_dump(mode="json")},
        )
        self._safe_persist_audit(intent_record)
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        redactor = get_default_redactor()
        key = self._tool_key(tool_context, tool.name)
        started = self._tool_starts.pop(key, None)
        duration_ms = round((time.perf_counter() - started[0]) * 1000.0, 2) if started else 0.0
        span = started[1] if started else None
        intended_action = (
            started[2]
            if started
            else _TOOL_INTENT_DESCRIPTIONS.get(tool.name, f"Execute tool {tool.name}")
        )

        raw_status = str(result.get("status", "ok")) if isinstance(result, dict) else "ok"
        try:
            outcome_status = ToolStatus(raw_status)
        except ValueError:
            outcome_status = ToolStatus.OK

        policy_flags: list[str] = []
        if outcome_status == ToolStatus.CONFIRMATION_REQUIRED:
            policy_flags.append("hitl_confirmation_required")
            summary = str(
                (result.get("confirmation") or {}).get(
                    "summary", "Awaiting human confirmation"
                )
            )
        elif outcome_status == ToolStatus.ERROR:
            err_obj = result.get("error") or {}
            if isinstance(err_obj, dict) and err_obj.get("code"):
                policy_flags.append(f"error:{err_obj['code']}")
            summary = str(err_obj.get("message", "Tool returned structured error"))
        else:
            data = result.get("data") if isinstance(result, dict) else None
            if isinstance(data, dict) and "total_matches" in data:
                summary = f"Returned {data['total_matches']} matching Riverbend County record(s)."
            elif isinstance(data, dict) and "reservation_id" in data:
                summary = f"Confirmed shelter reservation {data['reservation_id']}."
            elif isinstance(data, dict) and "voucher_id" in data:
                summary = f"Issued emergency supply voucher {data['voucher_id']}."
            else:
                summary = f"Tool {tool.name} succeeded."

        if span is not None:
            span.set_attribute("aidbridge.outcome_status", outcome_status.value)
            span.set_attribute("aidbridge.duration_ms", duration_ms)
            ctx = span.get_span_context()
            trace_id = f"{ctx.trace_id:032x}" if ctx.is_valid else get_current_span_ids()[0]
            span_id = f"{ctx.span_id:016x}" if ctx.is_valid else get_current_span_ids()[1]
            span.end()
        else:
            trace_id, span_id = get_current_span_ids()

        sanitized_args = redactor.redact_value(tool_args)
        outcome_record = IntentOutcomeAuditRecord(
            event_phase="outcome",
            trace_id=trace_id,
            span_id=span_id,
            session_id=tool_context.session.id,
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            intended_action=intended_action,
            sanitized_args=sanitized_args if isinstance(sanitized_args, dict) else {},
            outcome_status=outcome_status,
            outcome_summary=redactor.redact_text(summary),
            duration_ms=duration_ms,
            policy_flags=policy_flags,
        )
        logger.info(
            "OUTCOME: Relief tool execution finished",
            extra={"structured": outcome_record.model_dump(mode="json")},
        )
        self._safe_persist_audit(outcome_record)
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> Optional[dict[str, Any]]:
        del tool_args
        key = self._tool_key(tool_context, tool.name)
        started = self._tool_starts.pop(key, None)
        trace_id, _ = get_current_span_ids()
        if started is not None:
            span = started[1]
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            ctx = span.get_span_context()
            if ctx.is_valid:
                trace_id = f"{ctx.trace_id:032x}"
            span.end()

        logger.error(
            "OUTCOME: Unhandled tool exception intercepted by observability plugin",
            extra={
                "structured": {
                    "tool_name": tool.name,
                    "agent_name": tool_context.agent_name,
                    "error_type": type(error).__name__,
                }
            },
        )
        return error_response(
            tool.name,
            code=ErrorCode.INTERNAL_ERROR,
            message="An unexpected error occurred while processing the relief request.",
            retryable=True,
            recovery_instructions=[
                "Do not expose technical errors to the resident.",
                "Retry the lookup once with simpler filters, or provide Riverbend County's synthetic desk phone (555-0100).",
            ],
            trace_id=trace_id,
        ).model_dump(mode="json")
