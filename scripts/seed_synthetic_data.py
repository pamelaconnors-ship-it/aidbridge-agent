#!/usr/bin/env python3
"""Seed the local SQLite database with strictly synthetic Riverbend County data.

All records are 100% fictional and validated through AidBridge's Pydantic v2
schemas prior to database insertion:
- County: Riverbend County (ZIPs 55501-55505)
- Phone numbers: reserved NANPA 555-01xx range
- Emails: RFC 2606 @example.org domain
- Zero real-world organizations, customer data, internal URLs, or credentials

Usage:
    python3 scripts/seed_synthetic_data.py
    python3 scripts/seed_synthetic_data.py --reset
    python3 scripts/seed_synthetic_data.py --db-path data/aidbridge.db --verify-only
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aidbridge.schemas import (  # noqa: E402
    COUNTY_NAME,
    RIVERBEND_ZIP_NEIGHBORHOODS,
    SYNTHETIC_EMAIL_PATTERN,
    SYNTHETIC_PHONE_PATTERN,
    VALID_RIVERBEND_ZIPS,
    AccessibilityFeature,
    ClinicServiceType,
    CommunityClinicRecord,
    ConsolidatedMemoryRecord,
    ContactInfo,
    DietaryOption,
    EmergencyVoucherOutput,
    FoodPantryRecord,
    PantryItemStock,
    ResourceStatus,
    RiverbendZip,
    ShelterRecord,
    ShelterReservationOutput,
    VoucherCategory,
)

SCHEMA_VERSION = "1.0.0"
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "aidbridge.db"

_PHONE_RE = re.compile(SYNTHETIC_PHONE_PATTERN)
_EMAIL_RE = re.compile(SYNTHETIC_EMAIL_PATTERN)


class _JsonLogFormatter(logging.Formatter):
    """Structured JSON formatter ensuring zero bare print statements."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "structured", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, sort_keys=True)


def _configure_logger() -> logging.Logger:
    logger = logging.getLogger("aidbridge.seed")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_JsonLogFormatter())
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


logger = _configure_logger()


def resolve_safe_db_path(db_path: Path, allowed_base: Path = DEFAULT_DATA_DIR) -> Path:
    """Resolve and strictly confine a SQLite path within `allowed_base`.

    Enforces trailing directory separator prefix verification to prevent
    partial-prefix path traversal bypasses (e.g., `/data-evil` matching `/data`).
    """
    if ".." in db_path.parts:
        raise ValueError("Database path must not contain parent traversal ('..') segments.")

    base_resolved = allowed_base.resolve()
    candidate = db_path if db_path.is_absolute() else (REPO_ROOT / db_path)
    resolved = candidate.resolve()

    base_prefix = str(base_resolved).rstrip(os.sep) + os.sep
    if not str(resolved).startswith(base_prefix):
        raise ValueError(
            f"Database path '{resolved}' escapes allowed directory boundary '{base_resolved}'."
        )
    if resolved.suffix not in {".db", ".sqlite", ".sqlite3"}:
        raise ValueError(
            f"Database filename '{resolved.name}' must end with .db, .sqlite, or .sqlite3."
        )
    return resolved


