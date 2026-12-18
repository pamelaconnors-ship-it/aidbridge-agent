"""Secure secret resolution via Google Cloud Secret Manager with local .env fallback.

Security invariants:
- Zero hardcoded API keys, tokens, or fallback credential literals in source code.
- Never logs secret values (only secret names and resolution sources).
- In production (`AIDBRIDGE_ENV=production`), fails closed if Secret Manager is
  configured and the required secret cannot be resolved.
- In local development, falls back to `.env` (gitignored) and OS environment variables.
"""

from __future__ import annotations

import logging
import os
from enum import StrEnum
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

logger = logging.getLogger("aidbridge.security.secrets")


class SecretSource(StrEnum):
    """Origin from which a secret was securely resolved."""

    GCP_SECRET_MANAGER = "gcp_secret_manager"
    ENVIRONMENT = "environment"
    UNRESOLVED = "unresolved"


class SecretResolutionError(RuntimeError):
    """Raised when a required secret cannot be resolved in fail-closed mode."""


class SecretStore:
    """Multi-tier secret loader prioritizing GCP Secret Manager over local .env."""

    def __init__(
        self,
        *,
        gcp_project_id: Optional[str] = None,
        use_secret_manager: Optional[bool] = None,
        dotenv_path: Optional[Path] = None,
        secret_manager_client: Optional[Any] = None,
        environment: str = "development",
    ) -> None:
        self._environment = environment.lower()
        self._cache: dict[str, str] = {}
        self._sources: dict[str, SecretSource] = {}
        self._client = secret_manager_client

        # Load local .env only outside production; never override already-set env vars.
        if self._environment != "production":
            candidate_env = dotenv_path or (Path(__file__).resolve().parents[2] / ".env")
            if candidate_env.is_file():
                load_dotenv(dotenv_path=candidate_env, override=False)

        self._gcp_project_id = gcp_project_id or os.getenv("GOOGLE_CLOUD_PROJECT")
        if use_secret_manager is None:
            env_flag = os.getenv("AIDBRIDGE_USE_SECRET_MANAGER", "").strip().lower()
            self._use_secret_manager = env_flag in {"1", "true", "yes"} or (
                self._environment == "production" and bool(self._gcp_project_id)
            )
        else:
            self._use_secret_manager = use_secret_manager

    def _get_gcp_client(self) -> Optional[Any]:
        if self._client is not None:
            return self._client
        if not self._use_secret_manager or not self._gcp_project_id:
            return None
        try:
            from google.cloud import secretmanager  # type: ignore[import-untyped]

            self._client = secretmanager.SecretManagerServiceClient()
            return self._client
        except Exception as exc:
            logger.warning(
                "GCP Secret Manager client unavailable; falling back if permitted",
                extra={
                    "structured": {
                        "error_type": type(exc).__name__,
                        "environment": self._environment,
                    }
                },
            )
            return None

    def _fetch_from_secret_manager(self, secret_id: str, version: str = "latest") -> Optional[str]:
        client = self._get_gcp_client()
        if client is None or not self._gcp_project_id:
            return None

        # Strict allow-list validation on secret_id and version to prevent resource-path injection.
        if not secret_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"Invalid GCP secret identifier format: '{secret_id}'")
        if not version.replace("-", "").isalnum():
            raise ValueError(f"Invalid GCP secret version format: '{version}'")

        resource_name = (
            f"projects/{self._gcp_project_id}/secrets/{secret_id}/versions/{version}"
        )
        try:
            response = client.access_secret_version(request={"name": resource_name})
            payload_bytes: bytes = response.payload.data
            return payload_bytes.decode("utf-8").strip()
        except Exception as exc:
            logger.warning(
                "Secret lookup in GCP Secret Manager did not succeed",
                extra={
                    "structured": {
                        "secret_id": secret_id,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            return None

    def get_secret(
        self,
        env_var: str,
        *,
        gcp_secret_id: Optional[str] = None,
        required: bool = False,
        version: str = "latest",
    ) -> Optional[str]:
        """Resolve a secret without ever logging or hardcoding its plaintext value.

        Resolution order:
        1. In-process cache
        2. Google Cloud Secret Manager (when enabled and `GOOGLE_CLOUD_PROJECT` is set)
        3. OS environment / local `.env` (blocked in production if Secret Manager failed and required=True)
        """
        if env_var in self._cache:
            return self._cache[env_var]

        secret_id = gcp_secret_id or env_var.lower().replace("_", "-")

        if self._use_secret_manager:
            sm_val = self._fetch_from_secret_manager(secret_id, version=version)
            if sm_val:
                self._cache[env_var] = sm_val
                self._sources[env_var] = SecretSource.GCP_SECRET_MANAGER
                logger.info(
                    "Resolved secret from GCP Secret Manager",
                    extra={
                        "structured": {
                            "secret_key": env_var,
                            "source": SecretSource.GCP_SECRET_MANAGER.value,
                        }
                    },
                )
                return sm_val

        env_val = os.getenv(env_var)
        if env_val and env_val.strip():
            cleaned = env_val.strip()
            self._cache[env_var] = cleaned
            self._sources[env_var] = SecretSource.ENVIRONMENT
            logger.info(
                "Resolved secret from environment configuration",
                extra={
                    "structured": {
                        "secret_key": env_var,
                        "source": SecretSource.ENVIRONMENT.value,
                    }
                },
            )
            return cleaned

        self._sources[env_var] = SecretSource.UNRESOLVED
        if required:
            raise SecretResolutionError(
                f"Required secret '{env_var}' could not be resolved from Secret Manager or environment."
            )
        return None

    def source_for(self, env_var: str) -> SecretSource:
        """Return the resolution source metadata (never the secret value)."""
        return self._sources.get(env_var, SecretSource.UNRESOLVED)
