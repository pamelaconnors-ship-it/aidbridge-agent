"""Observability primitives: PII redaction, structured JSON logging, and OTel tracing."""

from aidbridge.observability.logging import configure_json_logging, get_structured_logger
from aidbridge.observability.pii_redaction import (
    PiiRedactionResult,
    PiiRedactor,
    get_default_redactor,
    redact_object,
    redact_text,
)
from aidbridge.observability.tracing import (
    configure_tracing,
    get_current_span_ids,
    get_tracer,
    traced_span,
)

__all__ = [
    "PiiRedactionResult",
    "PiiRedactor",
    "configure_json_logging",
    "configure_tracing",
    "get_current_span_ids",
    "get_default_redactor",
    "get_structured_logger",
    "get_tracer",
    "redact_object",
    "redact_text",
    "traced_span",
]
