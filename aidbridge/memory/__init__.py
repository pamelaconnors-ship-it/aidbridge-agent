"""Context & memory subsystem: persistent sessions, compaction, and async consolidation."""

from aidbridge.memory.compaction import (
    PiiSafeEventSummarizer,
    build_compaction_config,
)
from aidbridge.memory.consolidation import AsyncMemoryConsolidator
from aidbridge.memory.session_factory import create_session_service

__all__ = [
    "AsyncMemoryConsolidator",
    "PiiSafeEventSummarizer",
    "build_compaction_config",
    "create_session_service",
]
