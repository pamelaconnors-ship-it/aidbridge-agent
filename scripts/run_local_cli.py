#!/usr/bin/env python3
"""Local interactive CLI runner for AidBridge demonstrating sessions, HITL, and async memory.

Uses structured JSON logging for telemetry and `sys.stdout.write` for interactive
user prompts (zero bare stdout print calls).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional

from google.genai import types

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aidbridge.agent import build_app, build_runner  # noqa: E402
from aidbridge.config import AidBridgeSettings  # noqa: E402
from aidbridge.observability import get_structured_logger  # noqa: E402
from aidbridge.plugins import IntentOutcomeObservabilityPlugin  # noqa: E402

logger = get_structured_logger("cli")


async def run_interactive(
    *,
    user_id: str,
    session_id: str,
    single_prompt: Optional[str] = None,
) -> int:
    settings = AidBridgeSettings()
    if not settings.db_path.is_file():
        sys.stderr.write(
            "Seeded Riverbend County database not found. Run: python3 scripts/seed_synthetic_data.py\n"
        )
        return 1

    has_creds = settings.hydrate_api_credentials()
    if not has_creds:
        logger.warning(
            "No GOOGLE_API_KEY or Vertex AI config detected; only deterministic 911 guardrails will run without LLM credentials."
        )

    app_instance = build_app(settings)
    runner = build_runner(settings, app_instance=app_instance)

    prompts = [single_prompt] if single_prompt else None
    sys.stdout.write(
        "AidBridge — Riverbend County Community Relief Navigator (Synthetic Demo)\n"
        "Type 'exit' to quit.\n\n"
    )
    sys.stdout.flush()

    while True:
        if prompts is not None:
            if not prompts:
                break
            user_text = prompts.pop(0)
        else:
            try:
                sys.stdout.write("Resident> ")
                sys.stdout.flush()
                line = sys.stdin.readline()
                if not line:
                    break
                user_text = line.strip()
            except KeyboardInterrupt:
                break

        if not user_text or user_text.lower() in {"exit", "quit"}:
            break

        message = types.Content(role="user", parts=[types.Part(text=user_text)])
        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=message,
        ):
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if part.text:
                        sys.stdout.write(f"\nAidBridge ({event.author})>\n{part.text}\n")
                        sys.stdout.flush()

    # Drain any non-blocking background memory consolidation tasks cleanly before exit.
    for plugin in app_instance.plugins:
        if isinstance(plugin, IntentOutcomeObservabilityPlugin):
            await plugin.consolidator.flush(timeout_seconds=5.0)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run AidBridge interactively in the terminal.")
    parser.add_argument("--user-id", default="synthetic-resident-01")
    parser.add_argument("--session-id", default="riverbend-local-session-01")
    parser.add_argument("--prompt", default=None, help="Optional single prompt to execute and exit.")
    args = parser.parse_args(argv)
    return asyncio.run(
        run_interactive(
            user_id=args.user_id,
            session_id=args.session_id,
            single_prompt=args.prompt,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
