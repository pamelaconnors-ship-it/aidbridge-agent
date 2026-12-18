"""Strict Pydantic v2 schemas for Riverbend County relief resource discovery tools.

Covers:
- `search_emergency_shelters`
- `check_food_pantry_inventory`
- `find_community_clinics`
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import Field, model_validator

from aidbridge.schemas.common import (
    COUNTY_NAME,
    NON_DIAGNOSTIC_MEDICAL_DISCLAIMER,
    AccessibilityFeature,
    ClinicServiceType,
    ContactInfo,
    DietaryOption,
    ResourceStatus,
    RiverbendZip,
    StrictBaseModel,
)


# ---------------------------------------------------------------------------
# Emergency Shelters
# ---------------------------------------------------------------------------


class SearchEmergencySheltersInput(StrictBaseModel):
    """Strict JSON input schema for `search_emergency_shelters`."""

    zip_code: Optional[RiverbendZip] = Field(
        default=None,
        description=(
            "Optional Riverbend County ZIP code (55501-55505). Omit to search "
            "across all five Riverbend County neighborhoods."
        ),
    )
    min_available_beds: int = Field(
        default=1,
        ge=1,
        le=20,
        description="Minimum number of open beds required for the household (1-20).",
    )
    family_friendly: Optional[bool] = Field(
        default=None,
        description="If true, return only shelters equipped for families with children.",
    )
    pets_allowed: Optional[bool] = Field(
        default=None,
        description="If true, return only shelters permitting household pets or service animals.",
    )
    required_accessibility: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Accessibility features that every returned shelter MUST support.",
    )
    accepts_walk_ins: Optional[bool] = Field(
        default=None,
        description="If true, return only shelters accepting walk-in intakes without advance referral.",
    )
    include_full: bool = Field(
        default=False,
        description="If true, include currently full shelters so alternatives or waitlists can be explained.",
    )
    max_results: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of shelter records to return (1-20).",
    )


class ShelterRecord(StrictBaseModel):
    """Canonical synthetic emergency shelter record in Riverbend County."""

    shelter_id: str = Field(
        ...,
        pattern=r"^SHL-\d{3}$",
        description="Unique synthetic shelter identifier (e.g., SHL-001).",
    )
    name: str = Field(
        ...,
        min_length=3,
        max_length=120,
        description="Fictional name of the Riverbend County shelter.",
    )
    status: ResourceStatus = Field(
        ...,
        description="Current operational status (open, limited, full, temporarily_closed).",
    )
    contact: ContactInfo = Field(
        ...,
        description="Synthetic phone (555-01xx), @example.org email, and Riverbend address.",
    )
    total_beds: int = Field(
        ...,
        ge=1,
        le=500,
        description="Total physical bed capacity of the shelter.",
    )
    available_beds: int = Field(
        ...,
        ge=0,
        le=500,
        description="Currently open beds available for reservation or walk-in.",
    )
    family_units_available: int = Field(
        ...,
        ge=0,
        le=100,
        description="Number of private family rooms/units currently open.",
    )
    family_friendly: bool = Field(
        ...,
        description="Whether families with minor children are accommodated.",
    )
    pets_allowed: bool = Field(
        ...,
        description="Whether companion pets are allowed (service animals are always welcomed).",
    )
    accepts_walk_ins: bool = Field(
        ...,
        description="Whether residents may arrive without a prior bed reservation.",
    )
    accessibility_features: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Verified physical, sensory, and medical-utility accessibility features.",
    )
    check_in_window: str = Field(
        ...,
        min_length=4,
        max_length=120,
        description="Daily intake hours and check-in cutoff window.",
    )
    transit_routes: list[str] = Field(
        default_factory=list,
        description="Fictional Riverbend Transit bus lines serving this facility.",
    )
    languages_supported: list[str] = Field(
        default_factory=lambda: ["English"],
        min_length=1,
        description="Languages spoken by on-site intake staff or interpreters.",
    )
    notes: str = Field(
        default="",
        max_length=400,
        description="Operational notes such as pet kennel limits or evening meal times.",
    )
    updated_at_utc: datetime = Field(
        ...,
        description="UTC timestamp of the latest bed-count verification.",
    )

    @model_validator(mode="after")
    def _validate_bed_capacity_invariants(self) -> ShelterRecord:
        if self.available_beds > self.total_beds:
            raise ValueError(
                f"available_beds ({self.available_beds}) cannot exceed total_beds ({self.total_beds})."
            )
        if not self.family_friendly and self.family_units_available > 0:
            raise ValueError(
                "family_units_available must be 0 when family_friendly is False."
            )
        if self.status == ResourceStatus.FULL and self.available_beds > 0:
            raise ValueError("A shelter with status='full' must have available_beds == 0.")
        if self.status == ResourceStatus.TEMPORARILY_CLOSED and self.available_beds > 0:
            raise ValueError(
                "A shelter with status='temporarily_closed' must have available_beds == 0."
            )
        return self


class SearchEmergencySheltersOutput(StrictBaseModel):
    """Strict JSON output schema for `search_emergency_shelters`."""

    county: str = Field(
        default=COUNTY_NAME,
        description="Geographic jurisdiction covered by the query.",
    )
    query_zip: Optional[RiverbendZip] = Field(
        default=None,
        description="Requested Riverbend County ZIP code, if filtered.",
    )
    total_matches: int = Field(
        ...,
        ge=0,
        description="Total matching shelters returned in this result.",
    )
    shelters: list[ShelterRecord] = Field(
        default_factory=list,
        description="Ordered list of matching shelters (highest availability first).",
    )
    search_notes: list[str] = Field(
        default_factory=list,
        description="Helpful operational notes (e.g., nearby ZIP fallback suggestions).",
    )


# ---------------------------------------------------------------------------
# Food Pantries
# ---------------------------------------------------------------------------


class CheckFoodPantryInventoryInput(StrictBaseModel):
    """Strict JSON input schema for `check_food_pantry_inventory`."""

    zip_code: Optional[RiverbendZip] = Field(
        default=None,
        description=(
            "Optional Riverbend County ZIP code (55501-55505). Omit to search "
            "food pantries county-wide."
        ),
    )
    dietary_needs: list[DietaryOption] = Field(
        default_factory=list,
        description="Required dietary accommodations (e.g., halal, diabetic_friendly, infant_formula).",
    )
    requires_infant_formula: bool = Field(
        default=False,
        description="If true, prioritize pantries with infant formula currently in stock.",
    )
    requires_delivery: bool = Field(
        default=False,
        description="If true, return only pantries offering homebound or neighborhood delivery.",
    )
    household_size: int = Field(
        default=1,
        ge=1,
        le=15,
        description="Household headcount used to estimate adequate pantry stock (1-15).",
    )
    include_low_stock: bool = Field(
        default=True,
        description="Whether to include items currently marked low_stock in the returned inventory.",
    )
    max_results: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of food pantry records to return (1-20).",
    )


class PantryItemStock(StrictBaseModel):
    """Single inventory line item tracked at a Riverbend County food pantry."""

    item_sku: str = Field(
        ...,
        pattern=r"^FP-ITEM-\d{3}$",
        description="Synthetic pantry item SKU (e.g., FP-ITEM-001).",
    )
    item_name: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Human-readable name of the food box or pantry item.",
    )
    category: Literal[
        "produce",
        "protein",
        "pantry_staple",
        "dairy_alt",
        "infant_nutrition",
        "prepared_box",
        "hygiene_addon",
    ] = Field(
        ...,
        description="Standardized pantry item category.",
    )
    dietary_tags: list[DietaryOption] = Field(
        default_factory=list,
        description="Verified dietary compatibility tags for this item.",
    )
    quantity_available: int = Field(
        ...,
        ge=0,
        le=10000,
        description="Current unit count available on shelves.",
    )
    unit: str = Field(
        ...,
        min_length=1,
        max_length=32,
        description="Unit of measure (e.g., box, can, container, bag).",
    )
    stock_status: Literal["in_stock", "low_stock", "out_of_stock"] = Field(
        ...,
        description="Computed stock health tier based on current quantity.",
    )

    @model_validator(mode="after")
    def _validate_stock_status_alignment(self) -> PantryItemStock:
        if self.quantity_available == 0 and self.stock_status != "out_of_stock":
            raise ValueError(
                "stock_status must be 'out_of_stock' when quantity_available == 0."
            )
        if self.quantity_available > 0 and self.stock_status == "out_of_stock":
            raise ValueError(
                "stock_status cannot be 'out_of_stock' when quantity_available > 0."
            )
        return self


class FoodPantryRecord(StrictBaseModel):
    """Canonical synthetic food pantry record with live shelf inventory."""

    pantry_id: str = Field(
        ...,
        pattern=r"^FPT-\d{3}$",
        description="Unique synthetic food pantry identifier (e.g., FPT-001).",
    )
    name: str = Field(
        ...,
        min_length=3,
        max_length=120,
        description="Fictional name of the Riverbend County food pantry.",
    )
    status: ResourceStatus = Field(
        ...,
        description="Current operational status.",
    )
    contact: ContactInfo = Field(
        ...,
        description="Synthetic phone (555-01xx), @example.org email, and Riverbend address.",
    )
    hours_of_operation: str = Field(
        ...,
        min_length=4,
        max_length=140,
        description="Weekly distribution schedule and pickup hours.",
    )
    offers_delivery: bool = Field(
        ...,
        description="Whether volunteer home delivery is available for eligible households.",
    )
    id_required: bool = Field(
        ...,
        description="Whether photo ID or proof of address is requested (false = low-barrier).",
    )
    accessibility_features: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Verified accessibility features at the distribution site.",
    )
    dietary_options_supported: list[DietaryOption] = Field(
        default_factory=list,
        description="Dietary accommodations generally stocked at this pantry.",
    )
    languages_supported: list[str] = Field(
        default_factory=lambda: ["English"],
        min_length=1,
        description="Languages spoken by pantry staff or volunteers.",
    )
    transit_routes: list[str] = Field(
        default_factory=list,
        description="Fictional Riverbend Transit bus routes near the pantry.",
    )
    matching_items: list[PantryItemStock] = Field(
        default_factory=list,
        description="Inventory items relevant to the resident's dietary and supply request.",
    )
    updated_at_utc: datetime = Field(
        ...,
        description="UTC timestamp of the latest inventory count.",
    )


class CheckFoodPantryInventoryOutput(StrictBaseModel):
    """Strict JSON output schema for `check_food_pantry_inventory`."""

    county: str = Field(
        default=COUNTY_NAME,
        description="Geographic jurisdiction covered by the query.",
    )
    query_zip: Optional[RiverbendZip] = Field(
        default=None,
        description="Requested Riverbend County ZIP code, if filtered.",
    )
    total_matches: int = Field(
        ...,
        ge=0,
        description="Total matching pantries returned.",
    )
    pantries: list[FoodPantryRecord] = Field(
        default_factory=list,
        description="Matching pantries ordered by stock relevance and availability.",
    )
    inventory_notes: list[str] = Field(
        default_factory=list,
        description="Helpful guidance (e.g., low-stock alerts or delivery scheduling tips).",
    )


# ---------------------------------------------------------------------------
# Community Clinics
# ---------------------------------------------------------------------------


class FindCommunityClinicsInput(StrictBaseModel):
    """Strict JSON input schema for `find_community_clinics`."""

    zip_code: Optional[RiverbendZip] = Field(
        default=None,
        description=(
            "Optional Riverbend County ZIP code (55501-55505). Omit to search "
            "clinics across all of Riverbend County."
        ),
    )
    service_types: list[ClinicServiceType] = Field(
        default_factory=list,
        description="Non-emergency healthcare services needed (e.g., pediatrics, pharmacy_assistance).",
    )
    sliding_scale_required: bool = Field(
        default=True,
        description="If true, restrict results to clinics offering income-based sliding-scale fees.",
    )
    accepts_uninsured: bool = Field(
        default=True,
        description="If true, restrict results to clinics welcoming uninsured patients.",
    )
    walk_in_available: Optional[bool] = Field(
        default=None,
        description="If true, return only clinics with walk-in hours.",
    )
    language_needed: Optional[str] = Field(
        default=None,
        min_length=2,
        max_length=40,
        description="Optional preferred language spoken by clinicians or on-site interpreters.",
    )
    required_accessibility: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Accessibility features required at the clinic.",
    )
    max_results: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of clinics to return (1-20).",
    )


class CommunityClinicRecord(StrictBaseModel):
    """Canonical synthetic community clinic record in Riverbend County."""

    clinic_id: str = Field(
        ...,
        pattern=r"^CLN-\d{3}$",
        description="Unique synthetic community clinic identifier (e.g., CLN-001).",
    )
    name: str = Field(
        ...,
        min_length=3,
        max_length=120,
        description="Fictional name of the Riverbend County community health clinic.",
    )
    status: ResourceStatus = Field(
        ...,
        description="Current clinic intake status.",
    )
    contact: ContactInfo = Field(
        ...,
        description="Synthetic phone (555-01xx), @example.org email, and Riverbend address.",
    )
    services: list[ClinicServiceType] = Field(
        ...,
        min_length=1,
        description="Non-emergency services provided by licensed staff at this clinic.",
    )
    sliding_scale_fee: bool = Field(
        ...,
        description="Whether fees scale by household income with $0 hardship tiers.",
    )
    accepts_uninsured: bool = Field(
        ...,
        description="Whether uninsured residents are seen regardless of ability to pay.",
    )
    accepts_medicaid: bool = Field(
        ...,
        description="Whether state Medicaid plans are accepted.",
    )
    walk_in_available: bool = Field(
        ...,
        description="Whether walk-in non-emergency triage slots are offered.",
    )
    same_day_appointments: bool = Field(
        ...,
        description="Whether same-day phone/intake appointments are held open.",
    )
    hours_of_operation: str = Field(
        ...,
        min_length=4,
        max_length=140,
        description="Clinic operating schedule.",
    )
    estimated_wait_minutes: int = Field(
        ...,
        ge=0,
        le=360,
        description="Estimated current walk-in wait time in minutes.",
    )
    accessibility_features: list[AccessibilityFeature] = Field(
        default_factory=list,
        description="Verified accessibility accommodations at the clinic.",
    )
    languages_supported: list[str] = Field(
        default_factory=lambda: ["English"],
        min_length=1,
        description="Languages supported via bilingual clinicians or live interpreters.",
    )
    transit_routes: list[str] = Field(
        default_factory=list,
        description="Fictional Riverbend Transit routes serving the clinic.",
    )
    non_emergency_notice: str = Field(
        default="Non-emergency care only. Call 911 for life-threatening emergencies.",
        max_length=240,
        description="Explicit reminder that community clinics do not replace 911/ER care.",
    )
    updated_at_utc: datetime = Field(
        ...,
        description="UTC timestamp of latest clinic schedule/wait-time update.",
    )


class FindCommunityClinicsOutput(StrictBaseModel):
    """Strict JSON output schema for `find_community_clinics`."""

    county: str = Field(
        default=COUNTY_NAME,
        description="Geographic jurisdiction covered by the query.",
    )
    query_zip: Optional[RiverbendZip] = Field(
        default=None,
        description="Requested Riverbend County ZIP code, if filtered.",
    )
    total_matches: int = Field(
        ...,
        ge=0,
        description="Total matching community clinics returned.",
    )
    clinics: list[CommunityClinicRecord] = Field(
        default_factory=list,
        description="Matching clinics ordered by service fit and wait time.",
    )
    medical_safety_disclaimer: str = Field(
        default=NON_DIAGNOSTIC_MEDICAL_DISCLAIMER,
        description="Mandatory non-diagnostic and 911 emergency boundary notice.",
    )
