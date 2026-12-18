"""Structured JSON logging wired through active PII redaction and OTel trace correlation.

Zero bare stdout print calls are used anywhere in AidBridge; every log line
is emitted as a single JSON object containing trace/span correlation IDs and
PII-redacted fields.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Optional

from aidbridge.observability.pii_redaction import PiiRedactor, get_default_redactor
from aidbridge.observability.tracing import get_current_span_ids


class RedactingJsonFormatter(logging.Formatter):
    """Formats Python log records as single-line PII-redacted JSON objects."""

    def __init__(self, redactor: Optional[PiiRedactor] = None) -> None:
        super().__init__()
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        redactor = self._redactor or get_default_redactor()
        trace_id, span_id = get_current_span_ids()

        payload: dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": redactor.redact_text(record.getMessage()),
            "trace_id": trace_id,
            "span_id": span_id,
        }

        structured = getattr(record, "structured", None)
        if isinstance(structured, dict):
            payload["data"] = redactor.redact_value(structured)

        if record.exc_info:
            raw_exc = self.formatException(record.exc_info)
            payload["exception"] = redactor.redact_text(raw_exc)

        return json.dumps(payload, sort_keys=True, default=str)


def configure_json_logging(
    *,
    level: str = "INFO",
    redactor: Optional[PiiRedactor] = None,
    stream: Optional[Any] = None,
) -> logging.Logger:
    """Configure the root `aidbridge` logger for structured PII-redacted JSON output."""
    root_logger = logging.getLogger("aidbridge")
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    root_logger.handlers.clear()

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(RedactingJsonFormatter(redactor=redactor))
    root_logger.addHandler(handler)
    root_logger.propagate = False
    return root_logger


def get_structured_logger(name: str) -> logging.Logger:
    """Return a child logger under the configured `aidbridge` JSON logging hierarchy."""
    if not name.startswith("aidbridge"):
        name = f"aidbridge.{name}"
    root = logging.getLogger("aidbridge")
    if not root.handlers:
        configure_json_logging()
    return logging.getLogger(name)
