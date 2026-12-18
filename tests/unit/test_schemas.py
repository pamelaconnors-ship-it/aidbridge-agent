"""Unit tests validating AidBridge's strict Pydantic v2 schemas and invariants."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from pydantic import ValidationError

from aidbridge.schemas import (
    AccessibilityFeature,
    CarePlanResult,
    CheckFoodPantryInventoryInput,
    ClinicServiceType,
    ConsolidatedMemoryRecord,
    ContactInfo,
    DietaryOption,
    ErrorCode,
    FindCommunityClinicsInput,
    HumanConfirmationPayload,
    IntakeTriageResult,
    IntentOutcomeAuditRecord,
    IssueEmergencySupplyVoucherInput,
    PantryItemStock,
    ProposedActionItem,
    ReserveShelterBedsInput,
    ResourceStatus,
    RiverbendZip,
    SearchEmergencySheltersInput,
    ShelterRecord,
    ToolEnvelope,
    ToolStatus,
    UrgencyLevel,
    VoucherCategory,
    confirmation_required_response,
    error_response,
    ok_response,
)


class TestCommonAndContactSchemas(unittest.TestCase):
    def test_valid_synthetic_contact_info(self) -> None:
        contact = ContactInfo(
            phone="555-0199",
            email="Intake.Test@example.org",
            street_address="100 Riverbend Way",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            neighborhood="Northbrook",
        )
        self.assertEqual(contact.email, "intake.test@example.org")
        self.assertEqual(contact.phone, "555-0199")

    def test_rejects_non_synthetic_phone_email_and_zip(self) -> None:
        with self.assertRaises(ValidationError):
            ContactInfo(
                phone="212-555-1234",
                email="ok@example.org",
                street_address="100 Riverbend Way",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                neighborhood="Northbrook",
            )

        with self.assertRaises(ValidationError):
            ContactInfo(
                phone="555-0101",
                email="resident@non-synthetic.invalid",
                street_address="100 Riverbend Way",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                neighborhood="Northbrook",
            )

        with self.assertRaises(ValidationError):
            ContactInfo(
                phone="555-0101",
                email="ok@example.org",
                street_address="100 Riverbend Way",
                zip_code="90210",  # type: ignore[arg-type]
                neighborhood="Northbrook",
            )

    def test_rejects_mismatched_zip_and_neighborhood(self) -> None:
        with self.assertRaises(ValidationError):
            ContactInfo(
                phone="555-0101",
                email="ok@example.org",
                street_address="100 Riverbend Way",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                neighborhood="Cedar Falls",
            )

    def test_forbids_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            SearchEmergencySheltersInput(
                zip_code=RiverbendZip.NORTHBROOK_55501,
                hallucinated_param=True,  # type: ignore[call-arg]
            )

    def test_tool_envelope_invariants(self) -> None:
        ok_env = ok_response("search_emergency_shelters", {"count": 1}, trace_id="abcd1234")
        self.assertEqual(ok_env.status, ToolStatus.OK)
        self.assertEqual(ok_env.data, {"count": 1})

        err_env = error_response(
            "search_emergency_shelters",
            code=ErrorCode.UNSUPPORTED_ZIP_CODE,
            message="ZIP 99999 is outside Riverbend County.",
            field="zip_code",
            recovery_instructions=["Ask the resident for a Riverbend ZIP between 55501 and 55505."],
            valid_values=["55501", "55502", "55503", "55504", "55505"],
        )
        self.assertEqual(err_env.status, ToolStatus.ERROR)
        self.assertIsNotNone(err_env.error)

        hitl_env = confirmation_required_response(
            "reserve_shelter_beds",
            action_type="reserve_shelter_beds",
            reason="All shelter bed reservations require explicit human confirmation.",
            summary="Reserve 2 beds at SHL-001 for 2 nights.",
            threshold_triggered="all_shelter_reservations",
            proposed_parameters={"shelter_id": "SHL-001", "beds_requested": 2},
            instructions_for_agent="Stop and ask the user to confirm before retrying.",
        )
        self.assertEqual(hitl_env.status, ToolStatus.CONFIRMATION_REQUIRED)
        self.assertIsNotNone(hitl_env.confirmation)

        with self.assertRaises(ValidationError):
            ToolEnvelope(status=ToolStatus.OK, tool_name="search_emergency_shelters")


class TestResourceAndActionSchemas(unittest.TestCase):
    def test_shelter_bed_invariants(self) -> None:
        contact = ContactInfo(
            phone="555-0101",
            email="shelter@example.org",
            street_address="120 Riverbend Way",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            neighborhood="Northbrook",
        )
        now = datetime.now(timezone.utc)

        with self.assertRaises(ValidationError):
            ShelterRecord(
                shelter_id="SHL-001",
                name="Invalid Capacity Shelter",
                status=ResourceStatus.OPEN,
                contact=contact,
                total_beds=10,
                available_beds=12,
                family_units_available=0,
                family_friendly=False,
                pets_allowed=False,
                accepts_walk_ins=True,
                check_in_window="16:00-22:00",
                updated_at_utc=now,
            )

        with self.assertRaises(ValidationError):
            ShelterRecord(
                shelter_id="SHL-002",
                name="Full Shelter With Beds",
                status=ResourceStatus.FULL,
                contact=contact,
                total_beds=10,
                available_beds=1,
                family_units_available=0,
                family_friendly=False,
                pets_allowed=False,
                accepts_walk_ins=True,
                check_in_window="16:00-22:00",
                updated_at_utc=now,
            )

    def test_pantry_stock_status_invariants(self) -> None:
        with self.assertRaises(ValidationError):
            PantryItemStock(
                item_sku="FP-ITEM-001",
                item_name="Formula",
                category="infant_nutrition",
                dietary_tags=[DietaryOption.INFANT_FORMULA],
                quantity_available=0,
                unit="canister",
                stock_status="in_stock",
            )

    def test_voucher_hitl_threshold_and_bounds(self) -> None:
        under_threshold = IssueEmergencySupplyVoucherInput(
            household_reference="HH-1001",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            category=VoucherCategory.TRANSIT_PASS,
            amount_usd=50.0,
            justification="Bus passes for clinic and job center transit in 55501.",
        )
        self.assertFalse(under_threshold.requires_human_confirmation)

        over_threshold = IssueEmergencySupplyVoucherInput(
            household_reference="HH-1001",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            category=VoucherCategory.GROCERIES,
            amount_usd=50.01,
            justification="Emergency groceries for household of 4 in Northbrook.",
        )
        self.assertTrue(over_threshold.requires_human_confirmation)

        with self.assertRaises(ValidationError):
            IssueEmergencySupplyVoucherInput(
                household_reference="HH-1001",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                category=VoucherCategory.GROCERIES,
                amount_usd=150.01,
                justification="Exceeds single-voucher policy cap.",
            )

        with self.assertRaises(ValidationError):
            IssueEmergencySupplyVoucherInput(
                household_reference="HH-1001",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                category=VoucherCategory.GROCERIES,
                amount_usd=25.123,
                justification="Too many decimal places for USD cents.",
            )

    def test_reserve_shelter_beds_input_and_confirmation_payload(self) -> None:
        req = ReserveShelterBedsInput(
            shelter_id="SHL-001",
            household_reference="HH-2045",
            beds_requested=3,
            nights=2,
            requires_family_unit=True,
            has_pets=True,
            accessibility_needs=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            check_in_date=date(2026, 12, 16),
        )
        self.assertEqual(req.beds_requested, 3)

        confirm = HumanConfirmationPayload(
            approved=True,
            confirmed_by="resident",
            reviewed_beds=3,
        )
        self.assertTrue(confirm.approved)

    def test_discovery_inputs_accept_enums(self) -> None:
        pantry_q = CheckFoodPantryInventoryInput(
            zip_code=RiverbendZip.OAKRIDGE_55504,
            dietary_needs=[DietaryOption.HALAL, DietaryOption.INFANT_FORMULA],
            requires_infant_formula=True,
            requires_delivery=True,
            household_size=4,
        )
        clinic_q = FindCommunityClinicsInput(
            zip_code=RiverbendZip.CEDAR_FALLS_55502,
            service_types=[ClinicServiceType.PEDIATRICS, ClinicServiceType.PHARMACY_ASSISTANCE],
            language_needed="Arabic",
        )
        self.assertEqual(pantry_q.household_size, 4)
        self.assertEqual(clinic_q.language_needed, "Arabic")


class TestOrchestrationAndAuditSchemas(unittest.TestCase):
    def test_triage_911_invariant(self) -> None:
        with self.assertRaises(ValidationError):
            IntakeTriageResult(
                urgency=UrgencyLevel.IMMEDIATE_911,
                requires_911_escalation=False,
                redacted_intake_summary="Caller reports acute chest pain and shortness of breath.",
            )

        valid_911 = IntakeTriageResult(
            urgency=UrgencyLevel.IMMEDIATE_911,
            requires_911_escalation=True,
            escalation_reason="Reported chest pain and difficulty breathing.",
            redacted_intake_summary="Caller reports acute chest pain; immediate 911 escalation triggered.",
        )
        self.assertTrue(valid_911.requires_911_escalation)

    def test_care_plan_memory_and_intent_outcome(self) -> None:
        plan = CarePlanResult(
            plan_id="PLAN-ABCD1234",
            urgency=UrgencyLevel.URGENT,
            recommended_shelter_ids=["SHL-001"],
            recommended_pantry_ids=["FPT-001"],
            recommended_clinic_ids=["CLN-001"],
            proposed_actions=[
                ProposedActionItem(
                    action_type="reserve_shelter_beds",
                    requires_human_confirmation=True,
                    target_resource_id="SHL-001",
                    rationale="Matches family + wheelchair + pet constraints.",
                    parameters={"shelter_id": "SHL-001", "beds_requested": 4},
                )
            ],
            constraint_satisfaction_summary=(
                "Selected Northbrook Haven (SHL-001) for wheelchair access and pet kennels, "
                "paired with Northbrook Community Cupboard (FPT-001) on Route 1."
            ),
            self_eval_passed=True,
            self_eval_notes=["No medical diagnosis provided", "HITL flagged for shelter reservation"],
        )
        self.assertTrue(plan.self_eval_passed)

        mem = ConsolidatedMemoryRecord(
            memory_id="MEM-1234ABCD",
            session_id="sess-001",
            household_reference="HH-2045",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            persistent_preferences=["wheelchair_accessible", "halal"],
        )
        self.assertTrue(mem.pii_redacted)

        intent = IntentOutcomeAuditRecord(
            event_phase="intent",
            trace_id="1234567890abcdef",
            span_id="12345678",
            session_id="sess-001",
            agent_name="shelter_searcher",
            tool_name="search_emergency_shelters",
            intended_action="Search wheelchair-accessible shelters in 55501",
            sanitized_args={"zip_code": "55501"},
        )
        self.assertIsNone(intent.outcome_status)

        with self.assertRaises(ValidationError):
            IntentOutcomeAuditRecord(
                event_phase="outcome",
                trace_id="1234567890abcdef",
                span_id="12345678",
                session_id="sess-001",
                agent_name="shelter_searcher",
                tool_name="search_emergency_shelters",
                intended_action="Search wheelchair-accessible shelters in 55501",
            )


if __name__ == "__main__":
    unittest.main()
