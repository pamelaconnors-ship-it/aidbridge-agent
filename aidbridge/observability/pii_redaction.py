"""Active PII redaction middleware (deterministic regex + optional Google Cloud DLP).

Scrubs resident emails, phone numbers, SSNs, street addresses, dates of birth,
payment/card identifiers, and sensitive clinical/case notes BEFORE writing to
structured JSON logs, OpenTelemetry span attributes, compacted histories, or
long-term consolidated memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

# Ordered from most specific to broadest so structured identifiers redact cleanly.
_REGEX_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "SSN",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
    (
        "CREDIT_CARD",
        re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "PHONE_NUMBER",
        re.compile(
            r"(?<!\w)(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)?\d{3}[\s.-]\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
    (
        "STREET_ADDRESS",
        re.compile(
            r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?[A-Za-z0-9]+(?:\s+[A-Za-z0-9]+){0,3}\s+"
            r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|"
            r"Way|Parkway|Pkwy|Terrace|Ter|Plaza|Pl|Circle|Cir|Trail|Trl)\b\.?"
            r"(?:\s+(?:Apt|Unit|Suite|Ste|#)\s*[A-Za-z0-9-]+)?",
            re.IGNORECASE,
        ),
        "[REDACTED_ADDRESS]",
    ),
    (
        "DATE_OF_BIRTH",
        re.compile(
            r"\b(?:DOB|date of birth|born on)\s*[:=-]?\s*"
            r"(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b",
            re.IGNORECASE,
        ),
        "[REDACTED_DOB]",
    ),
    (
        "SENSITIVE_NOTE",
        re.compile(
            r"\b(?:diagnosis|medical record|mrn|passport|driver'?s?\s+license|"
            r"immigration status|bank account|routing number)\s*[:=-]\s*[^.;\n]+",
            re.IGNORECASE,
        ),
        "[REDACTED_SENSITIVE_NOTE]",
    ),
)

# Keys whose raw values must ALWAYS be masked in structured dicts/logs.
_SENSITIVE_FIELD_KEYS: frozenset[str] = frozenset(
    {
        "api_key",
        "authorization",
        "password",
        "secret",
        "token",
        "ssn",
        "dob",
        "date_of_birth",
        "email",
        "resident_email",
        "phone",
        "resident_phone",
        "home_address",
        "resident_address",
        "medical_notes",
        "private_notes",
    }
)


@dataclass
class PiiRedactionResult:
    """Output of a PII redaction pass including finding counts for auditability."""

    redacted_text: str
    findings_by_type: dict[str, int] = field(default_factory=dict)
    dlp_applied: bool = False

    @property
    def had_pii(self) -> bool:
        return sum(self.findings_by_type.values()) > 0


class PiiRedactor:
    """Active PII scrubber combining deterministic regex with optional Google Cloud DLP."""

    def __init__(
        self,
        *,
        enable_cloud_dlp: bool = False,
        gcp_project_id: Optional[str] = None,
        dlp_inspect_template: Optional[str] = None,
        dlp_client: Optional[Any] = None,
    ) -> None:
        self._enable_cloud_dlp = enable_cloud_dlp
        self._gcp_project_id = gcp_project_id
        self._dlp_inspect_template = dlp_inspect_template
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> Optional[Any]:
        if self._dlp_client is not None:
            return self._dlp_client
        if not self._enable_cloud_dlp or not self._gcp_project_id:
            return None
        try:
            from google.cloud import dlp_v2  # type: ignore[import-untyped]

            self._dlp_client = dlp_v2.DlpServiceClient()
            return self._dlp_client
        except Exception:
            # Fail safe: deterministic regex redaction still executes even if Cloud DLP SDK is absent.
            return None

    def _apply_cloud_dlp(self, text: str) -> tuple[str, bool]:
        """Run Google Cloud DLP deidentify_content when enabled and configured."""
        client = self._get_dlp_client()
        if client is None or not self._gcp_project_id or not text:
            return text, False

        parent = f"projects/{self._gcp_project_id}/locations/global"
        inspect_config: dict[str, Any] = {
            "info_types": [
                {"name": "EMAIL_ADDRESS"},
                {"name": "PHONE_NUMBER"},
                {"name": "STREET_ADDRESS"},
                {"name": "US_SOCIAL_SECURITY_NUMBER"},
                {"name": "PERSON_NAME"},
                {"name": "DATE_OF_BIRTH"},
                {"name": "MEDICAL_RECORD_NUMBER"},
            ]
        }
        deidentify_config: dict[str, Any] = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        request: dict[str, Any] = {
            "parent": parent,
            "deidentify_config": deidentify_config,
            "item": {"value": text},
        }
        if self._dlp_inspect_template:
            request["inspect_template_name"] = self._dlp_inspect_template
        else:
            request["inspect_config"] = inspect_config

        try:
            response = client.deidentify_content(request=request)
            return str(response.item.value), True
        except Exception:
            # Preserve regex redaction guarantees if Cloud DLP call encounters a transient error.
            return text, False

    def redact_text_with_report(self, text: str) -> PiiRedactionResult:
        """Scrub PII from a string and report redacted entity categories."""
        if not text:
            return PiiRedactionResult(redacted_text=text)

        cleaned = text
        findings: dict[str, int] = {}

        # Optional Cloud DLP pass runs first for NLP-based entities (e.g., PERSON_NAME).
        dlp_applied = False
        if self._enable_cloud_dlp:
            dlp_text, dlp_applied = self._apply_cloud_dlp(cleaned)
            if dlp_applied and dlp_text != cleaned:
                findings["CLOUD_DLP"] = findings.get("CLOUD_DLP", 0) + 1
                cleaned = dlp_text

        # Deterministic regex pass ALWAYS runs as a defense-in-depth guarantee.
        for label, pattern, replacement in _REGEX_RULES:
            cleaned, count = pattern.subn(replacement, cleaned)
            if count > 0:
                findings[label] = findings.get(label, 0) + count

        return PiiRedactionResult(
            redacted_text=cleaned,
            findings_by_type=findings,
            dlp_applied=dlp_applied,
        )

    def redact_text(self, text: str) -> str:
        """Scrub PII from a string and return the sanitized text."""
        return self.redact_text_with_report(text).redacted_text

    def redact_value(self, value: Any, *, key_name: Optional[str] = None) -> Any:
        """Recursively scrub PII from strings, mappings, lists, and tuples."""
        if key_name and key_name.lower() in _SENSITIVE_FIELD_KEYS:
            return "[REDACTED_FIELD]"

        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {
                str(k): self.redact_value(v, key_name=str(k))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact_value(item) for item in value]
        return value


_DEFAULT_REDACTOR: Optional[PiiRedactor] = None


def get_default_redactor() -> PiiRedactor:
    """Return the process-wide default PiiRedactor configured from settings."""
    global _DEFAULT_REDACTOR
    if _DEFAULT_REDACTOR is None:
        from aidbridge.config import get_settings

        settings = get_settings()
        _DEFAULT_REDACTOR = PiiRedactor(
            enable_cloud_dlp=settings.enable_cloud_dlp,
            gcp_project_id=settings.resolve_gcp_project(),
            dlp_inspect_template=settings.dlp_inspect_template,
        )
    return _DEFAULT_REDACTOR


def redact_text(text: str) -> str:
    """Convenience helper applying the default active PII redactor to text."""
    return get_default_redactor().redact_text(text)


def redact_object(value: Any) -> Any:
    """Convenience helper applying the default active PII redactor to nested data."""
    return get_default_redactor().redact_value(value)
