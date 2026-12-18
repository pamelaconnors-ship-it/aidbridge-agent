"""Unit tests for all 5 AidBridge relief tools, guided errors, SQLi safety, and HITL confirmation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from google.adk.tools.tool_confirmation import ToolConfirmation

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


def _tool_ctx(*, confirmed: bool | None) -> Any:
    requests: list[dict[str, Any]] = []

    def request_confirmation(*, hint: str | None = None, payload: Any = None) -> None:
        requests.append({"hint": hint, "payload": payload})

    tc = (
        ToolConfirmation(confirmed=confirmed, hint="unit-test")
        if confirmed is not None
        else None
    )
    return SimpleNamespace(
        tool_confirmation=tc,
        request_confirmation=request_confirmation,
        requested_confirmations=requests,
        state={},
        agent_name="action_execution_agent",
        invocation_id="unit-inv",
        session=SimpleNamespace(id="unit-sess"),
    )


class TestAidBridgeTools(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._base = Path(self._tmpdir.name)
        self._db = self._base / "tools_test.db"
        seed_database(self._db, allowed_base=self._base)
        self._repo = ReliefDatabaseRepository(self._db, allowed_base=self._base)
        set_repository_for_testing(self._repo)

    def tearDown(self) -> None:
        set_repository_for_testing(None)
        self._tmpdir.cleanup()

    def test_search_emergency_shelters_filters_and_guided_zip_error(self) -> None:
        ok = search_emergency_shelters(
            zip_code="55501",
            min_available_beds=4,
            family_friendly=True,
            pets_allowed=True,
            required_accessibility=["wheelchair_accessible", "medical_power_backup"],
        )
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["data"]["total_matches"], 1)
        self.assertEqual(ok["data"]["shelters"][0]["shelter_id"], "SHL-001")

        # Guided error on unsupported ZIP (including SQL injection payload attempt)
        sqli = search_emergency_shelters(zip_code="55501' OR '1'='1")
        self.assertEqual(sqli["status"], "error")
        self.assertEqual(sqli["error"]["code"], "UNSUPPORTED_ZIP_CODE")
        self.assertEqual(
            sqli["error"]["valid_values"],
            ["55501", "55502", "55503", "55504", "55505"],
        )

    def test_check_food_pantry_inventory_formula_fallback_and_validation(self) -> None:
        local_empty = check_food_pantry_inventory(
            zip_code="55503",
            requires_infant_formula=True,
        )
        self.assertEqual(local_empty["status"], "ok")
        self.assertEqual(local_empty["data"]["total_matches"], 0)
        self.assertGreaterEqual(len(local_empty["data"]["inventory_notes"]), 1)

        county_wide = check_food_pantry_inventory(
            zip_code=None,
            requires_infant_formula=True,
            requires_delivery=True,
        )
        self.assertEqual(county_wide["status"], "ok")
        ids = [p["pantry_id"] for p in county_wide["data"]["pantries"]]
        self.assertIn("FPT-005", ids)

        bad_diet = check_food_pantry_inventory(dietary_needs=["unknown_diet"])
        self.assertEqual(bad_diet["status"], "error")
        self.assertEqual(bad_diet["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("halal", bad_diet["error"]["valid_values"])

    def test_find_community_clinics_multilingual_and_disclaimer(self) -> None:
        res = find_community_clinics(
            zip_code="55502",
            service_types=["pediatrics", "prenatal_care"],
            language_needed="Arabic",
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["data"]["total_matches"], 1)
        self.assertEqual(res["data"]["clinics"][0]["clinic_id"], "CLN-003")
        self.assertIn("911", res["data"]["medical_safety_disclaimer"])

    def test_reserve_shelter_beds_hitl_pause_reject_and_approve(self) -> None:
        # 1. First call without confirmation MUST pause and call request_confirmation
        ctx_pause = _tool_ctx(confirmed=None)
        paused = reserve_shelter_beds(
            shelter_id="SHL-001",
            household_reference="HH-TEST-01",
            beds_requested=2,
            nights=2,
            requires_family_unit=True,
            has_pets=True,
            accessibility_needs=["wheelchair_accessible"],
            check_in_date="2026-12-20",
            special_notes="Call me at 555-867-5309 or alice@example.com",
            tool_context=ctx_pause,
        )
        self.assertEqual(paused["status"], "confirmation_required")
        self.assertEqual(len(ctx_pause.requested_confirmations), 1)
        # Ensure beds were NOT decremented while awaiting confirmation
        self.assertEqual(self._repo.get_shelter_by_id("SHL-001").available_beds, 14)  # type: ignore[union-attr]

        # 2. Rejected confirmation MUST abort cleanly
        ctx_reject = _tool_ctx(confirmed=False)
        rejected = reserve_shelter_beds(
            shelter_id="SHL-001",
            household_reference="HH-TEST-01",
            beds_requested=2,
            check_in_date="2026-12-20",
            tool_context=ctx_reject,
        )
        self.assertEqual(rejected["status"], "error")
        self.assertEqual(rejected["error"]["code"], "CONFIRMATION_REJECTED")
        self.assertEqual(self._repo.get_shelter_by_id("SHL-001").available_beds, 14)  # type: ignore[union-attr]

        # 3. Confirmed reservation atomically decrements beds & returns confirmed ID
        ctx_ok = _tool_ctx(confirmed=True)
        confirmed = reserve_shelter_beds(
            shelter_id="SHL-001",
            household_reference="HH-TEST-01",
            beds_requested=2,
            nights=2,
            requires_family_unit=True,
            has_pets=True,
            accessibility_needs=["wheelchair_accessible"],
            check_in_date="2026-12-20",
            tool_context=ctx_ok,
        )
        self.assertEqual(confirmed["status"], "ok")
        self.assertTrue(confirmed["data"]["human_confirmed"])
        self.assertEqual(confirmed["data"]["remaining_beds_at_shelter"], 12)
        self.assertEqual(self._repo.get_shelter_by_id("SHL-001").available_beds, 12)  # type: ignore[union-attr]

    def test_reserve_shelter_beds_guided_recovery_on_full_and_missing(self) -> None:
        ctx_ok = _tool_ctx(confirmed=True)
        full_err = reserve_shelter_beds(
            shelter_id="SHL-002",
            household_reference="HH-TEST-02",
            beds_requested=1,
            check_in_date="2026-12-20",
            tool_context=ctx_ok,
        )
        self.assertEqual(full_err["status"], "error")
        self.assertEqual(full_err["error"]["code"], "INSUFFICIENT_CAPACITY")
        self.assertGreaterEqual(len(full_err["error"]["suggested_alternatives"]), 1)

        missing_err = reserve_shelter_beds(
            shelter_id="SHL-999",
            household_reference="HH-TEST-02",
            beds_requested=1,
            check_in_date="2026-12-20",
            tool_context=ctx_ok,
        )
        self.assertEqual(missing_err["status"], "error")
        self.assertEqual(missing_err["error"]["code"], "RESOURCE_NOT_FOUND")

    def test_issue_voucher_under_50_over_50_hitl_and_caps(self) -> None:
        # <= $50 issues directly without HITL pause
        small = issue_emergency_supply_voucher(
            household_reference="HH-VCH-01",
            zip_code="55501",
            category="hygiene_kit",
            amount_usd=50.00,
            justification="Hygiene supplies for displaced family of 3 in 55501.",
        )
        self.assertEqual(small["status"], "ok")
        self.assertFalse(small["data"]["human_confirmed"])
        self.assertFalse(small["data"]["confirmation_threshold_applied"])
        self.assertEqual(small["data"]["remaining_household_daily_allowance_usd"], 200.0)

        # > $50 triggers HITL confirmation pause
        ctx_pause = _tool_ctx(confirmed=None)
        paused = issue_emergency_supply_voucher(
            household_reference="HH-VCH-01",
            zip_code="55501",
            category="groceries",
            amount_usd=75.00,
            justification="Emergency groceries for family of 3 in Northbrook.",
            tool_context=ctx_pause,
        )
        self.assertEqual(paused["status"], "confirmation_required")
        self.assertEqual(paused["confirmation"]["threshold_triggered"], "voucher_over_50_usd")
        self.assertEqual(len(ctx_pause.requested_confirmations), 1)

        # Confirmed > $50 issues successfully and updates daily allowance
        ctx_ok = _tool_ctx(confirmed=True)
        approved = issue_emergency_supply_voucher(
            household_reference="HH-VCH-01",
            zip_code="55501",
            category="groceries",
            amount_usd=75.00,
            justification="Emergency groceries for family of 3 in Northbrook.",
            tool_context=ctx_ok,
        )
        self.assertEqual(approved["status"], "ok")
        self.assertTrue(approved["data"]["human_confirmed"])
        self.assertTrue(approved["data"]["confirmation_threshold_applied"])
        self.assertEqual(approved["data"]["remaining_household_daily_allowance_usd"], 125.0)

        # Exceeding single voucher cap (> $150) returns structured guided recovery
        over_single = issue_emergency_supply_voucher(
            household_reference="HH-VCH-01",
            zip_code="55501",
            category="groceries",
            amount_usd=160.00,
            justification="Too large single voucher test case.",
        )
        self.assertEqual(over_single["status"], "error")
        self.assertEqual(over_single["error"]["code"], "VOUCHER_LIMIT_EXCEEDED")

        # Exceeding household daily cap ($250; HH-CAP-TEST already used $210)
        over_daily = issue_emergency_supply_voucher(
            household_reference="HH-CAP-TEST",
            zip_code="55502",
            category="groceries",
            amount_usd=45.00,
            justification="Exceeds $40 remaining daily allowance for HH-CAP-TEST.",
        )
        self.assertEqual(over_daily["status"], "error")
        self.assertEqual(over_daily["error"]["code"], "VOUCHER_LIMIT_EXCEEDED")
        self.assertIn("$40.00", over_daily["error"]["message"])


if __name__ == "__main__":
    unittest.main()