# ---------------------------------------------------------------------------
# Relational SQLite DDL
# ---------------------------------------------------------------------------

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS seed_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shelters (
        shelter_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        phone TEXT NOT NULL,
        email TEXT NOT NULL,
        street_address TEXT NOT NULL,
        zip_code TEXT NOT NULL,
        neighborhood TEXT NOT NULL,
        total_beds INTEGER NOT NULL CHECK (total_beds >= 1),
        available_beds INTEGER NOT NULL CHECK (available_beds >= 0 AND available_beds <= total_beds),
        family_units_available INTEGER NOT NULL CHECK (family_units_available >= 0),
        family_friendly INTEGER NOT NULL CHECK (family_friendly IN (0, 1)),
        pets_allowed INTEGER NOT NULL CHECK (pets_allowed IN (0, 1)),
        accepts_walk_ins INTEGER NOT NULL CHECK (accepts_walk_ins IN (0, 1)),
        accessibility_features_json TEXT NOT NULL,
        check_in_window TEXT NOT NULL,
        transit_routes_json TEXT NOT NULL,
        languages_supported_json TEXT NOT NULL,
        notes TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS food_pantries (
        pantry_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        phone TEXT NOT NULL,
        email TEXT NOT NULL,
        street_address TEXT NOT NULL,
        zip_code TEXT NOT NULL,
        neighborhood TEXT NOT NULL,
        hours_of_operation TEXT NOT NULL,
        offers_delivery INTEGER NOT NULL CHECK (offers_delivery IN (0, 1)),
        id_required INTEGER NOT NULL CHECK (id_required IN (0, 1)),
        accessibility_features_json TEXT NOT NULL,
        dietary_options_json TEXT NOT NULL,
        languages_supported_json TEXT NOT NULL,
        transit_routes_json TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pantry_inventory (
        pantry_id TEXT NOT NULL,
        item_sku TEXT NOT NULL,
        item_name TEXT NOT NULL,
        category TEXT NOT NULL,
        dietary_tags_json TEXT NOT NULL,
        quantity_available INTEGER NOT NULL CHECK (quantity_available >= 0),
        unit TEXT NOT NULL,
        stock_status TEXT NOT NULL,
        PRIMARY KEY (pantry_id, item_sku),
        FOREIGN KEY (pantry_id) REFERENCES food_pantries(pantry_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS community_clinics (
        clinic_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        phone TEXT NOT NULL,
        email TEXT NOT NULL,
        street_address TEXT NOT NULL,
        zip_code TEXT NOT NULL,
        neighborhood TEXT NOT NULL,
        services_json TEXT NOT NULL,
        sliding_scale_fee INTEGER NOT NULL CHECK (sliding_scale_fee IN (0, 1)),
        accepts_uninsured INTEGER NOT NULL CHECK (accepts_uninsured IN (0, 1)),
        accepts_medicaid INTEGER NOT NULL CHECK (accepts_medicaid IN (0, 1)),
        walk_in_available INTEGER NOT NULL CHECK (walk_in_available IN (0, 1)),
        same_day_appointments INTEGER NOT NULL CHECK (same_day_appointments IN (0, 1)),
        hours_of_operation TEXT NOT NULL,
        estimated_wait_minutes INTEGER NOT NULL CHECK (estimated_wait_minutes >= 0),
        accessibility_features_json TEXT NOT NULL,
        languages_supported_json TEXT NOT NULL,
        transit_routes_json TEXT NOT NULL,
        non_emergency_notice TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shelter_reservations (
        reservation_id TEXT PRIMARY KEY,
        shelter_id TEXT NOT NULL,
        household_reference TEXT NOT NULL,
        beds_reserved INTEGER NOT NULL CHECK (beds_reserved >= 1),
        nights INTEGER NOT NULL CHECK (nights >= 1),
        requires_family_unit INTEGER NOT NULL DEFAULT 0 CHECK (requires_family_unit IN (0, 1)),
        has_pets INTEGER NOT NULL DEFAULT 0 CHECK (has_pets IN (0, 1)),
        accessibility_needs_json TEXT NOT NULL DEFAULT '[]',
        check_in_date TEXT NOT NULL,
        special_notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        human_confirmed INTEGER NOT NULL CHECK (human_confirmed IN (0, 1)),
        created_at_utc TEXT NOT NULL,
        FOREIGN KEY (shelter_id) REFERENCES shelters(shelter_id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS emergency_vouchers (
        voucher_id TEXT PRIMARY KEY,
        redemption_code TEXT NOT NULL UNIQUE,
        household_reference TEXT NOT NULL,
        zip_code TEXT NOT NULL,
        category TEXT NOT NULL,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        justification TEXT NOT NULL,
        redemption_locations_json TEXT NOT NULL,
        human_confirmed INTEGER NOT NULL CHECK (human_confirmed IN (0, 1)),
        confirmation_threshold_applied INTEGER NOT NULL CHECK (confirmation_threshold_applied IN (0, 1)),
        status TEXT NOT NULL,
        issued_date_utc TEXT NOT NULL,
        issued_at_utc TEXT NOT NULL,
        expires_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS consolidated_memories (
        memory_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        household_reference TEXT NOT NULL,
        zip_code TEXT,
        persistent_preferences_json TEXT NOT NULL,
        completed_actions_json TEXT NOT NULL,
        open_needs_json TEXT NOT NULL,
        pii_redacted INTEGER NOT NULL CHECK (pii_redacted = 1),
        consolidated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_intent_outcome_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_phase TEXT NOT NULL CHECK (event_phase IN ('intent', 'outcome')),
        trace_id TEXT NOT NULL,
        span_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        agent_name TEXT NOT NULL,
        tool_name TEXT NOT NULL,
        intended_action TEXT NOT NULL,
        sanitized_args_json TEXT NOT NULL,
        outcome_status TEXT,
        outcome_summary TEXT,
        duration_ms REAL,
        policy_flags_json TEXT NOT NULL,
        timestamp_utc TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_shelters_zip ON shelters(zip_code)",
    "CREATE INDEX IF NOT EXISTS idx_pantries_zip ON food_pantries(zip_code)",
    "CREATE INDEX IF NOT EXISTS idx_clinics_zip ON community_clinics(zip_code)",
    "CREATE INDEX IF NOT EXISTS idx_vouchers_household_day ON emergency_vouchers(household_reference, issued_date_utc)",
    "CREATE INDEX IF NOT EXISTS idx_memories_household ON consolidated_memories(household_reference)",
)


# ---------------------------------------------------------------------------
# Strictly Synthetic Riverbend County Dataset Builders
# ---------------------------------------------------------------------------


def _contact(phone: str, email: str, street: str, zip_code: RiverbendZip) -> ContactInfo:
    return ContactInfo(
        phone=phone,
        email=email,
        street_address=street,
        zip_code=zip_code,
        neighborhood=RIVERBEND_ZIP_NEIGHBORHOODS[zip_code.value],
    )


def build_synthetic_shelters(now_utc: datetime) -> list[ShelterRecord]:
    """Return strictly synthetic, Pydantic-validated Riverbend County shelters."""
    return [
        ShelterRecord(
            shelter_id="SHL-001",
            name="Northbrook Haven Family Shelter",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0101",
                "northbrook.haven@example.org",
                "120 Riverbend Way",
                RiverbendZip.NORTHBROOK_55501,
            ),
            total_beds=60,
            available_beds=14,
            family_units_available=4,
            family_friendly=True,
            pets_allowed=True,
            accepts_walk_ins=True,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.GROUND_FLOOR_BUNKS,
                AccessibilityFeature.MEDICAL_POWER_BACKUP,
            ],
            check_in_window="15:00-22:00 daily; emergency family intake 24/7",
            transit_routes=["Route 1 Riverline", "Route 4 Civic Loop"],
            languages_supported=["English", "Spanish", "ASL"],
            notes="On-site pet kennels for up to 2 companion animals per household; hot dinner served at 18:30.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-002",
            name="Riverbend Civic Overflow Center",
            status=ResourceStatus.FULL,
            contact=_contact(
                "555-0102",
                "civic.overflow@example.org",
                "215 Maple Plaza",
                RiverbendZip.NORTHBROOK_55501,
            ),
            total_beds=40,
            available_beds=0,
            family_units_available=0,
            family_friendly=False,
            pets_allowed=False,
            accepts_walk_ins=True,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            check_in_window="17:00-21:00 daily (waitlist reopens at 09:00)",
            transit_routes=["Route 1 Riverline"],
            languages_supported=["English", "Spanish"],
            notes="Currently at capacity; residents are redirected to Northbrook Haven or Cedar Falls Bridge House.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-003",
            name="Cedar Falls Bridge House",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0103",
                "cedarfalls.bridge@example.org",
                "308 Sycamore Ave",
                RiverbendZip.CEDAR_FALLS_55502,
            ),
            total_beds=50,
            available_beds=18,
            family_units_available=5,
            family_friendly=True,
            pets_allowed=True,
            accepts_walk_ins=True,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.QUIET_SENSORY_ROOM,
                AccessibilityFeature.ASL_INTERPRETER,
            ],
            check_in_window="14:00-23:00 daily; transit hub shuttle every 30 min",
            transit_routes=["Route 2 Cedar Express", "Route 4 Civic Loop"],
            languages_supported=["English", "Spanish", "Arabic", "ASL"],
            notes="Dedicated sensory-friendly quiet wing and fenced outdoor pet relief yard.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-004",
            name="Eastside Safe Harbor Shelter",
            status=ResourceStatus.LIMITED,
            contact=_contact(
                "555-0104",
                "eastside.harbor@example.org",
                "410 Birchwood Ct",
                RiverbendZip.CEDAR_FALLS_55502,
            ),
            total_beds=30,
            available_beds=2,
            family_units_available=0,
            family_friendly=False,
            pets_allowed=False,
            accepts_walk_ins=False,
            accessibility_features=[
                AccessibilityFeature.GROUND_FLOOR_BUNKS,
                AccessibilityFeature.BRAILLE_SIGNAGE,
            ],
            check_in_window="16:00-20:00 by reservation only",
            transit_routes=["Route 2 Cedar Express"],
            languages_supported=["English", "Vietnamese"],
            notes="Adult-only quiet residence; advance bed hold required before check-in.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-005",
            name="Willow Creek Resilience Center",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0105",
                "willowcreek.resilience@example.org",
                "542 Willow Bend Rd",
                RiverbendZip.WILLOW_CREEK_55503,
            ),
            total_beds=45,
            available_beds=11,
            family_units_available=3,
            family_friendly=True,
            pets_allowed=False,
            accepts_walk_ins=True,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.GROUND_FLOOR_BUNKS,
                AccessibilityFeature.MEDICAL_POWER_BACKUP,
            ],
            check_in_window="15:00-22:00 daily",
            transit_routes=["Route 3 Valley Line"],
            languages_supported=["English", "Spanish"],
            notes="Battery-backed bedside medical power outlets available for CPAP and refrigeration needs.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-006",
            name="Oakridge Hearth & Paws Shelter",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0106",
                "oakridge.hearth@example.org",
                "618 Oakridge Pkwy",
                RiverbendZip.OAKRIDGE_55504,
            ),
            total_beds=55,
            available_beds=16,
            family_units_available=4,
            family_friendly=True,
            pets_allowed=True,
            accepts_walk_ins=True,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.QUIET_SENSORY_ROOM,
                AccessibilityFeature.MEDICAL_POWER_BACKUP,
            ],
            check_in_window="24/7 intake desk with evening caseworker support",
            transit_routes=["Route 5 Westside Connector"],
            languages_supported=["English", "Spanish", "Mandarin"],
            notes="Co-sheltering pet crates beside family pods; stroller and crib loans available.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-007",
            name="Harbor Bend Warming Pavilion",
            status=ResourceStatus.LIMITED,
            contact=_contact(
                "555-0107",
                "harborbend.warming@example.org",
                "730 Shoreline Dr",
                RiverbendZip.HARBOR_BEND_55505,
            ),
            total_beds=35,
            available_beds=3,
            family_units_available=1,
            family_friendly=True,
            pets_allowed=True,
            accepts_walk_ins=True,
            accessibility_features=[AccessibilityFeature.GROUND_FLOOR_BUNKS],
            check_in_window="16:00-22:30 daily; severe-weather 24/7",
            transit_routes=["Route 6 North Shore"],
            languages_supported=["English", "Spanish"],
            notes="Cold-weather gear closet on site; limited family rooms remaining tonight.",
            updated_at_utc=now_utc,
        ),
        ShelterRecord(
            shelter_id="SHL-008",
            name="Riverbend North Annex",
            status=ResourceStatus.TEMPORARILY_CLOSED,
            contact=_contact(
                "555-0108",
                "north.annex@example.org",
                "790 Marina Way",
                RiverbendZip.HARBOR_BEND_55505,
            ),
            total_beds=25,
            available_beds=0,
            family_units_available=0,
            family_friendly=False,
            pets_allowed=False,
            accepts_walk_ins=False,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            check_in_window="Temporarily closed for synthetic facility maintenance",
            transit_routes=["Route 6 North Shore"],
            languages_supported=["English"],
            notes="Closed for scheduled roof maintenance; refer residents to Harbor Bend Warming Pavilion or Oakridge Hearth.",
            updated_at_utc=now_utc,
        ),
    ]


