"""Non-blocking background asyncio memory consolidation with active PII scrubbing."""

from __future__ import annotations

import asyncio
import re
import secrets
import string
from datetime import datetime, timezone
from typing import Any, Optional

from aidbridge.observability.logging import get_structured_logger
from aidbridge.observability.pii_redaction import PiiRedactor, get_default_redactor
from aidbridge.observability.tracing import traced_span
from aidbridge.schemas import (
    VALID_RIVERBEND_ZIPS,
    AccessibilityFeature,
    ConsolidatedMemoryRecord,
    DietaryOption,
    RiverbendZip,
)
from aidbridge.tools.db import ReliefDatabaseRepository, get_repository

logger = get_structured_logger("memory.consolidation")

_CODE_ALPHABET = string.ascii_uppercase + string.digits
_ZIP_RE = re.compile(r"\b(5550[1-5])\b")
_ACTION_ID_RE = re.compile(r"\b(?:RES|VCH)-[A-Z0-9]{8}\b")
_HOUSEHOLD_REF_RE = re.compile(r"\b(HH-[A-Za-z0-9_-]{2,40})\b")

_LANGUAGE_KEYWORDS: tuple[str, ...] = (
    "Spanish",
    "Arabic",
    "ASL",
    "Mandarin",
    "Vietnamese",
)


