"""Centralized Pydantic configuration and strategic model routing for AidBridge."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from aidbridge.security.secrets import SecretStore

REPO_ROOT = Path(__file__).resolve().parent.parent


class AidBridgeSettings(BaseSettings):
    """Typed runtime settings loaded from environment variables and Secret Manager."""

    model_config = SettingsConfigDict(
        env_prefix="AIDBRIDGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Deployment & environment metadata
    app_name: str = Field(
        default="aidbridge",
        description="Canonical ADK application name.",
    )
    environment: Literal["development", "staging", "production", "test"] = Field(
        default="development",
        description="Execution environment controlling fail-closed secret behavior.",
    )

    # Strategic model routing:
    # - Fast/Flash tier handles intake triage, parallel resource lookups,
    #   action execution, and sliding-window compaction.
    # - Frontier Pro/reasoning tier handles complex multi-constraint care-plan synthesis.
    fast_model: str = Field(
        default="gemini-3.5-flash-lite",
        description="Fast Flash-tier Gemini model for triage, parallel search, and tool calls.",
    )
    reasoning_model: str = Field(
        default="gemini-4-carbon",
        description="High-reasoning Gemini model for multi-constraint care-plan synthesis.",
    )

    # Persistence & session backends
    data_dir: Path = Field(
        default=REPO_ROOT / "data",
        description="Allowed directory boundary for local SQLite databases.",
    )
    db_path: Path = Field(
        default=REPO_ROOT / "data" / "aidbridge.db",
        description="Path to the seeded Riverbend County synthetic SQLite database.",
    )
    session_db_path: Path = Field(
        default=REPO_ROOT / "data" / "aidbridge_sessions.db",
        description="Path to the SQLite database backing ADK persistent sessions.",
    )
    session_backend: Literal["sqlite", "memory", "vertex_ai"] = Field(
        default="sqlite",
        description="ADK session persistence backend.",
    )

    # Optional cloud integrations (all disabled by default for zero-credential local runs)
    use_secret_manager: bool = Field(
        default=False,
        description="Enable GCP Secret Manager lookup prior to environment fallback.",
    )
    gcp_project_id: Optional[str] = Field(
        default=None,
        description="Optional synthetic/configured GCP project ID (never hardcoded).",
    )
    gcp_location: str = Field(
        default="us-central1",
        description="GCP region for Vertex AI / Cloud Run / DLP integrations.",
    )
    enable_cloud_dlp: bool = Field(
        default=False,
        description="Enable Google Cloud DLP (Sensitive Data Protection) in addition to regex redaction.",
    )
    dlp_inspect_template: Optional[str] = Field(
        default=None,
        description="Optional Cloud DLP inspect template resource path.",
    )
    enable_firestore_directory: bool = Field(
        default=False,
        description="Optional Firestore resource directory adapter toggle.",
    )
    firestore_collection_prefix: str = Field(
        default="aidbridge_riverbend",
        description="Optional Firestore collection prefix when Firestore backend is enabled.",
    )
    vertex_ai_search_datastore_id: Optional[str] = Field(
        default=None,
        description="Optional Vertex AI Search data store ID for unstructured county bulletins.",
    )

    # Context compaction & memory consolidation settings
    compaction_interval: int = Field(
        default=4,
        ge=1,
        le=50,
        description="Number of invocations triggering ADK EventsCompactionConfig summarization.",
    )
    compaction_overlap_size: int = Field(
        default=1,
        ge=0,
        le=10,
        description="Number of overlapping invocations preserved across compaction windows.",
    )
    enable_async_memory_consolidation: bool = Field(
        default=True,
        description="Run non-blocking background asyncio memory consolidation after runs.",
    )

    # Observability & tracing
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        description="Structured JSON log level.",
    )
    otel_exporter: Literal["none", "console", "otlp", "memory"] = Field(
        default="none",
        description="OpenTelemetry span exporter target.",
    )
    otel_otlp_endpoint: Optional[str] = Field(
        default=None,
        description="Optional OTLP/HTTP trace collector endpoint.",
    )

    @field_validator("fast_model", "reasoning_model")
    @classmethod
    def _reject_deprecated_models(cls, value: str) -> str:
        lowered = value.lower()
        for prefix in ("gemini-1.0", "gemini-1.5", "gemini-2.0", "gemini-2.5"):
            if lowered.startswith(prefix):
                raise ValueError(
                    f"Deprecated Gemini model '{value}' is not permitted; "
                    "use a current Gemini Flash/4-series model."
                )
        return value

    def resolve_gcp_project(self) -> Optional[str]:
        return self.gcp_project_id or os.getenv("GOOGLE_CLOUD_PROJECT")

    def build_secret_store(self) -> SecretStore:
        return SecretStore(
            gcp_project_id=self.resolve_gcp_project(),
            use_secret_manager=self.use_secret_manager,
            environment=self.environment,
        )

    def hydrate_api_credentials(self, secret_store: Optional[SecretStore] = None) -> bool:
        """Resolve `GOOGLE_API_KEY` via SecretStore into process env if available.

        Returns True when a Gemini API key or Vertex AI mode is configured.
        """
        if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in {"1", "true"}:
            return True
        store = secret_store or self.build_secret_store()
        api_key = store.get_secret(
            "GOOGLE_API_KEY",
            gcp_secret_id="aidbridge-gemini-api-key",
            required=self.environment == "production",
        )
        if api_key and not os.getenv("GOOGLE_API_KEY"):
            os.environ["GOOGLE_API_KEY"] = api_key
        return bool(api_key or os.getenv("GOOGLE_API_KEY"))


@lru_cache(maxsize=1)
def get_settings() -> AidBridgeSettings:
    """Return cached runtime settings instance."""
    return AidBridgeSettings()