def build_synthetic_pantries(now_utc: datetime) -> list[FoodPantryRecord]:
    """Return strictly synthetic, Pydantic-validated food pantries with live shelf inventory."""
    return [
        FoodPantryRecord(
            pantry_id="FPT-001",
            name="Northbrook Community Cupboard",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0121",
                "northbrook.pantry@example.org",
                "145 Riverbend Way",
                RiverbendZip.NORTHBROOK_55501,
            ),
            hours_of_operation="Mon-Sat 09:00-19:00; Sun 11:00-15:00",
            offers_delivery=True,
            id_required=False,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.BRAILLE_SIGNAGE,
            ],
            dietary_options_supported=[
                DietaryOption.HALAL,
                DietaryOption.VEGETARIAN,
                DietaryOption.VEGAN,
                DietaryOption.DIABETIC_FRIENDLY,
                DietaryOption.LOW_SODIUM,
                DietaryOption.INFANT_FORMULA,
            ],
            languages_supported=["English", "Spanish", "Arabic"],
            transit_routes=["Route 1 Riverline", "Route 4 Civic Loop"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-001",
                    item_name="Halal Family Protein & Grain Box",
                    category="prepared_box",
                    dietary_tags=[DietaryOption.HALAL, DietaryOption.LOW_SODIUM],
                    quantity_available=32,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-002",
                    item_name="Diabetic-Friendly Fresh Produce Pack",
                    category="produce",
                    dietary_tags=[
                        DietaryOption.DIABETIC_FRIENDLY,
                        DietaryOption.LOW_SODIUM,
                        DietaryOption.VEGETARIAN,
                        DietaryOption.VEGAN,
                    ],
                    quantity_available=26,
                    unit="bag",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-003",
                    item_name="Infant Formula Stage 1 Powder",
                    category="infant_nutrition",
                    dietary_tags=[DietaryOption.INFANT_FORMULA],
                    quantity_available=3,
                    unit="canister",
                    stock_status="low_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-004",
                    item_name="Plant-Based Lentil & Oat Staple Bundle",
                    category="pantry_staple",
                    dietary_tags=[DietaryOption.VEGETARIAN, DietaryOption.VEGAN],
                    quantity_available=40,
                    unit="bundle",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-005",
                    item_name="Household Hygiene Add-On Kit",
                    category="hygiene_addon",
                    dietary_tags=[],
                    quantity_available=22,
                    unit="kit",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-002",
            name="Cedar Falls Neighbor Table",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0122",
                "cedarfalls.table@example.org",
                "320 Sycamore Ave",
                RiverbendZip.CEDAR_FALLS_55502,
            ),
            hours_of_operation="Mon-Fri 10:00-18:30; Sat 09:00-14:00",
            offers_delivery=False,
            id_required=False,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.ASL_INTERPRETER,
            ],
            dietary_options_supported=[
                DietaryOption.HALAL,
                DietaryOption.KOSHER,
                DietaryOption.VEGETARIAN,
                DietaryOption.GLUTEN_FREE,
                DietaryOption.ALLERGY_SAFE_NUT_FREE,
            ],
            languages_supported=["English", "Spanish", "Arabic", "ASL"],
            transit_routes=["Route 2 Cedar Express", "Route 4 Civic Loop"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-006",
                    item_name="Kosher Certified Weekly Pantry Box",
                    category="prepared_box",
                    dietary_tags=[DietaryOption.KOSHER, DietaryOption.VEGETARIAN],
                    quantity_available=19,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-007",
                    item_name="Halal Chicken & Chickpea Meal Pack",
                    category="protein",
                    dietary_tags=[DietaryOption.HALAL, DietaryOption.GLUTEN_FREE],
                    quantity_available=24,
                    unit="pack",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-008",
                    item_name="Allergy-Safe Nut-Free Kids Snack Kit",
                    category="prepared_box",
                    dietary_tags=[
                        DietaryOption.ALLERGY_SAFE_NUT_FREE,
                        DietaryOption.VEGETARIAN,
                    ],
                    quantity_available=35,
                    unit="kit",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-009",
                    item_name="Gluten-Free Brown Rice & Bean Pack",
                    category="pantry_staple",
                    dietary_tags=[
                        DietaryOption.GLUTEN_FREE,
                        DietaryOption.VEGETARIAN,
                        DietaryOption.VEGAN,
                    ],
                    quantity_available=28,
                    unit="pack",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-003",
            name="Willow Creek Fresh Market Pantry",
            status=ResourceStatus.LIMITED,
            contact=_contact(
                "555-0123",
                "willowcreek.pantry@example.org",
                "550 Willow Bend Rd",
                RiverbendZip.WILLOW_CREEK_55503,
            ),
            hours_of_operation="Tue-Sat 09:30-17:30",
            offers_delivery=False,
            id_required=False,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            dietary_options_supported=[
                DietaryOption.VEGETARIAN,
                DietaryOption.DIABETIC_FRIENDLY,
                DietaryOption.LOW_SODIUM,
                DietaryOption.INFANT_FORMULA,
            ],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 3 Valley Line"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-010",
                    item_name="Diabetic & Heart-Healthy Low-Sodium Box",
                    category="prepared_box",
                    dietary_tags=[
                        DietaryOption.DIABETIC_FRIENDLY,
                        DietaryOption.LOW_SODIUM,
                        DietaryOption.VEGETARIAN,
                    ],
                    quantity_available=21,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-011",
                    item_name="Infant Formula Gentle Ease Canister",
                    category="infant_nutrition",
                    dietary_tags=[DietaryOption.INFANT_FORMULA],
                    quantity_available=0,
                    unit="canister",
                    stock_status="out_of_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-012",
                    item_name="Seasonal Root Vegetable Produce Bag",
                    category="produce",
                    dietary_tags=[
                        DietaryOption.VEGETARIAN,
                        DietaryOption.VEGAN,
                        DietaryOption.GLUTEN_FREE,
                    ],
                    quantity_available=15,
                    unit="bag",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-004",
            name="South Valley Mobile Pantry Hub",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0124",
                "southvalley.mobile@example.org",
                "585 Riverfront Ave",
                RiverbendZip.WILLOW_CREEK_55503,
            ),
            hours_of_operation="Mon/Wed/Fri 11:00-19:00; delivery Tue/Thu",
            offers_delivery=True,
            id_required=False,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            dietary_options_supported=[
                DietaryOption.VEGETARIAN,
                DietaryOption.VEGAN,
                DietaryOption.GLUTEN_FREE,
                DietaryOption.LOW_SODIUM,
            ],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 3 Valley Line"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-013",
                    item_name="Vegan High-Protein Bean & Quinoa Crate",
                    category="protein",
                    dietary_tags=[
                        DietaryOption.VEGAN,
                        DietaryOption.VEGETARIAN,
                        DietaryOption.GLUTEN_FREE,
                    ],
                    quantity_available=30,
                    unit="crate",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-014",
                    item_name="Unsweetened Oat Milk & Cereal Pack",
                    category="dairy_alt",
                    dietary_tags=[
                        DietaryOption.VEGAN,
                        DietaryOption.LOW_SODIUM,
                        DietaryOption.ALLERGY_SAFE_NUT_FREE,
                    ],
                    quantity_available=18,
                    unit="pack",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-015",
                    item_name="Gluten-Free Rolled Oats & Fruit Bundle",
                    category="pantry_staple",
                    dietary_tags=[DietaryOption.GLUTEN_FREE, DietaryOption.VEGETARIAN],
                    quantity_available=4,
                    unit="bundle",
                    stock_status="low_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-005",
            name="Oakridge Family Harvest",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0125",
                "oakridge.harvest@example.org",
                "640 Oakridge Pkwy",
                RiverbendZip.OAKRIDGE_55504,
            ),
            hours_of_operation="Daily 08:30-19:30; same-day family delivery within Riverbend County",
            offers_delivery=True,
            id_required=False,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.QUIET_SENSORY_ROOM,
            ],
            dietary_options_supported=[
                DietaryOption.HALAL,
                DietaryOption.INFANT_FORMULA,
                DietaryOption.VEGETARIAN,
                DietaryOption.DIABETIC_FRIENDLY,
                DietaryOption.ALLERGY_SAFE_NUT_FREE,
            ],
            languages_supported=["English", "Spanish", "Mandarin"],
            transit_routes=["Route 5 Westside Connector"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-016",
                    item_name="Infant Formula Sensitive & Standard Assortment",
                    category="infant_nutrition",
                    dietary_tags=[
                        DietaryOption.INFANT_FORMULA,
                        DietaryOption.ALLERGY_SAFE_NUT_FREE,
                    ],
                    quantity_available=28,
                    unit="canister",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-017",
                    item_name="Halal Family Essentials 7-Day Box",
                    category="prepared_box",
                    dietary_tags=[
                        DietaryOption.HALAL,
                        DietaryOption.ALLERGY_SAFE_NUT_FREE,
                    ],
                    quantity_available=34,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-018",
                    item_name="Diabetic-Friendly Low-Glycemic Grocery Box",
                    category="prepared_box",
                    dietary_tags=[
                        DietaryOption.DIABETIC_FRIENDLY,
                        DietaryOption.LOW_SODIUM,
                    ],
                    quantity_available=20,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-019",
                    item_name="Diapers & Baby Hygiene Add-On Pack",
                    category="hygiene_addon",
                    dietary_tags=[DietaryOption.INFANT_FORMULA],
                    quantity_available=25,
                    unit="pack",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-006",
            name="Westside Senior & Homebound Pantry",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0126",
                "westside.seniorpantry@example.org",
                "672 Elmwood Terrace",
                RiverbendZip.OAKRIDGE_55504,
            ),
            hours_of_operation="Mon-Fri 09:00-16:00; doorstep delivery across ZIPs 55501-55505",
            offers_delivery=True,
            id_required=True,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.BRAILLE_SIGNAGE,
            ],
            dietary_options_supported=[
                DietaryOption.DIABETIC_FRIENDLY,
                DietaryOption.LOW_SODIUM,
                DietaryOption.VEGETARIAN,
            ],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 5 Westside Connector"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-020",
                    item_name="Low-Sodium Easy-Prep Senior Meal Box",
                    category="prepared_box",
                    dietary_tags=[
                        DietaryOption.LOW_SODIUM,
                        DietaryOption.DIABETIC_FRIENDLY,
                    ],
                    quantity_available=29,
                    unit="box",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-021",
                    item_name="Calcium-Fortified Soy Milk Pack",
                    category="dairy_alt",
                    dietary_tags=[
                        DietaryOption.VEGETARIAN,
                        DietaryOption.VEGAN,
                        DietaryOption.LOW_SODIUM,
                    ],
                    quantity_available=16,
                    unit="pack",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
        FoodPantryRecord(
            pantry_id="FPT-007",
            name="Harbor Bend Shoreline Pantry",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0127",
                "harborbend.pantry@example.org",
                "744 Shoreline Dr",
                RiverbendZip.HARBOR_BEND_55505,
            ),
            hours_of_operation="Mon-Sat 10:00-18:00; mobile van Thu/Sat",
            offers_delivery=True,
            id_required=False,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            dietary_options_supported=[
                DietaryOption.VEGETARIAN,
                DietaryOption.VEGAN,
                DietaryOption.INFANT_FORMULA,
                DietaryOption.GLUTEN_FREE,
            ],
            languages_supported=["English", "Spanish", "Vietnamese"],
            transit_routes=["Route 6 North Shore"],
            matching_items=[
                PantryItemStock(
                    item_sku="FP-ITEM-022",
                    item_name="Infant Formula Stage 1 & 2 Canister",
                    category="infant_nutrition",
                    dietary_tags=[DietaryOption.INFANT_FORMULA],
                    quantity_available=14,
                    unit="canister",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-023",
                    item_name="Gluten-Free Pasta & Marinara Family Pack",
                    category="pantry_staple",
                    dietary_tags=[
                        DietaryOption.GLUTEN_FREE,
                        DietaryOption.VEGETARIAN,
                        DietaryOption.VEGAN,
                    ],
                    quantity_available=23,
                    unit="pack",
                    stock_status="in_stock",
                ),
                PantryItemStock(
                    item_sku="FP-ITEM-024",
                    item_name="Fresh Shoreline Produce & Protein Box",
                    category="produce",
                    dietary_tags=[DietaryOption.VEGETARIAN, DietaryOption.LOW_SODIUM],
                    quantity_available=19,
                    unit="box",
                    stock_status="in_stock",
                ),
            ],
            updated_at_utc=now_utc,
        ),
    ]


