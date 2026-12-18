"""History compaction via ADK `EventsCompactionConfig` with active PII scrubbing."""

from __future__ import annotations

import os
from typing import Optional

from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.base_events_summarizer import BaseEventsSummarizer
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions, EventCompaction
from google.adk.models.google_llm import Gemini
from google.genai.types import Content, Part

from aidbridge.config import AidBridgeSettings, get_settings
from aidbridge.observability.logging import get_structured_logger
from aidbridge.observability.pii_redaction import PiiRedactor, get_default_redactor
from aidbridge.observability.tracing import traced_span

logger = get_structured_logger("memory.compaction")

_COMPACTION_PROMPT_TEMPLATE: str = (
    "You are compacting a Riverbend County community relief session history. "
    "Summarize the resident's relief needs, validated Riverbend ZIP (55501-55505), "
    "accessibility/dietary constraints, exact tool names called, confirmed reservation "
    "or voucher IDs, and unresolved questions. "
    "CRITICAL RULES: "
    "1. State the resident's preferred language on line 1. "
    "2. NEVER include raw resident PII (emails, personal phone numbers, street addresses, SSNs). "
    "3. Preserve exact tool names and Riverbend facility IDs (SHL-###, FPT-###, CLN-###).\n\n"
    "{conversation_history}"
)


class PiiSafeEventSummarizer(BaseEventsSummarizer):
    """Sliding-window ADK event summarizer that scrubs PII before and after compaction.

    Uses ADK's `LlmEventSummarizer` (routed to the fast Flash-tier Gemini model) when
    API credentials are configured, and cleanly falls back to a deterministic PII-redacted
    extractive summary during offline testing or transient LLM outages.
    """

    def __init__(
        self,
        *,
        fast_model: str = "gemini-3.5-flash-lite",
        redactor: Optional[PiiRedactor] = None,
        use_llm: bool = True,
        max_extractive_lines: int = 12,
    ) -> None:
        self._fast_model = fast_model
        self._redactor = redactor
        self._use_llm = use_llm
        self._max_extractive_lines = max_extractive_lines
        self._llm_summarizer: Optional[LlmEventSummarizer] = None

    def _get_llm_summarizer(self) -> Optional[LlmEventSummarizer]:
        if not self._use_llm:
            return None
        has_creds = bool(
            os.getenv("GOOGLE_API_KEY")
            or os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true"}
        )
        if not has_creds:
            return None
        if self._llm_summarizer is None:
            self._llm_summarizer = LlmEventSummarizer(
                llm=Gemini(model=self._fast_model),
                prompt_template=_COMPACTION_PROMPT_TEMPLATE,
            )
        return self._llm_summarizer

    def _deterministic_summary_text(
        self, events: list[Event], redactor: PiiRedactor
    ) -> str:
        """Build a concise, PII-scrubbed deterministic sliding-window summary."""
        lines: list[str] = ["Compacted AidBridge Session Summary (PII-Redacted):"]
        tools_called: list[str] = []

        for event in events:
            if not (event.content and event.content.parts):
                continue
            for part in event.content.parts:
                if part.text:
                    clean_snippet = redactor.redact_text(part.text).strip()
                    if clean_snippet:
                        truncated = (
                            clean_snippet[:220] + "..."
                            if len(clean_snippet) > 220
                            else clean_snippet
                        )
                        lines.append(f"- {event.author}: {truncated}")
                if part.function_call and part.function_call.name:
                    tools_called.append(part.function_call.name)

        if len(lines) > self._max_extractive_lines + 1:
            kept = lines[:1] + lines[-self._max_extractive_lines :]
            lines = kept

        if tools_called:
            unique_tools = ", ".join(dict.fromkeys(tools_called))
            lines.append(f"Tools invoked in compacted window: {unique_tools}")

        return "\n".join(lines)

    async def maybe_summarize_events(
        self, *, events: list[Event]
    ) -> Optional[Event]:
        """Compact a sliding window of ADK events with mandatory PII redaction."""
        if not events:
            return None

        redactor = self._redactor or get_default_redactor()
        with traced_span(
            "memory.events_compaction",
            attributes={"aidbridge.compacted_event_count": len(events)},
        ):
            llm_summarizer = self._get_llm_summarizer()
            compacted_event: Optional[Event] = None

            if llm_summarizer is not None:
                try:
                    compacted_event = await llm_summarizer.maybe_summarize_events(
                        events=events
                    )
                except Exception as exc:
                    logger.warning(
                        "LLM event compaction failed; falling back to deterministic PII-safe summary",
                        extra={"structured": {"error_type": type(exc).__name__}},
                    )

            if compacted_event is not None and compacted_event.actions.compaction:
                # Defense-in-depth: scrub any PII from LLM-produced compacted content.
                compacted_content = compacted_event.actions.compaction.compacted_content
                if compacted_content and compacted_content.parts:
                    for part in compacted_content.parts:
                        if part.text:
                            part.text = redactor.redact_text(part.text)
                logger.info(
                    "Compacted session history using LLM summarizer",
                    extra={"structured": {"events_compacted": len(events)}},
                )
                return compacted_event

            summary_text = self._deterministic_summary_text(events, redactor)
            compacted_content = Content(
                role="model",
                parts=[Part(text=summary_text)],
            )
            compaction = EventCompaction(
                start_timestamp=events[0].timestamp,
                end_timestamp=events[-1].timestamp,
                compacted_content=compacted_content,
            )
            logger.info(
                "Compacted session history using deterministic PII-safe summarizer",
                extra={"structured": {"events_compacted": len(events)}},
            )
            return Event(
                author="user",
                actions=EventActions(compaction=compaction),
                invocation_id=Event.new_id(),
            )


def build_compaction_config(
    settings: Optional[AidBridgeSettings] = None,
    *,
    use_llm: bool = True,
) -> EventsCompactionConfig:
    """Build ADK `EventsCompactionConfig` for sliding-window history compaction."""
    cfg = settings or get_settings()
    summarizer = PiiSafeEventSummarizer(
        fast_model=cfg.fast_model,
        use_llm=use_llm,
    )
    return EventsCompactionConfig(
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
        summarizer=summarizer,
    )
