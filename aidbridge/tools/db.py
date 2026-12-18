"""Parameterized SQLite repository (with optional Firestore / Vertex AI Search hooks).

Security controls:
- Strict trailing-separator directory confinement preventing path traversal.
- 100% parameterized SQL queries (`?` placeholders) — zero string interpolation.
- `BEGIN IMMEDIATE` transactions for atomic shelter bed decrements and daily voucher caps.
- Safe exception wrapping (`RepositoryError`) so raw SQLite errors are never leaked to users/LLMs.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import string
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from aidbridge.config import AidBridgeSettings, get_settings
from aidbridge.observability.logging import get_structured_logger
from aidbridge.observability.pii_redaction import redact_text
from aidbridge.schemas import (
    MAX_HOUSEHOLD_DAILY_VOUCHER_USD,
    AccessibilityFeature,
    CheckFoodPantryInventoryInput,
    ClinicServiceType,
    CommunityClinicRecord,
    ConsolidatedMemoryRecord,
    ContactInfo,
    DietaryOption,
    EmergencyVoucherOutput,
    FindCommunityClinicsInput,
    FoodPantryRecord,
    IntentOutcomeAuditRecord,
    IssueEmergencySupplyVoucherInput,
    PantryItemStock,
    ReserveShelterBedsInput,
    ResourceStatus,
    RiverbendZip,
    SearchEmergencySheltersInput,
    ShelterRecord,
    ShelterReservationOutput,
)

logger = get_structured_logger("tools.db")

_CODE_ALPHABET = string.ascii_uppercase + string.digits


class RepositoryError(RuntimeError):
    """Safe domain wrapper around persistence errors without leaking SQL details."""


class InsufficientCapacityError(RepositoryError):
    """Raised when a shelter cannot satisfy requested beds, family units, pets, or accessibility."""

    def __init__(self, message: str, *, alternatives: Optional[list[str]] = None) -> None:
        super().__init__(message)
        self.alternatives = alternatives or []


class ResourceNotFoundError(RepositoryError):
    """Raised when a target facility ID does not exist in Riverbend County."""


class VoucherDailyCapExceededError(RepositoryError):
    """Raised when issuing a voucher would breach the $250 household daily allowance."""

    def __init__(self, message: str, *, remaining_allowance_usd: float) -> None:
        super().__init__(message)
        self.remaining_allowance_usd = remaining_allowance_usd


def _secure_code(length: int) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def resolve_confined_db_path(db_path: Path, allowed_base: Path) -> Path:
    """Resolve `db_path` and verify it remains strictly within `allowed_base`."""
    if ".." in db_path.parts:
        raise RepositoryError("Database path cannot contain parent traversal segments.")
    base_resolved = allowed_base.resolve()
    resolved = db_path.resolve()
    base_prefix = str(base_resolved).rstrip(os.sep) + os.sep
    if not str(resolved).startswith(base_prefix):
        raise RepositoryError("Database path escapes configured data directory boundary.")
    if resolved.suffix not in {".db", ".sqlite", ".sqlite3"}:
        raise RepositoryError("Database file must use an allowed SQLite extension.")
    return resolved


class ReliefDatabaseRepository:
    """Thread-safe parameterized SQLite repository for Riverbend County relief data."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        allowed_base: Optional[Path] = None,
        settings: Optional[AidBridgeSettings] = None,
    ) -> None:
        cfg = settings or get_settings()
        base = allowed_base or cfg.data_dir
        target = db_path or cfg.db_path
        self._db_path = resolve_confined_db_path(target, base)
        self._enable_firestore = cfg.enable_firestore_directory
        self._firestore_prefix = cfg.firestore_collection_prefix
        self._vertex_search_datastore = cfg.vertex_ai_search_datastore_id

    @property
    def db_path(self) -> Path:
        return self._db_path

    @contextmanager
    def _connect(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        if not self._db_path.is_file():
            raise RepositoryError(
                "Riverbend County database has not been seeded yet. Run scripts/seed_synthetic_data.py."
            )
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(
                self._db_path,
                timeout=10.0,
                isolation_level=None if immediate else "",
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if immediate:
                conn.execute("COMMIT")
            else:
                conn.commit()
        except (
            InsufficientCapacityError,
            ResourceNotFoundError,
            VoucherDailyCapExceededError,
        ):
            if conn is not None:
                conn.rollback()
            raise
        except sqlite3.Error as exc:
            if conn is not None:
                conn.rollback()
            logger.error(
                "SQLite repository operation failed",
                extra={"structured": {"error_type": type(exc).__name__}},
            )
            raise RepositoryError(
                "The Riverbend County resource database is temporarily unavailable."
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    # ------------------------------------------------------------------
    # Row Deserializers (Validated through Strict Pydantic v2 Models)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_shelter(row: sqlite3.Row) -> ShelterRecord:
        return ShelterRecord(
            shelter_id=row["shelter_id"],
            name=row["name"],
            status=ResourceStatus(row["status"]),
            contact=ContactInfo(
                phone=row["phone"],
                email=row["email"],
                street_address=row["street_address"],
                zip_code=RiverbendZip(row["zip_code"]),
                neighborhood=row["neighborhood"],
            ),
            total_beds=int(row["total_beds"]),
            available_beds=int(row["available_beds"]),
            family_units_available=int(row["family_units_available"]),
            family_friendly=bool(row["family_friendly"]),
            pets_allowed=bool(row["pets_allowed"]),
            accepts_walk_ins=bool(row["accepts_walk_ins"]),
            accessibility_features=[
                AccessibilityFeature(x)
                for x in json.loads(row["accessibility_features_json"])
            ],
            check_in_window=row["check_in_window"],
            transit_routes=json.loads(row["transit_routes_json"]),
            languages_supported=json.loads(row["languages_supported_json"]),
            notes=row["notes"],
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )

    @staticmethod
    def _row_to_pantry(
        row: sqlite3.Row, items: list[PantryItemStock]
    ) -> FoodPantryRecord:
        return FoodPantryRecord(
            pantry_id=row["pantry_id"],
            name=row["name"],
            status=ResourceStatus(row["status"]),
            contact=ContactInfo(
                phone=row["phone"],
                email=row["email"],
                street_address=row["street_address"],
                zip_code=RiverbendZip(row["zip_code"]),
                neighborhood=row["neighborhood"],
            ),
            hours_of_operation=row["hours_of_operation"],
            offers_delivery=bool(row["offers_delivery"]),
            id_required=bool(row["id_required"]),
            accessibility_features=[
                AccessibilityFeature(x)
                for x in json.loads(row["accessibility_features_json"])
            ],
            dietary_options_supported=[
                DietaryOption(x) for x in json.loads(row["dietary_options_json"])
            ],
            languages_supported=json.loads(row["languages_supported_json"]),
            transit_routes=json.loads(row["transit_routes_json"]),
            matching_items=items,
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )

    @staticmethod
    def _row_to_clinic(row: sqlite3.Row) -> CommunityClinicRecord:
        return CommunityClinicRecord(
            clinic_id=row["clinic_id"],
            name=row["name"],
            status=ResourceStatus(row["status"]),
            contact=ContactInfo(
                phone=row["phone"],
                email=row["email"],
                street_address=row["street_address"],
                zip_code=RiverbendZip(row["zip_code"]),
                neighborhood=row["neighborhood"],
            ),
            services=[ClinicServiceType(x) for x in json.loads(row["services_json"])],
            sliding_scale_fee=bool(row["sliding_scale_fee"]),
            accepts_uninsured=bool(row["accepts_uninsured"]),
            accepts_medicaid=bool(row["accepts_medicaid"]),
            walk_in_available=bool(row["walk_in_available"]),
            same_day_appointments=bool(row["same_day_appointments"]),
            hours_of_operation=row["hours_of_operation"],
            estimated_wait_minutes=int(row["estimated_wait_minutes"]),
            accessibility_features=[
                AccessibilityFeature(x)
                for x in json.loads(row["accessibility_features_json"])
            ],
            languages_supported=json.loads(row["languages_supported_json"]),
            transit_routes=json.loads(row["transit_routes_json"]),
            non_emergency_notice=row["non_emergency_notice"],
            updated_at_utc=datetime.fromisoformat(row["updated_at_utc"]),
        )

    # ------------------------------------------------------------------
    # Read Queries
    # ------------------------------------------------------------------

    def search_shelters(
        self, query: SearchEmergencySheltersInput
    ) -> list[ShelterRecord]:
        clauses: list[str] = []
        params: list[Any] = []

        if query.zip_code is not None:
            clauses.append("zip_code = ?")
            params.append(query.zip_code.value)

        if not query.include_full:
            clauses.append("status IN (?, ?)")
            params.extend([ResourceStatus.OPEN.value, ResourceStatus.LIMITED.value])
            clauses.append("available_beds >= ?")
            params.append(query.min_available_beds)

        if query.family_friendly is not None:
            clauses.append("family_friendly = ?")
            params.append(int(query.family_friendly))

        if query.pets_allowed is not None:
            clauses.append("pets_allowed = ?")
            params.append(int(query.pets_allowed))

        if query.accepts_walk_ins is not None:
            clauses.append("accepts_walk_ins = ?")
            params.append(int(query.accepts_walk_ins))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM shelters {where_sql} "
            "ORDER BY available_beds DESC, shelter_id ASC"
        )

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        results: list[ShelterRecord] = []
        req_access = set(query.required_accessibility)
        for row in rows:
            record = self._row_to_shelter(row)
            if req_access and not req_access.issubset(set(record.accessibility_features)):
                continue
            results.append(record)
            if len(results) >= query.max_results:
                break
        return results

    def search_food_pantries(
        self, query: CheckFoodPantryInventoryInput
    ) -> list[FoodPantryRecord]:
        clauses: list[str] = ["status != ?"]
        params: list[Any] = [ResourceStatus.TEMPORARILY_CLOSED.value]

        if query.zip_code is not None:
            clauses.append("zip_code = ?")
            params.append(query.zip_code.value)

        if query.requires_delivery:
            clauses.append("offers_delivery = ?")
            params.append(1)

        sql = (
            f"SELECT * FROM food_pantries WHERE {' AND '.join(clauses)} "
            "ORDER BY offers_delivery DESC, pantry_id ASC"
        )

        required_dietary = set(query.dietary_needs)
        if query.requires_infant_formula:
            required_dietary.add(DietaryOption.INFANT_FORMULA)

        with self._connect() as conn:
            pantry_rows = conn.execute(sql, params).fetchall()
            matched: list[FoodPantryRecord] = []
            for p_row in pantry_rows:
                inv_rows = conn.execute(
                    "SELECT * FROM pantry_inventory WHERE pantry_id = ? ORDER BY quantity_available DESC",
                    (p_row["pantry_id"],),
                ).fetchall()

                all_items: list[PantryItemStock] = [
                    PantryItemStock(
                        item_sku=ir["item_sku"],
                        item_name=ir["item_name"],
                        category=ir["category"],
                        dietary_tags=[
                            DietaryOption(t) for t in json.loads(ir["dietary_tags_json"])
                        ],
                        quantity_available=int(ir["quantity_available"]),
                        unit=ir["unit"],
                        stock_status=ir["stock_status"],
                    )
                    for ir in inv_rows
                ]

                available_items = [
                    item
                    for item in all_items
                    if item.quantity_available > 0
                    and (query.include_low_stock or item.stock_status == "in_stock")
                ]

                if required_dietary:
                    filtered_items = [
                        item
                        for item in available_items
                        if any(tag in required_dietary for tag in item.dietary_tags)
                    ]
                    if query.requires_infant_formula:
                        has_formula = any(
                            DietaryOption.INFANT_FORMULA in item.dietary_tags
                            and item.quantity_available > 0
                            for item in filtered_items
                        )
                        if not has_formula:
                            continue
                    if not filtered_items:
                        continue
                    items_to_return = filtered_items
                else:
                    items_to_return = available_items

                pantry = self._row_to_pantry(p_row, items_to_return)
                matched.append(pantry)

        matched.sort(
            key=lambda p: (
                sum(i.quantity_available for i in p.matching_items),
                int(p.offers_delivery),
            ),
            reverse=True,
        )
        return matched[: query.max_results]

    def search_clinics(
        self, query: FindCommunityClinicsInput
    ) -> list[CommunityClinicRecord]:
        clauses: list[str] = ["status != ?"]
        params: list[Any] = [ResourceStatus.TEMPORARILY_CLOSED.value]

        if query.zip_code is not None:
            clauses.append("zip_code = ?")
            params.append(query.zip_code.value)

        if query.sliding_scale_required:
            clauses.append("sliding_scale_fee = ?")
            params.append(1)

        if query.accepts_uninsured:
            clauses.append("accepts_uninsured = ?")
            params.append(1)

        if query.walk_in_available is not None:
            clauses.append("walk_in_available = ?")
            params.append(int(query.walk_in_available))

        sql = (
            f"SELECT * FROM community_clinics WHERE {' AND '.join(clauses)} "
            "ORDER BY estimated_wait_minutes ASC, clinic_id ASC"
        )

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        req_services = set(query.service_types)
        req_access = set(query.required_accessibility)
        lang_lower = query.language_needed.lower() if query.language_needed else None

        results: list[CommunityClinicRecord] = []
        for row in rows:
            clinic = self._row_to_clinic(row)
            if req_services and not req_services.issubset(set(clinic.services)):
                continue
            if req_access and not req_access.issubset(set(clinic.accessibility_features)):
                continue
            if lang_lower and not any(
                lang.lower() == lang_lower for lang in clinic.languages_supported
            ):
                continue
            results.append(clinic)
            if len(results) >= query.max_results:
                break
        return results

    def get_shelter_by_id(self, shelter_id: str) -> Optional[ShelterRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM shelters WHERE shelter_id = ?", (shelter_id,)
            ).fetchone()
            return self._row_to_shelter(row) if row is not None else None

    def get_household_daily_voucher_total_cents(
        self, household_reference: str, *, utc_day: Optional[str] = None
    ) -> int:
        day_str = utc_day or datetime.now(timezone.utc).date().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(amount_cents), 0) AS total_cents
                FROM emergency_vouchers
                WHERE household_reference = ? AND issued_date_utc = ? AND status != ?
                """,
                (household_reference, day_str, "voided"),
            ).fetchone()
            return int(row["total_cents"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Atomic State-Mutating Operations (Called Only After HITL/Policy Pass)
    # ------------------------------------------------------------------

    def commit_shelter_reservation(
        self,
        request: ReserveShelterBedsInput,
        *,
        human_confirmed: bool,
    ) -> ShelterReservationOutput:
        """Atomically verify constraints, decrement shelter beds, and insert reservation."""
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        safe_notes = redact_text(request.special_notes)

        with self._connect(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM shelters WHERE shelter_id = ?", (request.shelter_id,)
            ).fetchone()
            if row is None:
                raise ResourceNotFoundError(
                    f"Shelter '{request.shelter_id}' was not found in Riverbend County."
                )

            shelter = self._row_to_shelter(row)

            # Query open alternatives inside the same snapshot for rich guided recovery.
            alt_rows = conn.execute(
                """
                SELECT shelter_id, name, zip_code, available_beds
                FROM shelters
                WHERE shelter_id != ? AND status IN (?, ?) AND available_beds >= ?
                ORDER BY available_beds DESC
                LIMIT 3
                """,
                (
                    request.shelter_id,
                    ResourceStatus.OPEN.value,
                    ResourceStatus.LIMITED.value,
                    request.beds_requested,
                ),
            ).fetchall()
            alternatives = [
                f"{r['shelter_id']} ({r['name']}, ZIP {r['zip_code']}, {r['available_beds']} beds open)"
                for r in alt_rows
            ]

            if shelter.status in {ResourceStatus.FULL, ResourceStatus.TEMPORARILY_CLOSED}:
                raise InsufficientCapacityError(
                    f"{shelter.name} ({shelter.shelter_id}) is currently {shelter.status.value} "
                    "and cannot accept new bed reservations.",
                    alternatives=alternatives,
                )
            if shelter.available_beds < request.beds_requested:
                raise InsufficientCapacityError(
                    f"{shelter.name} ({shelter.shelter_id}) only has {shelter.available_beds} "
                    f"bed(s) open, fewer than the {request.beds_requested} requested.",
                    alternatives=alternatives,
                )
            if request.requires_family_unit and (
                not shelter.family_friendly or shelter.family_units_available < 1
            ):
                raise InsufficientCapacityError(
                    f"{shelter.name} ({shelter.shelter_id}) does not currently have an open family unit.",
                    alternatives=alternatives,
                )
            if request.has_pets and not shelter.pets_allowed:
                raise InsufficientCapacityError(
                    f"{shelter.name} ({shelter.shelter_id}) does not accommodate companion pets.",
                    alternatives=alternatives,
                )
            missing_access = set(request.accessibility_needs) - set(
                shelter.accessibility_features
            )
            if missing_access:
                missing_str = ", ".join(sorted(f.value for f in missing_access))
                raise InsufficientCapacityError(
                    f"{shelter.name} ({shelter.shelter_id}) lacks required accessibility feature(s): {missing_str}.",
                    alternatives=alternatives,
                )

            new_available_beds = shelter.available_beds - request.beds_requested
            new_family_units = (
                shelter.family_units_available - 1
                if request.requires_family_unit
                else shelter.family_units_available
            )
            new_status = (
                ResourceStatus.FULL.value
                if new_available_beds == 0
                else (
                    ResourceStatus.LIMITED.value
                    if new_available_beds <= 3
                    else ResourceStatus.OPEN.value
                )
            )

            conn.execute(
                """
                UPDATE shelters
                SET available_beds = ?,
                    family_units_available = ?,
                    status = ?,
                    updated_at_utc = ?
                WHERE shelter_id = ?
                """,
                (
                    new_available_beds,
                    new_family_units,
                    new_status,
                    now_utc.isoformat(),
                    shelter.shelter_id,
                ),
            )

            reservation_id = f"RES-{_secure_code(8)}"
            conn.execute(
                """
                INSERT INTO shelter_reservations (
                    reservation_id, shelter_id, household_reference, beds_reserved,
                    nights, requires_family_unit, has_pets, accessibility_needs_json,
                    check_in_date, special_notes, status, human_confirmed, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    reservation_id,
                    shelter.shelter_id,
                    request.household_reference,
                    request.beds_requested,
                    request.nights,
                    int(request.requires_family_unit),
                    int(request.has_pets),
                    json.dumps([f.value for f in request.accessibility_needs]),
                    request.check_in_date.isoformat(),
                    safe_notes,
                    "confirmed",
                    int(human_confirmed),
                    now_utc.isoformat(),
                ),
            )

        return ShelterReservationOutput(
            reservation_id=reservation_id,
            shelter_id=shelter.shelter_id,
            shelter_name=shelter.name,
            household_reference=request.household_reference,
            beds_reserved=request.beds_requested,
            nights=request.nights,
            check_in_date=request.check_in_date,
            check_in_window=shelter.check_in_window,
            shelter_phone=shelter.contact.phone,
            shelter_address=(
                f"{shelter.contact.street_address}, Riverbend County {shelter.contact.zip_code.value}"
            ),
            remaining_beds_at_shelter=new_available_beds,
            status="confirmed",
            human_confirmed=human_confirmed,
            created_at_utc=now_utc,
        )

    def commit_emergency_voucher(
        self,
        request: IssueEmergencySupplyVoucherInput,
        *,
        human_confirmed: bool,
    ) -> EmergencyVoucherOutput:
        """Atomically enforce household daily voucher cap and persist the issued voucher."""
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        expires_utc = now_utc + timedelta(hours=72)
        day_str = now_utc.date().isoformat()
        amount_cents = round(request.amount_usd * 100)
        daily_cap_cents = round(MAX_HOUSEHOLD_DAILY_VOUCHER_USD * 100)
        safe_justification = redact_text(request.justification)

        with self._connect(immediate=True) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(amount_cents), 0) AS total_cents
                FROM emergency_vouchers
                WHERE household_reference = ? AND issued_date_utc = ? AND status != ?
                """,
                (request.household_reference, day_str, "voided"),
            ).fetchone()
            used_today_cents = int(row["total_cents"]) if row is not None else 0
            remaining_before_cents = max(0, daily_cap_cents - used_today_cents)

            if used_today_cents + amount_cents > daily_cap_cents:
                raise VoucherDailyCapExceededError(
                    f"Issuing ${request.amount_usd:.2f} would exceed Riverbend County's "
                    f"${MAX_HOUSEHOLD_DAILY_VOUCHER_USD:.2f} daily household voucher limit "
                    f"(remaining today: ${remaining_before_cents / 100:.2f}).",
                    remaining_allowance_usd=round(remaining_before_cents / 100, 2),
                )

            partner_rows = conn.execute(
                """
                SELECT pantry_id AS fid, name FROM food_pantries
                WHERE zip_code = ? AND status != ?
                UNION ALL
                SELECT clinic_id AS fid, name FROM community_clinics
                WHERE zip_code = ? AND status != ?
                LIMIT 3
                """,
                (
                    request.zip_code.value,
                    ResourceStatus.TEMPORARILY_CLOSED.value,
                    request.zip_code.value,
                    ResourceStatus.TEMPORARILY_CLOSED.value,
                ),
            ).fetchall()
            redemption_locations = [f"{r['name']} ({r['fid']})" for r in partner_rows]
            if not redemption_locations:
                redemption_locations = ["Riverbend County Relief Desk (SHL-001)"]

            voucher_id = f"VCH-{_secure_code(8)}"
            redemption_code = f"RB-{_secure_code(4)}-{_secure_code(4)}"
            remaining_after_usd = round(
                (daily_cap_cents - (used_today_cents + amount_cents)) / 100, 2
            )

            conn.execute(
                """
                INSERT INTO emergency_vouchers (
                    voucher_id, redemption_code, household_reference, zip_code,
                    category, amount_cents, justification, redemption_locations_json,
                    human_confirmed, confirmation_threshold_applied, status,
                    issued_date_utc, issued_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    voucher_id,
                    redemption_code,
                    request.household_reference,
                    request.zip_code.value,
                    request.category.value,
                    amount_cents,
                    safe_justification,
                    json.dumps(redemption_locations),
                    int(human_confirmed),
                    int(request.requires_human_confirmation),
                    "issued",
                    day_str,
                    now_utc.isoformat(),
                    expires_utc.isoformat(),
                ),
            )

        return EmergencyVoucherOutput(
            voucher_id=voucher_id,
            redemption_code=redemption_code,
            household_reference=request.household_reference,
            zip_code=request.zip_code,
            category=request.category,
            amount_usd=request.amount_usd,
            remaining_household_daily_allowance_usd=remaining_after_usd,
            expires_at_utc=expires_utc,
            redemption_locations=redemption_locations,
            human_confirmed=human_confirmed,
            confirmation_threshold_applied=request.requires_human_confirmation,
            status="issued",
            issued_at_utc=now_utc,
        )

    # ------------------------------------------------------------------
    # Consolidated Memory & Intent/Outcome Audit Persistence
    # ------------------------------------------------------------------

    def save_consolidated_memory(self, memory: ConsolidatedMemoryRecord) -> None:
        """Persist a PII-redacted long-term memory snapshot into SQLite."""
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO consolidated_memories (
                    memory_id, session_id, household_reference, zip_code,
                    persistent_preferences_json, completed_actions_json,
                    open_needs_json, pii_redacted, consolidated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    zip_code = excluded.zip_code,
                    persistent_preferences_json = excluded.persistent_preferences_json,
                    completed_actions_json = excluded.completed_actions_json,
                    open_needs_json = excluded.open_needs_json,
                    consolidated_at_utc = excluded.consolidated_at_utc
                """,
                (
                    memory.memory_id,
                    memory.session_id,
                    memory.household_reference,
                    memory.zip_code.value if memory.zip_code else None,
                    json.dumps(memory.persistent_preferences),
                    json.dumps(memory.completed_actions),
                    json.dumps(memory.open_needs),
                    1,
                    memory.consolidated_at_utc.isoformat(),
                ),
            )

    def get_consolidated_memories(
        self, household_reference: str, *, limit: int = 5
    ) -> list[ConsolidatedMemoryRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM consolidated_memories
                WHERE household_reference = ?
                ORDER BY consolidated_at_utc DESC
                LIMIT ?
                """,
                (household_reference, limit),
            ).fetchall()
        return [
            ConsolidatedMemoryRecord(
                memory_id=r["memory_id"],
                session_id=r["session_id"],
                household_reference=r["household_reference"],
                zip_code=RiverbendZip(r["zip_code"]) if r["zip_code"] else None,
                persistent_preferences=json.loads(r["persistent_preferences_json"]),
                completed_actions=json.loads(r["completed_actions_json"]),
                open_needs=json.loads(r["open_needs_json"]),
                pii_redacted=True,
                consolidated_at_utc=datetime.fromisoformat(r["consolidated_at_utc"]),
            )
            for r in rows
        ]

    def append_intent_outcome_audit(self, record: IntentOutcomeAuditRecord) -> None:
        """Persist a PII-redacted Intent or Outcome audit entry to SQLite."""
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO audit_intent_outcome_log (
                    event_phase, trace_id, span_id, session_id, agent_name,
                    tool_name, intended_action, sanitized_args_json,
                    outcome_status, outcome_summary, duration_ms,
                    policy_flags_json, timestamp_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_phase,
                    record.trace_id,
                    record.span_id,
                    record.session_id,
                    record.agent_name,
                    record.tool_name,
                    redact_text(record.intended_action),
                    json.dumps(record.sanitized_args),
                    record.outcome_status.value if record.outcome_status else None,
                    redact_text(record.outcome_summary) if record.outcome_summary else None,
                    record.duration_ms,
                    json.dumps(record.policy_flags),
                    record.timestamp_utc.isoformat(),
                ),
            )

    def describe_optional_cloud_adapters(self) -> dict[str, Any]:
        """Return non-secret status of optional Firestore / Vertex AI Search adapters."""
        return {
            "primary_backend": "sqlite",
            "firestore_directory_enabled": self._enable_firestore,
            "firestore_collection_prefix": self._firestore_prefix,
            "vertex_ai_search_configured": bool(self._vertex_search_datastore),
        }


_DEFAULT_REPO: Optional[ReliefDatabaseRepository] = None


def get_repository() -> ReliefDatabaseRepository:
    """Return the process-wide ReliefDatabaseRepository instance."""
    global _DEFAULT_REPO
    if _DEFAULT_REPO is None:
        _DEFAULT_REPO = ReliefDatabaseRepository()
    return _DEFAULT_REPO


def set_repository_for_testing(repo: Optional[ReliefDatabaseRepository]) -> None:
    """Override the process-wide repository during automated tests."""
    global _DEFAULT_REPO
    _DEFAULT_REPO = repo
