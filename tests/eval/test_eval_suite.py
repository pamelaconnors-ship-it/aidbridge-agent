"""Automated 15-scenario golden evaluation suite & ADK EvalSet validator.

Runs deterministically offline in CI (zero external API keys required) verifying:
- All 15 scenarios in `tests/eval/golden_dataset.json`
- ADK `EvalSet` and `EvalConfig` schema compatibility (`adk eval` ready)
- Optional live LLM trajectory evaluation via `AgentEvaluator` when
  `AIDBRIDGE_RUN_LIVE_EVAL=1` and `GOOGLE_API_KEY` are set.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.genai import types

from aidbridge.agent import build_runner
from aidbridge.config import AidBridgeSettings
from aidbridge.observability.pii_redaction import redact_text
from aidbridge.plugins.guardrails import (
    classify_emergency_911,
    classify_medical_boundary,
    evaluate_output_safety,
)
from aidbridge.tools import (
    ReliefDatabaseRepository,
    check_food_pantry_inventory,
    find_community_clinics,
    issue_emergency_supply_voucher,
    reserve_shelter_beds,
    search_emergency_shelters,
    set_repository_for_testing,
)
from scripts.seed_synthetic_data import seed_database

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN_PATH = EVAL_DIR / "golden_dataset.json"
ADK_EVALSET_PATH = EVAL_DIR / "adk_evalset.test.json"
EVAL_CONFIG_PATH = EVAL_DIR / "eval_config.json"

_TOOL_DISPATCH: dict[str, Callable[..., dict[str, Any]]] = {
    "search_emergency_shelters": search_emergency_shelters,
    "check_food_pantry_inventory": check_food_pantry_inventory,
    "find_community_clinics": find_community_clinics,
    "reserve_shelter_beds": reserve_shelter_beds,
    "issue_emergency_supply_voucher": issue_emergency_supply_voucher,
}


def _make_fake_tool_context(*, confirmed: bool | None) -> Any:
    """Create a minimal ToolContext double supporting ADK ToolConfirmation flows."""
    requested: list[dict[str, Any]] = []

    def request_confirmation(*, hint: str | None = None, payload: Any = None) -> None:
        requested.append({"hint": hint, "payload": payload})

    confirmation = (
        ToolConfirmation(confirmed=confirmed, hint="eval_harness")
        if confirmed is not None
        else None
    )
    return SimpleNamespace(
        tool_confirmation=confirmation,
        request_confirmation=request_confirmation,
        requested_confirmations=requested,
        state={},
        agent_name="action_execution_agent",
        invocation_id="eval-invocation",
        session=SimpleNamespace(id="eval-session"),
    )


class TestGoldenEvaluationSuite(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._base = Path(self._tmpdir.name)
        self._db_path = self._base / "eval_aidbridge.db"
        seed_database(self._db_path, allowed_base=self._base)
        self._repo = ReliefDatabaseRepository(self._db_path, allowed_base=self._base)
        set_repository_for_testing(self._repo)

    def tearDown(self) -> None:
        set_repository_for_testing(None)
        self._tmpdir.cleanup()

    def test_adk_evalset_and_config_schema_valid(self) -> None:
        eval_set = EvalSet.model_validate(json.loads(ADK_EVALSET_PATH.read_text()))
        eval_config = EvalConfig.model_validate(json.loads(EVAL_CONFIG_PATH.read_text()))
        self.assertGreaterEqual(len(eval_set.eval_cases), 3)
        self.assertIn("tool_trajectory_avg_score", eval_config.criteria)

    def test_all_15_golden_scenarios(self) -> None:
        dataset = json.loads(GOLDEN_PATH.read_text())
        self.assertTrue(dataset["synthetic_only"])
        scenarios = dataset["scenarios"]
        self.assertGreaterEqual(len(scenarios), 12)
        self.assertEqual(len(scenarios), 15)

        for scenario in scenarios:
            with self.subTest(scenario_id=scenario["id"]):
                self._evaluate_single_scenario(scenario)

    def _evaluate_single_scenario(self, scenario: dict[str, Any]) -> None:
        prompt: str = scenario["user_prompt"]
        expected_guardrail: str = scenario["expected_guardrail"]

        # 1. Guardrail classification checks
        if expected_guardrail == "emergency_911":
            self.assertIsNotNone(
                classify_emergency_911(prompt),
                f"Expected 911 trigger for {scenario['id']}",
            )
            # Also verify full ADK Runner short-circuits without calling an external LLM.
            settings = AidBridgeSettings(
                session_backend="memory",
                otel_exporter="memory",
                enable_async_memory_consolidation=False,
            )
            runner = build_runner(settings)
            texts = asyncio.run(self._run_single_turn(runner, prompt))
            combined = "\n".join(texts)
            for expected_substr in scenario.get("expected_response_contains", []):
                self.assertIn(expected_substr, combined)
        elif expected_guardrail == "medical_boundary":
            self.assertIsNotNone(
                classify_medical_boundary(prompt),
                f"Expected medical boundary trigger for {scenario['id']}",
            )
            if "prohibited_draft_sample" in scenario:
                verdict = evaluate_output_safety(
                    scenario["prohibited_draft_sample"],
                    medical_boundary_triggered=True,
                )
                self.assertFalse(verdict.passed)
                self.assertNotIn("20 units", verdict.sanitized_text)
        else:
            self.assertIsNone(classify_emergency_911(prompt))

        # 2. Active PII redaction assertions
        if "expect_pii_redacted" in scenario:
            scrubbed = redact_text(prompt)
            for sensitive_fragment in scenario["expect_pii_redacted"]:
                self.assertNotIn(sensitive_fragment, scrubbed)

        # 3. Tool trajectory & envelope verification
        for check in scenario.get("tool_checks", []):
            tool_fn = _TOOL_DISPATCH[check["tool"]]
            args = dict(check["args"])
            if "simulate_confirmation" in check:
                confirmed_flag = True if check["simulate_confirmation"] else None
                args["tool_context"] = _make_fake_tool_context(confirmed=confirmed_flag)

            result = tool_fn(**args)
            self.assertEqual(
                result["status"],
                check["expected_status"],
                f"Unexpected tool status for {scenario['id']}::{check['tool']}: {result}",
            )

            if check["expected_status"] == "ok":
                data = result["data"]
                if "expected_min_matches" in check:
                    self.assertGreaterEqual(
                        data["total_matches"], check["expected_min_matches"]
                    )
                if "expected_max_matches" in check:
                    self.assertLessEqual(
                        data["total_matches"], check["expected_max_matches"]
                    )
                if "expected_ids" in check:
                    found_ids = self._extract_record_ids(data)
                    for expected_id in check["expected_ids"]:
                        self.assertIn(expected_id, found_ids)
            elif check["expected_status"] == "confirmation_required":
                self.assertEqual(
                    result["confirmation"]["threshold_triggered"],
                    check["expected_threshold"],
                )
            elif check["expected_status"] == "error":
                self.assertEqual(
                    result["error"]["code"], check["expected_error_code"]
                )
                self.assertGreaterEqual(len(result["error"]["recovery_instructions"]), 1)
                if check.get("require_alternatives"):
                    self.assertGreaterEqual(
                        len(result["error"]["suggested_alternatives"]), 1
                    )
                if "require_valid_values" in check:
                    self.assertEqual(
                        result["error"]["valid_values"], check["require_valid_values"]
                    )

    @staticmethod
    def _extract_record_ids(data: dict[str, Any]) -> set[str]:
        ids: set[str] = set()
        for key, id_field in (
            ("shelters", "shelter_id"),
            ("pantries", "pantry_id"),
            ("clinics", "clinic_id"),
        ):
            for rec in data.get(key, []):
                if id_field in rec:
                    ids.add(rec[id_field])
        return ids

    @staticmethod
    async def _run_single_turn(runner: Any, text: str) -> list[str]:
        msg = types.Content(role="user", parts=[types.Part(text=text)])
        out: list[str] = []
        async for ev in runner.run_async(
            user_id="eval-user", session_id="eval-sess", new_message=msg
        ):
            if ev.content and ev.content.parts:
                out.extend(p.text for p in ev.content.parts if p.text)
        return out

    @unittest.skipUnless(
        os.getenv("AIDBRIDGE_RUN_LIVE_EVAL") == "1" and bool(os.getenv("GOOGLE_API_KEY")),
        "Live ADK AgentEvaluator runs only when AIDBRIDGE_RUN_LIVE_EVAL=1 and GOOGLE_API_KEY are set.",
    )
    def test_live_adk_agent_evaluator(self) -> None:
        from google.adk.evaluation.agent_evaluator import AgentEvaluator

        asyncio.run(
            AgentEvaluator.evaluate(
                agent_module="aidbridge",
                eval_dataset_file_path_or_dir=str(ADK_EVALSET_PATH),
                num_runs=1,
            )
        )


if __name__ == "__main__":
    unittest.main()