def build_synthetic_clinics(now_utc: datetime) -> list[CommunityClinicRecord]:
    """Return strictly synthetic, Pydantic-validated Riverbend County community clinics."""
    return [
        CommunityClinicRecord(
            clinic_id="CLN-001",
            name="Riverbend Commons Health Center",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0141",
                "commons.clinic@example.org",
                "160 Civic Center Blvd",
                RiverbendZip.NORTHBROOK_55501,
            ),
            services=[
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.URGENT_NON_EMERGENCY,
                ClinicServiceType.PEDIATRICS,
                ClinicServiceType.PHARMACY_ASSISTANCE,
                ClinicServiceType.IMMUNIZATIONS,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=True,
            hours_of_operation="Mon-Sat 08:00-20:00; Sun 10:00-16:00",
            estimated_wait_minutes=25,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.ASL_INTERPRETER,
            ],
            languages_supported=["English", "Spanish", "ASL", "Arabic"],
            transit_routes=["Route 1 Riverline", "Route 4 Civic Loop"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-002",
            name="Northbrook Behavioral Wellness Clinic",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0142",
                "northbrook.behavioral@example.org",
                "195 Riverbend Way",
                RiverbendZip.NORTHBROOK_55501,
            ),
            services=[
                ClinicServiceType.BEHAVIORAL_HEALTH,
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.PHARMACY_ASSISTANCE,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=True,
            hours_of_operation="Mon-Fri 08:30-19:00; Sat 09:00-15:00",
            estimated_wait_minutes=20,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.QUIET_SENSORY_ROOM,
            ],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 1 Riverline"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-003",
            name="Cedar Falls Family & Prenatal Clinic",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0143",
                "cedarfalls.clinic@example.org",
                "335 Sycamore Ave",
                RiverbendZip.CEDAR_FALLS_55502,
            ),
            services=[
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.PEDIATRICS,
                ClinicServiceType.PRENATAL_CARE,
                ClinicServiceType.IMMUNIZATIONS,
                ClinicServiceType.PHARMACY_ASSISTANCE,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=True,
            hours_of_operation="Mon-Sat 08:00-18:30",
            estimated_wait_minutes=30,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.ASL_INTERPRETER,
            ],
            languages_supported=["English", "Spanish", "Arabic", "Vietnamese"],
            transit_routes=["Route 2 Cedar Express", "Route 4 Civic Loop"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-004",
            name="Willow Creek Urgent & Wound Care Clinic",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0144",
                "willowcreek.clinic@example.org",
                "562 Willow Bend Rd",
                RiverbendZip.WILLOW_CREEK_55503,
            ),
            services=[
                ClinicServiceType.URGENT_NON_EMERGENCY,
                ClinicServiceType.WOUND_CARE,
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.PHARMACY_ASSISTANCE,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=True,
            hours_of_operation="Daily 09:00-21:00",
            estimated_wait_minutes=35,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.MEDICAL_POWER_BACKUP,
            ],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 3 Valley Line"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-005",
            name="Oakridge Dental & Community Care",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0145",
                "oakridge.clinic@example.org",
                "655 Oakridge Pkwy",
                RiverbendZip.OAKRIDGE_55504,
            ),
            services=[
                ClinicServiceType.DENTAL_URGENT,
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.PEDIATRICS,
                ClinicServiceType.BEHAVIORAL_HEALTH,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=False,
            same_day_appointments=True,
            hours_of_operation="Mon-Fri 08:00-18:00",
            estimated_wait_minutes=40,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.BRAILLE_SIGNAGE,
            ],
            languages_supported=["English", "Spanish", "Mandarin"],
            transit_routes=["Route 5 Westside Connector"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-006",
            name="Harbor Bend Coastal Health Post",
            status=ResourceStatus.LIMITED,
            contact=_contact(
                "555-0146",
                "harborbend.clinic@example.org",
                "758 Shoreline Dr",
                RiverbendZip.HARBOR_BEND_55505,
            ),
            services=[
                ClinicServiceType.PRIMARY_CARE,
                ClinicServiceType.URGENT_NON_EMERGENCY,
                ClinicServiceType.WOUND_CARE,
                ClinicServiceType.IMMUNIZATIONS,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=False,
            hours_of_operation="Mon-Fri 09:00-17:00; Sat 09:00-13:00",
            estimated_wait_minutes=45,
            accessibility_features=[AccessibilityFeature.WHEELCHAIR_ACCESSIBLE],
            languages_supported=["English", "Spanish"],
            transit_routes=["Route 6 North Shore"],
            updated_at_utc=now_utc,
        ),
        CommunityClinicRecord(
            clinic_id="CLN-007",
            name="Cedar Falls Pharmacy & Dental Access Hub",
            status=ResourceStatus.OPEN,
            contact=_contact(
                "555-0147",
                "pharmacy.hub@example.org",
                "368 Cedar Creek Rd",
                RiverbendZip.CEDAR_FALLS_55502,
            ),
            services=[
                ClinicServiceType.PHARMACY_ASSISTANCE,
                ClinicServiceType.DENTAL_URGENT,
                ClinicServiceType.PRIMARY_CARE,
            ],
            sliding_scale_fee=True,
            accepts_uninsured=True,
            accepts_medicaid=True,
            walk_in_available=True,
            same_day_appointments=True,
            hours_of_operation="Mon-Sat 08:30-19:30",
            estimated_wait_minutes=15,
            accessibility_features=[
                AccessibilityFeature.WHEELCHAIR_ACCESSIBLE,
                AccessibilityFeature.BRAILLE_SIGNAGE,
            ],
            languages_supported=["English", "Spanish", "ASL"],
            transit_routes=["Route 2 Cedar Express"],
            updated_at_utc=now_utc,
        ),
    ]


