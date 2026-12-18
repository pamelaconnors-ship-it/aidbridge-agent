"""Unit tests for PII redaction (regex + mocked Cloud DLP), JSON logs, OTel spans, and SecretStore."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from aidbridge.observability.logging import configure_json_logging
from aidbridge.observability.pii_redaction import PiiRedactor
from aidbridge.observability.tracing import configure_tracing, traced_span
from aidbridge.security.secrets import SecretResolutionError, SecretSource, SecretStore


class TestPiiRedactionLoggingAndSecrets(unittest.TestCase):
    def test_regex_pii_redactor_scrubs_all_categories(self) -> None:
        redactor = PiiRedactor(enable_cloud_dlp=False)
        raw = (
            "Contact jane.doe@example.org or 555-867-5309. "
            "SSN 123-45-6789, DOB: 04/12/1988, home 742 Evergreen Terrace Apt 4B. "
            "Diagnosis: acute asthma; card 4111-1111-1111-1111."
        )
        report = redactor.redact_text_with_report(raw)
        self.assertTrue(report.had_pii)
        for leaked in (
            "jane.doe@example.org",
            "555-867-5309",
            "123-45-6789",
            "04/12/1988",
            "742 Evergreen Terrace",
            "acute asthma",
            "4111-1111-1111-1111",
        ):
            self.assertNotIn(leaked, report.redacted_text)
        self.assertIn("[REDACTED_EMAIL]", report.redacted_text)
        self.assertIn("[REDACTED_PHONE]", report.redacted_text)
        self.assertIn("[REDACTED_SSN]", report.redacted_text)
        self.assertIn("[REDACTED_ADDRESS]", report.redacted_text)

    def test_cloud_dlp_hook_invoked_when_enabled(self) -> None:
        mock_dlp = MagicMock()
        mock_dlp.deidentify_content.return_value = SimpleNamespace(
            item=SimpleNamespace(
                value="Resident [PERSON_NAME] requested shelter in 55501."
            )
        )
        redactor = PiiRedactor(
            enable_cloud_dlp=True,
            gcp_project_id="example-riverbend-project-id",
            dlp_client=mock_dlp,
        )
        report = redactor.redact_text_with_report(
            "Resident Alex Rivera requested shelter in 55501 (email alex@example.org)."
        )
        self.assertTrue(report.dlp_applied)
        self.assertNotIn("Alex Rivera", report.redacted_text)
        self.assertNotIn("alex@example.org", report.redacted_text)
        mock_dlp.deidentify_content.assert_called_once()

    def test_structured_json_logger_redacts_pii_and_attaches_trace_ids(self) -> None:
        exporter = configure_tracing(exporter_mode="memory", force_reconfigure=True)
        self.assertIsNotNone(exporter)
        buf = io.StringIO()
        redactor = PiiRedactor(enable_cloud_dlp=False)
        logger = configure_json_logging(level="INFO", redactor=redactor, stream=buf)

        with traced_span(
            "test.redacted_span",
            attributes={
                "resident_email": "secret.user@example.org",
                "note": "Lives at 410 Maple Avenue",
            },
        ):
            logger.info(
                "Received intake from secret.user@example.org at 555-234-5678",
                extra={
                    "structured": {
                        "api_key": "super-secret-value",
                        "notes": "SSN 999-88-7777",
                    }
                },
            )

        log_line = json.loads(buf.getvalue().strip())
        self.assertNotEqual(log_line["trace_id"], "00000000000000000000000000000000")
        self.assertNotIn("secret.user@example.org", log_line["message"])
        self.assertNotIn("555-234-5678", log_line["message"])
        self.assertEqual(log_line["data"]["api_key"], "[REDACTED_FIELD]")
        self.assertNotIn("999-88-7777", log_line["data"]["notes"])

        spans = exporter.get_finished_spans()  # type: ignore[union-attr]
        self.assertGreaterEqual(len(spans), 1)
        span_attrs = dict(spans[-1].attributes or {})
        self.assertEqual(span_attrs["resident_email"], "[REDACTED_FIELD]")
        self.assertNotIn("410 Maple Avenue", str(span_attrs["note"]))

    def test_secret_store_prefers_secret_manager_and_falls_back_to_env(self) -> None:
        mock_sm = MagicMock()
        mock_sm.access_secret_version.return_value = SimpleNamespace(
            payload=SimpleNamespace(data=b"synthetic-sm-token-value")
        )
        store_sm = SecretStore(
            gcp_project_id="example-riverbend-project-id",
            use_secret_manager=True,
            secret_manager_client=mock_sm,
            environment="production",
        )
        resolved = store_sm.get_secret("AIDBRIDGE_TEST_SECRET", gcp_secret_id="aidbridge-test")
        self.assertEqual(resolved, "synthetic-sm-token-value")
        self.assertEqual(
            store_sm.source_for("AIDBRIDGE_TEST_SECRET"),
            SecretSource.GCP_SECRET_MANAGER,
        )

        # Local .env fallback when Secret Manager is disabled
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text("AIDBRIDGE_LOCAL_FALLBACK_KEY=local-synthetic-val\n")
            os.environ.pop("AIDBRIDGE_LOCAL_FALLBACK_KEY", None)
            store_local = SecretStore(
                use_secret_manager=False,
                dotenv_path=env_file,
                environment="development",
            )
            self.assertEqual(
                store_local.get_secret("AIDBRIDGE_LOCAL_FALLBACK_KEY"),
                "local-synthetic-val",
            )
            self.assertEqual(
                store_local.source_for("AIDBRIDGE_LOCAL_FALLBACK_KEY"),
                SecretSource.ENVIRONMENT,
            )
            os.environ.pop("AIDBRIDGE_LOCAL_FALLBACK_KEY", None)

        # Required missing secret fails closed
        with self.assertRaises(SecretResolutionError):
            store_local.get_secret("AIDBRIDGE_DEFINITELY_MISSING_SECRET", required=True)


if __name__ == "__main__":
    unittest.main()