class AsyncMemoryConsolidator:
    """Consolidates durable non-PII household relief preferences in a background asyncio task.

    Guarantees:
    - Non-blocking: `schedule_consolidation(...)` returns immediately after spawning an
      `asyncio.Task` on the running event loop without delaying the resident's response.
    - Managed task lifecycle: active tasks are held in a strong-reference set (preventing
      premature GC) and can be drained cleanly via `await flush()`.
    - Active PII scrubbing: every text fragment is passed through `PiiRedactor` BEFORE
      extracting open needs or saving to SQLite.
    """

    def __init__(
        self,
        *,
        repository: Optional[ReliefDatabaseRepository] = None,
        redactor: Optional[PiiRedactor] = None,
    ) -> None:
        self._repository = repository
        self._redactor = redactor
        self._pending_tasks: set[asyncio.Task[Optional[ConsolidatedMemoryRecord]]] = set()

    @property
    def pending_count(self) -> int:
        return len(self._pending_tasks)

    def _extract_record(
        self,
        *,
        session_id: str,
        household_reference: str,
        conversation_texts: list[str],
        session_state: Optional[dict[str, Any]] = None,
    ) -> ConsolidatedMemoryRecord:
        redactor = self._redactor or get_default_redactor()
        redacted_texts = [redactor.redact_text(t) for t in conversation_texts if t]
        combined = "\n".join(redacted_texts)
        combined_lower = combined.lower()

        # Extract validated Riverbend County ZIP code if mentioned.
        zip_code: Optional[RiverbendZip] = None
        zip_match = _ZIP_RE.search(combined)
        if zip_match and zip_match.group(1) in VALID_RIVERBEND_ZIPS:
            zip_code = RiverbendZip(zip_match.group(1))

        # Extract durable non-PII preferences (accessibility, dietary, pets, language).
        preferences: list[str] = []
        for feature in AccessibilityFeature:
            phrase = feature.value.replace("_", " ")
            if feature.value in combined_lower or phrase in combined_lower:
                preferences.append(feature.value)
        for diet in DietaryOption:
            phrase = diet.value.replace("_", " ")
            if diet.value in combined_lower or phrase in combined_lower:
                preferences.append(diet.value)
        if any(w in combined_lower for w in ("pet", "dog", "cat", "service animal")):
            preferences.append("pets_allowed")
        if "delivery" in combined_lower or "homebound" in combined_lower:
            preferences.append("requires_delivery")
        for lang in _LANGUAGE_KEYWORDS:
            if lang.lower() in combined_lower:
                preferences.append(f"preferred_language:{lang}")

        completed_actions = list(dict.fromkeys(_ACTION_ID_RE.findall(combined)))

        open_needs: list[str] = []
        if "confirmation_required" in combined_lower or "confirm" in combined_lower:
            open_needs.append("Pending human confirmation for shelter reservation or voucher > $50")
        if "follow-up" in combined_lower or "follow up" in combined_lower:
            open_needs.append("Follow-up community clinic or pantry check-in requested")
        if session_state and session_state.get("aidbridge:open_needs"):
            raw_needs = session_state["aidbridge:open_needs"]
            if isinstance(raw_needs, list):
                for item in raw_needs:
                    open_needs.append(redactor.redact_text(str(item)))

        # Resolve safe pseudonymized household reference.
        resolved_hh = household_reference
        if not resolved_hh or not _HOUSEHOLD_REF_RE.fullmatch(resolved_hh):
            found = _HOUSEHOLD_REF_RE.search(combined)
            if found:
                resolved_hh = found.group(1)
            else:
                safe_suffix = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:24] or "ANON"
                resolved_hh = f"HH-{safe_suffix}"

        memory_id = "MEM-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
        return ConsolidatedMemoryRecord(
            memory_id=memory_id,
            session_id=session_id,
            household_reference=resolved_hh,
            zip_code=zip_code,
            persistent_preferences=list(dict.fromkeys(preferences))[:15],
            completed_actions=completed_actions[:20],
            open_needs=list(dict.fromkeys(open_needs))[:15],
            pii_redacted=True,
            consolidated_at_utc=datetime.now(timezone.utc).replace(microsecond=0),
        )

    async def consolidate_now(
        self,
        *,
        session_id: str,
        household_reference: str,
        conversation_texts: list[str],
        session_state: Optional[dict[str, Any]] = None,
    ) -> ConsolidatedMemoryRecord:
        """Run PII-redacted consolidation and persist to SQLite off the main event loop."""
        with traced_span(
            "memory.async_consolidation",
            attributes={"aidbridge.session_id": session_id},
        ):
            record = self._extract_record(
                session_id=session_id,
                household_reference=household_reference,
                conversation_texts=conversation_texts,
                session_state=session_state,
            )
            repo = self._repository or get_repository()
            await asyncio.to_thread(repo.save_consolidated_memory, record)
            logger.info(
                "Background memory consolidation completed",
                extra={
                    "structured": {
                        "memory_id": record.memory_id,
                        "session_id": record.session_id,
                        "household_reference": record.household_reference,
                        "preferences_count": len(record.persistent_preferences),
                        "completed_actions_count": len(record.completed_actions),
                        "pii_redacted": True,
                    }
                },
            )
            return record

    def schedule_consolidation(
        self,
        *,
        session_id: str,
        household_reference: str,
        conversation_texts: list[str],
        session_state: Optional[dict[str, Any]] = None,
    ) -> Optional[asyncio.Task[Optional[ConsolidatedMemoryRecord]]]:
        """Spawn a non-blocking background asyncio task to consolidate session memory."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "No running asyncio event loop; skipped background memory consolidation",
                extra={"structured": {"session_id": session_id}},
            )
            return None

        async def _guarded_task() -> Optional[ConsolidatedMemoryRecord]:
            try:
                return await self.consolidate_now(
                    session_id=session_id,
                    household_reference=household_reference,
                    conversation_texts=conversation_texts,
                    session_state=session_state,
                )
            except Exception as exc:
                logger.error(
                    "Background memory consolidation task failed",
                    extra={
                        "structured": {
                            "session_id": session_id,
                            "error_type": type(exc).__name__,
                        }
                    },
                )
                return None

        task: asyncio.Task[Optional[ConsolidatedMemoryRecord]] = loop.create_task(
            _guarded_task(),
            name=f"aidbridge-memory-consolidate-{session_id[:16]}",
        )
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return task

    async def flush(self, timeout_seconds: float = 5.0) -> list[Optional[ConsolidatedMemoryRecord]]:
        """Await all in-flight background consolidation tasks (for clean shutdown/tests)."""
        if not self._pending_tasks:
            return []
        tasks = list(self._pending_tasks)
        done, pending = await asyncio.wait(tasks, timeout=timeout_seconds)
        for p in pending:
            p.cancel()
        results: list[Optional[ConsolidatedMemoryRecord]] = []
        for task in done:
            if not task.cancelled() and task.exception() is None:
                results.append(task.result())
        return results