def build_baseline_seed_records(
    now_utc: datetime,
) -> tuple[
    list[ShelterReservationOutput],
    list[tuple[EmergencyVoucherOutput, str]],
    list[ConsolidatedMemoryRecord],
]:
    """Build Pydantic-validated synthetic baseline reservations, vouchers, and memories."""
    today = now_utc.date()
    expires = now_utc + timedelta(hours=72)

    reservations = [
        ShelterReservationOutput(
            reservation_id="RES-SEED0001",
            shelter_id="SHL-001",
            shelter_name="Northbrook Haven Family Shelter",
            household_reference="HH-DEMO-001",
            beds_reserved=2,
            nights=2,
            check_in_date=today,
            check_in_window="15:00-22:00 daily; emergency family intake 24/7",
            shelter_phone="555-0101",
            shelter_address="120 Riverbend Way, Riverbend County 55501",
            remaining_beds_at_shelter=14,
            status="confirmed",
            human_confirmed=True,
            created_at_utc=now_utc,
        ),
    ]

    vouchers: list[tuple[EmergencyVoucherOutput, str]] = [
        (
            EmergencyVoucherOutput(
                voucher_id="VCH-SEED0001",
                redemption_code="RB-DEMO-0001",
                household_reference="HH-DEMO-001",
                zip_code=RiverbendZip.NORTHBROOK_55501,
                category=VoucherCategory.TRANSIT_PASS,
                amount_usd=35.00,
                remaining_household_daily_allowance_usd=215.00,
                expires_at_utc=expires,
                redemption_locations=["Northbrook Community Cupboard (FPT-001)"],
                human_confirmed=False,
                confirmation_threshold_applied=False,
                status="issued",
                issued_at_utc=now_utc,
            ),
            "Synthetic seed transit pass under $50 threshold for Riverbend County demo.",
        ),
        (
            EmergencyVoucherOutput(
                voucher_id="VCH-SEED0002",
                redemption_code="RB-CAP1-0002",
                household_reference="HH-CAP-TEST",
                zip_code=RiverbendZip.CEDAR_FALLS_55502,
                category=VoucherCategory.COLD_WEATHER_GEAR,
                amount_usd=120.00,
                remaining_household_daily_allowance_usd=130.00,
                expires_at_utc=expires,
                redemption_locations=["Cedar Falls Neighbor Table (FPT-002)"],
                human_confirmed=True,
                confirmation_threshold_applied=True,
                status="issued",
                issued_at_utc=now_utc,
            ),
            "Synthetic seed winter gear voucher (> $50 HITL confirmed) for daily-cap testing.",
        ),
        (
            EmergencyVoucherOutput(
                voucher_id="VCH-SEED0003",
                redemption_code="RB-CAP2-0003",
                household_reference="HH-CAP-TEST",
                zip_code=RiverbendZip.CEDAR_FALLS_55502,
                category=VoucherCategory.GROCERIES,
                amount_usd=90.00,
                remaining_household_daily_allowance_usd=40.00,
                expires_at_utc=expires,
                redemption_locations=["Cedar Falls Neighbor Table (FPT-002)"],
                human_confirmed=True,
                confirmation_threshold_applied=True,
                status="issued",
                issued_at_utc=now_utc,
            ),
            "Synthetic seed grocery voucher leaving $40.00 daily allowance for cap boundary tests.",
        ),
    ]

    memories = [
        ConsolidatedMemoryRecord(
            memory_id="MEM-SEED0001",
            session_id="seed-session-demo-001",
            household_reference="HH-DEMO-001",
            zip_code=RiverbendZip.NORTHBROOK_55501,
            persistent_preferences=[
                "wheelchair_accessible",
                "halal",
                "preferred_language:Spanish",
            ],
            completed_actions=["RES-SEED0001", "VCH-SEED0001"],
            open_needs=["Follow-up pediatric immunization clinic slot in 55501"],
            pii_redacted=True,
            consolidated_at_utc=now_utc,
        ),
    ]

    return reservations, vouchers, memories


