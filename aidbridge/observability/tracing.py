"""OpenTelemetry distributed tracing setup for AidBridge end-to-end spans."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Optional

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from aidbridge.observability.pii_redaction import get_default_redactor

_TRACING_CONFIGURED = False
_MEMORY_EXPORTER: Optional[InMemorySpanExporter] = None


def configure_tracing(
    *,
    service_name: str = "aidbridge-agent",
    exporter_mode: str = "none",
    otlp_endpoint: Optional[str] = None,
    custom_exporter: Optional[SpanExporter] = None,
    force_reconfigure: bool = False,
) -> Optional[InMemorySpanExporter]:
    """Initialize the OpenTelemetry TracerProvider for distributed tracing.

    Supports:
    - `"none"`: Lightweight SDK TracerProvider (still generates real trace/span IDs)
    - `"console"`: Exports spans to stdout for local trace inspection
    - `"memory"`: Uses `InMemorySpanExporter` for automated unit/eval span assertions
    - `"otlp"`: Uses OTLP HTTP exporter when `opentelemetry-exporter-otlp` is installed
    """
    global _TRACING_CONFIGURED, _MEMORY_EXPORTER
    if _TRACING_CONFIGURED and not force_reconfigure:
        return _MEMORY_EXPORTER

    existing_provider = trace.get_tracer_provider()
    if isinstance(existing_provider, TracerProvider):
        provider = existing_provider
    else:
        resource = Resource.create(
            {
                "service.name": service_name,
                "service.namespace": "riverbend-community-relief",
                "deployment.synthetic_data": "true",
            }
        )
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)

    _MEMORY_EXPORTER = None

    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))
    elif exporter_mode == "memory":
        _MEMORY_EXPORTER = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(_MEMORY_EXPORTER))
    elif exporter_mode == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif exporter_mode == "otlp" and otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-untyped]
                OTLPSpanExporter,
            )

            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint))
            )
        except ImportError:
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    _TRACING_CONFIGURED = True
    return _MEMORY_EXPORTER


def get_tracer(name: str = "aidbridge") -> Tracer:
    """Return an OpenTelemetry tracer, ensuring an SDK provider is initialized."""
    if not _TRACING_CONFIGURED:
        configure_tracing(exporter_mode="none")
    return trace.get_tracer(name)


def get_current_span_ids() -> tuple[str, str]:
    """Return hex `(trace_id, span_id)` for the active span, or zero-padded sentinels."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    return "00000000000000000000000000000000", "0000000000000000"


@contextmanager
def traced_span(
    span_name: str,
    *,
    attributes: Optional[dict[str, Any]] = None,
    tracer_name: str = "aidbridge",
) -> Iterator[Span]:
    """Start an OTel span with automatically PII-redacted primitive attributes."""
    tracer = get_tracer(tracer_name)
    redactor = get_default_redactor()
    with tracer.start_as_current_span(span_name) as span:
        if attributes:
            for key, raw_value in attributes.items():
                sanitized = redactor.redact_value(raw_value, key_name=key)
                if isinstance(sanitized, (str, bool, int, float)):
                    span.set_attribute(key, sanitized)
                elif sanitized is not None:
                    span.set_attribute(key, str(sanitized))
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
