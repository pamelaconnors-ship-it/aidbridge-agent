"""Unit tests for `scripts/seed_synthetic_data.py`."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from aidbridge.schemas import (
    SYNTHETIC_EMAIL_PATTERN,
    SYNTHETIC_PHONE_PATTERN,
    VALID_RIVERBEND_ZIPS,
)
from scripts.seed_synthetic_data import resolve_safe_db_path, seed_database

_PHONE_RE = re.compile(SYNTHETIC_PHONE_PATTERN)
_EMAIL_RE = re.compile(SYNTHETIC_EMAIL_PATTERN)


class TestSeedSyntheticData(unittest.TestCase):
    def test_seed_idempotency_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            db_path = base / "test_aidbridge.db"

            first_counts = seed_database(db_path, allowed_base=base)
            second_counts = seed_database(db_path, allowed_base=base)
            self.assertEqual(first_counts, second_counts)

            self.assertEqual(first_counts["shelters"], 8)
            self.assertEqual(first_counts["food_pantries"], 7)
            self.assertEqual(first_counts["community_clinics"], 7)
            self.assertGreaterEqual(first_counts["pantry_inventory"], 24)
            self.assertEqual(first_counts["shelter_reservations"], 1)
            self.assertEqual(first_counts["emergency_vouchers"], 3)
            self.assertEqual(first_counts["consolidated_memories"], 1)

            # Verify --verify-only mode passes cleanly
            verified_counts = seed_database(db_path, verify_only=True, allowed_base=base)
            self.assertEqual(verified_counts, first_counts)

            # Verify --reset cleanly recreates baseline
            reset_counts = seed_database(db_path, reset=True, allowed_base=base)
            self.assertEqual(reset_counts, first_counts)

    def test_strictly_synthetic_invariants_across_all_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            db_path = base / "synthetic_check.db"
            seed_database(db_path, allowed_base=base)

            with sqlite3.connect(db_path) as conn:
                for table in ("shelters", "food_pantries", "community_clinics"):
                    rows = conn.execute(
                        f"SELECT zip_code, phone, email FROM {table}"
                    ).fetchall()
                    zips_found = set()
                    for zip_code, phone, email in rows:
                        self.assertIn(zip_code, VALID_RIVERBEND_ZIPS)
                        self.assertRegex(phone, _PHONE_RE)
                        self.assertRegex(email, _EMAIL_RE)
                        zips_found.add(zip_code)
                    # All 5 Riverbend County ZIPs covered across directory tables
                    self.assertEqual(zips_found, VALID_RIVERBEND_ZIPS)

                # Confirm edge-case fixtures exist for guided recovery & multi-constraint tests
                full_shelter = conn.execute(
                    "SELECT status, available_beds FROM shelters WHERE shelter_id = ?",
                    ("SHL-002",),
                ).fetchone()
                self.assertEqual(full_shelter, ("full", 0))

                out_of_stock_formula = conn.execute(
                    "SELECT quantity_available, stock_status FROM pantry_inventory "
                    "WHERE pantry_id = ? AND item_sku = ?",
                    ("FPT-003", "FP-ITEM-011"),
                ).fetchone()
                self.assertEqual(out_of_stock_formula, (0, "out_of_stock"))

                cap_total_cents = conn.execute(
                    "SELECT SUM(amount_cents) FROM emergency_vouchers WHERE household_reference = ?",
                    ("HH-CAP-TEST",),
                ).fetchone()[0]
                self.assertEqual(cap_total_cents, 21000)

                meta = dict(conn.execute("SELECT key, value FROM seed_metadata").fetchall())
                self.assertEqual(meta["county_name"], "Riverbend County")
                self.assertEqual(meta["synthetic_data_only"], "true")

                # Validate JSON columns parse cleanly
                features_json = conn.execute(
                    "SELECT accessibility_features_json FROM shelters WHERE shelter_id = ?",
                    ("SHL-001",),
                ).fetchone()[0]
                self.assertIn("wheelchair_accessible", json.loads(features_json))

    def test_path_traversal_and_boundary_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir) / "data"
            sibling = Path(tmpdir) / "data-evil"
            base.mkdir()
            sibling.mkdir()

            with self.assertRaises(ValueError):
                resolve_safe_db_path(base / ".." / "escape.db", allowed_base=base)

            with self.assertRaises(ValueError):
                resolve_safe_db_path(sibling / "evil.db", allowed_base=base)

            with self.assertRaises(ValueError):
                resolve_safe_db_path(base / "not_a_db.txt", allowed_base=base)


if __name__ == "__main__":
    unittest.main()