# ---------------------------------------------------------------------------
# Seeding & Integrity Verification Logic
# ---------------------------------------------------------------------------


def _drop_all_tables(conn: sqlite3.Connection) -> None:
    tables = (
        "audit_intent_outcome_log",
        "consolidated_memories",
        "emergency_vouchers",
        "shelter_reservations",
        "pantry_inventory",
        "community_clinics",
        "food_pantries",
        "shelters",
        "seed_metadata",
    )
    for table in tables:
        conn.execute(f"DROP TABLE IF EXISTS {table}")


def verify_synthetic_integrity(conn: sqlite3.Connection) -> dict[str, int]:
    """Verify every directory row strictly adheres to Riverbend County synthetic boundaries."""
    counts: dict[str, int] = {}

    for table, id_col in (
        ("shelters", "shelter_id"),
        ("food_pantries", "pantry_id"),
        ("community_clinics", "clinic_id"),
    ):
        rows = conn.execute(
            f"SELECT {id_col}, zip_code, phone, email FROM {table}"
        ).fetchall()
        counts[table] = len(rows)
        for rec_id, zip_code, phone, email in rows:
            if zip_code not in VALID_RIVERBEND_ZIPS:
                raise ValueError(
                    f"Non-synthetic ZIP '{zip_code}' detected in {table}.{rec_id}"
                )
            if not _PHONE_RE.match(phone):
                raise ValueError(
                    f"Non-synthetic phone '{phone}' detected in {table}.{rec_id}"
                )
            if not _EMAIL_RE.match(email):
                raise ValueError(
                    f"Non-synthetic email '{email}' detected in {table}.{rec_id}"
                )

    for table in (
        "pantry_inventory",
        "shelter_reservations",
        "emergency_vouchers",
        "consolidated_memories",
    ):
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    return counts


