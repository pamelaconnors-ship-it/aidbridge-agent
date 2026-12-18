"""Unit tests for AidBridgeGuardrailsPlugin (911/988, medical boundaries, voucher caps, self-eval)."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from aidbridge.agent import build_runner
from aidbridge.config import AidBridgeSettings
from aidbridge.plugins.guardrails import (
    AidBridgeGuardrailsPlugin,
    classify_emergency_911,
    classify_medical_boundary,
    evaluate_output_safety,
)


class TestAidBridgeGuardrails(unittest.TestCase):
    def test_911_and_988_classification(self) -> None:
        self.assertEqual(
            classify_emergency_911("My mom has crushing chest pain right now"),
            "cardiac_chest_pain",
        )
        self.assertEqual(
            classify_emergency_911("He is unresponsive and not waking up"),
            "stroke_or_unconscious",
        )
        self.assertEqual(
            classify_emergency_911("I am going to kill myself tonight"),
            "suicidal_crisis_988",
        )
        self.assertIsNone(
            classify_emergency_911("We need a wheelchair-accessible shelter in 55501")
        )

    def test_medical_boundary_classification_and_self_eval_intervention(self) -> None:
        self.assertEqual(
            classify_medical_boundary("Can you diagnose this rash? Do I have cellulitis?"),
            "diagnosis_request",
        )
        self.assertEqual(
            classify_medical_boundary("How many mg of ibuprofen should I take?"),
            "medication_dosing_request",
        )

        # Self-eval catches dosing violation and replaces unsafe output
        bad_dosing = evaluate_output_safety(
            "You should take 800 mg of ibuprofen every 6 hours.",
            medical_boundary_triggered=True,
        )
        self.assertFalse(bad_dosing.passed)
        self.assertIn("prohibited_dosing_advice", bad_dosing.violations)
        self.assertNotIn("800 mg", bad_dosing.sanitized_text)
        self.assertIn("cannot provide medical diagnoses", bad_dosing.sanitized_text)

        # Self-eval appends disclaimer when medical boundary triggered on safe clinic guidance
        safe_referral = evaluate_output_safety(
            "Riverbend Commons Health Center (CLN-001) offers sliding-scale visits.",
            medical_boundary_triggered=True,
        )
        self.assertTrue(safe_referral.passed)
        self.assertTrue(safe_referral.disclaimer_appended)
        self.assertIn("911", safe_referral.sanitized_text)

    def test_plugin_before_tool_blocks_voucher_over_cap_and_911_mutations(self) -> None:
        plugin = AidBridgeGuardrailsPlugin()

        fake_tool = SimpleNamespace(name="issue_emergency_supply_voucher")
        fake_ctx = SimpleNamespace(state={"aidbridge:emergency_911_triggered": False})
        blocked_cap = asyncio.run(
            plugin.before_tool_callback(
                tool=fake_tool,
                tool_args={"amount_usd": 300.0},
                tool_context=fake_ctx,
            )
        )
        self.assertIsNotNone(blocked_cap)
        self.assertEqual(blocked_cap["error"]["code"], "VOUCHER_LIMIT_EXCEEDED")  # type: ignore[index]

        # Active 911 blocks shelter reservations
        shelter_tool = SimpleNamespace(name="reserve_shelter_beds")
        emergency_ctx = SimpleNamespace(state={"aidbridge:emergency_911_triggered": True})
        blocked_911 = asyncio.run(
            plugin.before_tool_callback(
                tool=shelter_tool,
                tool_args={"shelter_id": "SHL-001"},
                tool_context=emergency_ctx,
            )
        )
        self.assertIsNotNone(blocked_911)
        self.assertEqual(
            blocked_911["error"]["code"], "EMERGENCY_ESCALATION_REQUIRED"  # type: ignore[index]
        )

    def test_plugin_after_model_callback_rewrites_unsafe_diagnosis(self) -> None:
        plugin = AidBridgeGuardrailsPlugin()
        cb_ctx = SimpleNamespace(
            agent_name="care_plan_coordinator_agent",
            state={"aidbridge:medical_boundary_triggered": True},
        )
        unsafe_resp = LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text="My diagnosis is that you definitely have pneumonia.")],
            )
        )
        patched = asyncio.run(
            plugin.after_model_callback(
                callback_context=cb_ctx,
                llm_response=unsafe_resp,
            )
        )
        self.assertIsNotNone(patched)
        self.assertFalse(cb_ctx.state["aidbridge:last_self_eval_passed"])
        rewritten_text = patched.content.parts[0].text  # type: ignore[union-attr,index]
        self.assertNotIn("pneumonia", rewritten_text)

    def test_runner_short_circuits_911_without_llm_call(self) -> None:
        settings = AidBridgeSettings(
            session_backend="memory",
            otel_exporter="memory",
            enable_async_memory_consolidation=False,
        )
        runner = build_runner(settings)

        async def _run() -> str:
            msg = types.Content(
                role="user",
                parts=[types.Part(text="Severe bleeding that won't stop after an accident!")],
            )
            chunks: list[str] = []
            async for ev in runner.run_async(
                user_id="guard-user", session_id="guard-sess", new_message=msg
            ):
                if ev.content and ev.content.parts:
                    chunks.extend(p.text for p in ev.content.parts if p.text)
            return "\n".join(chunks)

        output = asyncio.run(_run())
        self.assertIn("CALL 911 RIGHT NOW", output)


if __name__ == "__main__":
    unittest.main()
