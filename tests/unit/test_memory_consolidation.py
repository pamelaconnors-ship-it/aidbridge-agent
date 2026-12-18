"""Unit tests for persistent SQLite sessions, event compaction, async memory, and Intent/Outcome plugin."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from google.adk.events.event import Event
from google.genai import types

from aidbridge.config import AidBridgeSettings
from aidbridge.memory import (
    AsyncMemoryConsolidator,
    PiiSafeEventSummarizer,
    build_compaction_config,
    create_session_service,
)
from aidbridge.observability.tracing import configure_tracing
from aidbridge.plugins.observability import IntentOutcomeObservabilityPlugin
from aidbridge.tools import ReliefDatabaseRepository, set_repository_for_testing
from scripts.seed_synthetic_data import seed_database


class TestMemoryCompactionAndObservability(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._base = Path(self._tmpdir.name)
        self._db = self._base / "memory_test.db"
        seed_database(self._db, allowed_base=self._base)
        self._repo = ReliefDatabaseRepository(self._db, allowed_base=self._base)
        set_repository_for_testing(self._repo)

    def tearDown(self) -> None:
        set_repository_for_testing(None)
        self._tmpdir.cleanup()

    def test_sqlite_persistent_session_service_roundtrip(self) -> None:
        settings = AidBridgeSettings(
            data_dir=self._base,
            db_path=self._db,
            session_db_path=self._base / "sessions_test.db",
            session_backend="sqlite",
        )
        svc = create_session_service(settings, allowed_base=self._base)

        async def _roundtrip() -> None:
            created = await svc.create_session(
                app_name="aidbridge",
                user_id="resident-1",
                session_id="sess-persist-1",
                state={"aidbridge:zip": "55501"},
            )
            fetched = await svc.get_session(
                app_name="aidbridge",
                user_id="resident-1",
                session_id=created.id,
            )
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.state["aidbridge:zip"], "55501")  # type: ignore[union-attr]

        asyncio.run(_roundtrip())
        self.assertTrue((self._base / "sessions_test.db").is_file())

    def test_events_compaction_config_and_pii_safe_summarizer(self) -> None:
        cfg = build_compaction_config(use_llm=False)
        self.assertEqual(cfg.compaction_interval, 4)
        self.assertEqual(cfg.overlap_size, 1)
        self.assertIsInstance(cfg.summarizer, PiiSafeEventSummarizer)

        events = [
            Event(
                author="user",
                invocation_id="inv-1",
                content=types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            text=(
                                "My email is private.resident@example.org and SSN is 123-45-6789. "
                                "We need halal food and wheelchair shelter in 55501."
                            )
                        )
                    ],
                ),
            ),
            Event(
                author="shelter_search_agent",
                invocation_id="inv-1",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text="Northbrook Haven Family Shelter (SHL-001) has 14 beds available."
                        )
                    ],
                ),
            ),
        ]

        compacted = asyncio.run(cfg.summarizer.maybe_summarize_events(events=events))  # type: ignore[union-attr]
        self.assertIsNotNone(compacted)
        summary_text = compacted.actions.compaction.compacted_content.parts[0].text  # type: ignore[union-attr,index]
        self.assertNotIn("private.resident@example.org", summary_text)
        self.assertNotIn("123-45-6789", summary_text)
        self.assertIn("SHL-001", summary_text)

    def test_async_non_blocking_memory_consolidation_scrubs_pii_and_persists(self) -> None:
        consolidator = AsyncMemoryConsolidator(repository=self._repo)

        async def _run_bg() -> None:
            task = consolidator.schedule_consolidation(
                session_id="sess-bg-99",
                household_reference="HH-BG-0099",
                conversation_texts=[
                    "Resident (email resident@example.org, phone 555-999-1212, address 100 Pine Street) "
                    "needs wheelchair accessible shelter with pets in 55504, halal groceries, Spanish support.",
                    "Confirmed reservation RES-ABCD1234 and follow-up clinic check-in requested.",
                ],
            )
            # Non-blocking: schedule_consolidation returned a Task immediately
            self.assertIsNotNone(task)
            results = await consolidator.flush(timeout_seconds=5.0)
            self.assertEqual(len(results), 1)
            self.assertIsNotNone(results[0])

        asyncio.run(_run_bg())

        saved = self._repo.get_consolidated_memories("HH-BG-0099")
        self.assertEqual(len(saved), 1)
        rec = saved[0]
        self.assertEqual(rec.zip_code.value, "55504")  # type: ignore[union-attr]
        self.assertIn("wheelchair_accessible", rec.persistent_preferences)
        self.assertIn("halal", rec.persistent_preferences)
        self.assertIn("pets_allowed", rec.persistent_preferences)
        self.assertIn("preferred_language:Spanish", rec.persistent_preferences)
        self.assertIn("RES-ABCD1234", rec.completed_actions)
        self.assertTrue(rec.pii_redacted)

        # Ensure raw PII never entered the SQLite table
        with sqlite3.connect(self._db) as conn:
            raw_row = conn.execute(
                "SELECT persistent_preferences_json, open_needs_json FROM consolidated_memories WHERE household_reference = ?",
                ("HH-BG-0099",),
            ).fetchone()
            blob = " ".join(raw_row)
            self.assertNotIn("resident@example.org", blob)
            self.assertNotIn("555-999-1212", blob)
            self.assertNotIn("100 Pine Street", blob)

    def test_intent_vs_outcome_plugin_emits_spans_and_audit_rows(self) -> None:
        exporter = configure_tracing(exporter_mode="memory", force_reconfigure=True)
        plugin = IntentOutcomeObservabilityPlugin(
            enable_async_memory=False,
            persist_audit_to_db=True,
        )
        fake_tool = SimpleNamespace(name="search_emergency_shelters")
        fake_ctx = SimpleNamespace(
            agent_name="shelter_search_agent",
            invocation_id="inv-obs-1",
            function_call_id="fc-1",
            session=SimpleNamespace(id="sess-obs-1"),
        )

        async def _simulate() -> None:
            await plugin.before_tool_callback(
                tool=fake_tool,
                tool_args={"zip_code": "55501", "resident_email": "leak@example.org"},
                tool_context=fake_ctx,
            )
            await plugin.after_tool_callback(
                tool=fake_tool,
                tool_args={"zip_code": "55501", "resident_email": "leak@example.org"},
                tool_context=fake_ctx,
                result={"status": "ok", "data": {"total_matches": 2}},
            )

        asyncio.run(_simulate())

        with sqlite3.connect(self._db) as conn:
            rows = conn.execute(
                "SELECT event_phase, sanitized_args_json, outcome_status, outcome_summary "
                "FROM audit_intent_outcome_log WHERE session_id = ? ORDER BY id ASC",
                ("sess-obs-1",),
            ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "intent")
        self.assertEqual(rows[1][0], "outcome")
        self.assertEqual(rows[1][2], "ok")
        self.assertNotIn("leak@example.org", rows[0][1])
        self.assertNotIn("leak@example.org", rows[1][1])

        span_names = [s.name for s in exporter.get_finished_spans()]  # type: ignore[union-attr]
        self.assertIn("tool.call.search_emergency_shelters", span_names)


if __name__ == "__main__":
    unittest.main()