def seed_database(
    db_path: Path = DEFAULT_DB_PATH,
    *,
    reset: bool = False,
    verify_only: bool = False,
    allowed_base: Path = DEFAULT_DATA_DIR,
) -> dict[str, int]:
    """Create tables and idempotently seed synthetic Riverbend County records.

    Args:
        db_path: Target SQLite file path inside `allowed_base`.
        reset: If True, drop and recreate all tables from a clean baseline.
        verify_only: If True, skip mutations and only verify synthetic invariants.
        allowed_base: Directory boundary enforced against path traversal.

    Returns:
        Dictionary of verified row counts per table.
    """
    safe_path = resolve_safe_db_path(db_path, allowed_base=allowed_base)
    safe_path.parent.mkdir(parents=True, exist_ok=True)

    now_utc = datetime.now(timezone.utc).replace(microsecond=0)

    with sqlite3.connect(safe_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")

        if verify_only:
            counts = verify_synthetic_integrity(conn)
            logger.info(
                "Synthetic database integrity verified",
                extra={"structured": {"db_path": str(safe_path), "counts": counts}},
            )
            return counts

        if reset:
            _drop_all_tables(conn)

        for ddl in DDL_STATEMENTS:
            conn.execute(ddl)

        shelters = build_synthetic_shelters(now_utc)
        pantries = build_synthetic_pantries(now_utc)
        clinics = build_synthetic_clinics(now_utc)
        reservations, vouchers, memories = build_baseline_seed_records(now_utc)

        for s in shelters:
            conn.execute(
                """
                INSERT INTO shelters (
                    shelter_id, name, status, phone, email, street_address,
                    zip_code, neighborhood, total_beds, available_beds,
                    family_units_available, family_friendly, pets_allowed,
                    accepts_walk_ins, accessibility_features_json, check_in_window,
                    transit_routes_json, languages_supported_json, notes, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(shelter_id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    phone = excluded.phone,
                    email = excluded.email,
                    street_address = excluded.street_address,
                    zip_code = excluded.zip_code,
                    neighborhood = excluded.neighborhood,
                    total_beds = excluded.total_beds,
                    available_beds = excluded.available_beds,
                    family_units_available = excluded.family_units_available,
                    family_friendly = excluded.family_friendly,
                    pets_allowed = excluded.pets_allowed,
                    accepts_walk_ins = excluded.accepts_walk_ins,
                    accessibility_features_json = excluded.accessibility_features_json,
                    check_in_window = excluded.check_in_window,
                    transit_routes_json = excluded.transit_routes_json,
                    languages_supported_json = excluded.languages_supported_json,
                    notes = excluded.notes,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    s.shelter_id,
                    s.name,
                    s.status.value,
                    s.contact.phone,
                    s.contact.email,
                    s.contact.street_address,
                    s.contact.zip_code.value,
                    s.contact.neighborhood,
                    s.total_beds,
                    s.available_beds,
                    s.family_units_available,
                    int(s.family_friendly),
                    int(s.pets_allowed),
                    int(s.accepts_walk_ins),
                    json.dumps([f.value for f in s.accessibility_features]),
                    s.check_in_window,
                    json.dumps(s.transit_routes),
                    json.dumps(s.languages_supported),
                    s.notes,
                    s.updated_at_utc.isoformat(),
                ),
            )

        for p in pantries:
            conn.execute(
                """
                INSERT INTO food_pantries (
                    pantry_id, name, status, phone, email, street_address,
                    zip_code, neighborhood, hours_of_operation, offers_delivery,
                    id_required, accessibility_features_json, dietary_options_json,
                    languages_supported_json, transit_routes_json, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pantry_id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    phone = excluded.phone,
                    email = excluded.email,
                    street_address = excluded.street_address,
                    zip_code = excluded.zip_code,
                    neighborhood = excluded.neighborhood,
                    hours_of_operation = excluded.hours_of_operation,
                    offers_delivery = excluded.offers_delivery,
                    id_required = excluded.id_required,
                    accessibility_features_json = excluded.accessibility_features_json,
                    dietary_options_json = excluded.dietary_options_json,
                    languages_supported_json = excluded.languages_supported_json,
                    transit_routes_json = excluded.transit_routes_json,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    p.pantry_id,
                    p.name,
                    p.status.value,
                    p.contact.phone,
                    p.contact.email,
                    p.contact.street_address,
                    p.contact.zip_code.value,
                    p.contact.neighborhood,
                    p.hours_of_operation,
                    int(p.offers_delivery),
                    int(p.id_required),
                    json.dumps([f.value for f in p.accessibility_features]),
                    json.dumps([d.value for d in p.dietary_options_supported]),
                    json.dumps(p.languages_supported),
                    json.dumps(p.transit_routes),
                    p.updated_at_utc.isoformat(),
                ),
            )
            for item in p.matching_items:
                conn.execute(
                    """
                    INSERT INTO pantry_inventory (
                        pantry_id, item_sku, item_name, category,
                        dietary_tags_json, quantity_available, unit, stock_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(pantry_id, item_sku) DO UPDATE SET
                        item_name = excluded.item_name,
                        category = excluded.category,
                        dietary_tags_json = excluded.dietary_tags_json,
                        quantity_available = excluded.quantity_available,
                        unit = excluded.unit,
                        stock_status = excluded.stock_status
                    """,
                    (
                        p.pantry_id,
                        item.item_sku,
                        item.item_name,
                        item.category,
                        json.dumps([d.value for d in item.dietary_tags]),
                        item.quantity_available,
                        item.unit,
                        item.stock_status,
                    ),
                )

        for c in clinics:
            conn.execute(
                """
                INSERT INTO community_clinics (
                    clinic_id, name, status, phone, email, street_address,
                    zip_code, neighborhood, services_json, sliding_scale_fee,
                    accepts_uninsured, accepts_medicaid, walk_in_available,
                    same_day_appointments, hours_of_operation, estimated_wait_minutes,
                    accessibility_features_json, languages_supported_json,
                    transit_routes_json, non_emergency_notice, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(clinic_id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    phone = excluded.phone,
                    email = excluded.email,
                    street_address = excluded.street_address,
                    zip_code = excluded.zip_code,
                    neighborhood = excluded.neighborhood,
                    services_json = excluded.services_json,
                    sliding_scale_fee = excluded.sliding_scale_fee,
                    accepts_uninsured = excluded.accepts_uninsured,
                    accepts_medicaid = excluded.accepts_medicaid,
                    walk_in_available = excluded.walk_in_available,
                    same_day_appointments = excluded.same_day_appointments,
                    hours_of_operation = excluded.hours_of_operation,
                    estimated_wait_minutes = excluded.estimated_wait_minutes,
                    accessibility_features_json = excluded.accessibility_features_json,
                    languages_supported_json = excluded.languages_supported_json,
                    transit_routes_json = excluded.transit_routes_json,
                    non_emergency_notice = excluded.non_emergency_notice,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    c.clinic_id,
                    c.name,
                    c.status.value,
                    c.contact.phone,
                    c.contact.email,
                    c.contact.street_address,
                    c.contact.zip_code.value,
                    c.contact.neighborhood,
                    json.dumps([svc.value for svc in c.services]),
                    int(c.sliding_scale_fee),
                    int(c.accepts_uninsured),
                    int(c.accepts_medicaid),
                    int(c.walk_in_available),
                    int(c.same_day_appointments),
                    c.hours_of_operation,
                    c.estimated_wait_minutes,
                    json.dumps([f.value for f in c.accessibility_features]),
                    json.dumps(c.languages_supported),
                    json.dumps(c.transit_routes),
                    c.non_emergency_notice,
                    c.updated_at_utc.isoformat(),
                ),
            )

        for r in reservations:
            conn.execute(
                """
                INSERT OR IGNORE INTO shelter_reservations (
                    reservation_id, shelter_id, household_reference, beds_reserved,
                    nights, requires_family_unit, has_pets, accessibility_needs_json,
                    check_in_date, special_notes, status, human_confirmed, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r.reservation_id,
                    r.shelter_id,
                    r.household_reference,
                    r.beds_reserved,
                    r.nights,
                    1,
                    0,
                    json.dumps([AccessibilityFeature.WHEELCHAIR_ACCESSIBLE.value]),
                    r.check_in_date.isoformat(),
                    "Synthetic seed reservation.",
                    r.status,
                    int(r.human_confirmed),
                    r.created_at_utc.isoformat(),
                ),
            )

        for v, justification in vouchers:
            conn.execute(
                """
                INSERT OR IGNORE INTO emergency_vouchers (
                    voucher_id, redemption_code, household_reference, zip_code,
                    category, amount_cents, justification, redemption_locations_json,
                    human_confirmed, confirmation_threshold_applied, status,
                    issued_date_utc, issued_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    v.voucher_id,
                    v.redemption_code,
                    v.household_reference,
                    v.zip_code.value,
                    v.category.value,
                    round(v.amount_usd * 100),
                    justification,
                    json.dumps(v.redemption_locations),
                    int(v.human_confirmed),
                    int(v.confirmation_threshold_applied),
                    v.status,
                    v.issued_at_utc.date().isoformat(),
                    v.issued_at_utc.isoformat(),
                    v.expires_at_utc.isoformat(),
                ),
            )

        for m in memories:
            conn.execute(
                """
                INSERT OR IGNORE INTO consolidated_memories (
                    memory_id, session_id, household_reference, zip_code,
                    persistent_preferences_json, completed_actions_json,
                    open_needs_json, pii_redacted, consolidated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    m.memory_id,
                    m.session_id,
                    m.household_reference,
                    m.zip_code.value if m.zip_code else None,
                    json.dumps(m.persistent_preferences),
                    json.dumps(m.completed_actions),
                    json.dumps(m.open_needs),
                    1,
                    m.consolidated_at_utc.isoformat(),
                ),
            )

        metadata_rows = (
            ("schema_version", SCHEMA_VERSION),
            ("county_name", COUNTY_NAME),
            ("synthetic_data_only", "true"),
            ("seeded_at_utc", now_utc.isoformat()),
        )
        conn.executemany(
            """
            INSERT INTO seed_metadata (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            metadata_rows,
        )

        counts = verify_synthetic_integrity(conn)
        conn.commit()

    logger.info(
        "Riverbend County synthetic SQLite database seeded successfully",
        extra={
            "structured": {
                "db_path": str(safe_path),
                "county": COUNTY_NAME,
                "reset": reset,
                "schema_version": SCHEMA_VERSION,
                "counts": counts,
            }
        },
    )
    return counts


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed the synthetic Riverbend County AidBridge SQLite database."
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"SQLite output path inside data/ (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Drop and recreate all tables before reseeding.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify synthetic integrity invariants without modifying the database.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        seed_database(
            db_path=args.db_path,
            reset=args.reset,
            verify_only=args.verify_only,
        )
    except Exception as exc:
        logger.error(
            "Failed to seed Riverbend County synthetic database",
            extra={"structured": {"error_type": type(exc).__name__, "detail": str(exc)}},
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
