"""Persistent session service factory (SQLite DatabaseSessionService + optional Vertex/Firestore).

Prefers ADK's SQLAlchemy-backed `DatabaseSessionService` (`sqlite+aiosqlite:///...`)
when `sqlalchemy` is installed, and falls back gracefully to ADK's native
`SqliteSessionService` (`aiosqlite`) so local persistence works out of the box.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from google.adk.sessions.base_session_service import BaseSessionService
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.sessions.sqlite_session_service import SqliteSessionService

from aidbridge.config import AidBridgeSettings, get_settings
from aidbridge.observability.logging import get_structured_logger
from aidbridge.tools.db import resolve_confined_db_path

logger = get_structured_logger("memory.session_factory")


def create_session_service(
    settings: Optional[AidBridgeSettings] = None,
    *,
    session_db_path: Optional[Path] = None,
    allowed_base: Optional[Path] = None,
) -> BaseSessionService:
    """Instantiate the configured ADK persistent session service.

    Resolution order for `session_backend='sqlite'`:
    1. `google.adk.sessions.DatabaseSessionService` (`sqlite+aiosqlite:///...`) if
       `sqlalchemy` (`google-adk[db]`) is installed.
    2. `google.adk.sessions.SqliteSessionService` (`aiosqlite`) fallback.
    """
    cfg = settings or get_settings()

    if cfg.session_backend == "memory":
        logger.info(
            "Using InMemorySessionService for session state",
            extra={"structured": {"backend": "memory"}},
        )
        return InMemorySessionService()

    if cfg.session_backend == "vertex_ai":
        project_id = cfg.resolve_gcp_project()
        if project_id:
            try:
                from google.adk.sessions.vertex_ai_session_service import (
                    VertexAiSessionService,
                )

                logger.info(
                    "Using VertexAiSessionService for managed cloud sessions",
                    extra={
                        "structured": {
                            "backend": "vertex_ai",
                            "location": cfg.gcp_location,
                        }
                    },
                )
                return VertexAiSessionService(
                    project=project_id,
                    location=cfg.gcp_location,
                )
            except Exception as exc:
                logger.warning(
                    "VertexAiSessionService unavailable; falling back to local SQLite session service",
                    extra={"structured": {"error_type": type(exc).__name__}},
                )

    base = allowed_base or cfg.data_dir
    target = session_db_path or cfg.session_db_path
    safe_path = resolve_confined_db_path(target, base)
    safe_path.parent.mkdir(parents=True, exist_ok=True)

    # Prefer SQLAlchemy DatabaseSessionService when `google-adk[db]` is installed.
    try:
        from google.adk.sessions.database_session_service import (
            DatabaseSessionService,
        )

        db_url = f"sqlite+aiosqlite:///{safe_path}"
        logger.info(
            "Initialized persistent SQLite DatabaseSessionService",
            extra={
                "structured": {
                    "backend": "database_session_service_sqlite",
                    "session_db_path": str(safe_path),
                }
            },
        )
        return DatabaseSessionService(db_url=db_url)
    except ImportError:
        logger.info(
            "Initialized native persistent SqliteSessionService (aiosqlite)",
            extra={
                "structured": {
                    "backend": "sqlite_session_service",
                    "session_db_path": str(safe_path),
                }
            },
        )
        return SqliteSessionService(db_path=str(safe_path))
