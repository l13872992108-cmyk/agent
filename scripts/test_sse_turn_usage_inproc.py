#!/usr/bin/env python3
"""In-process test: SSE-path [turn-usage] log emission.

Drives ``stream_events.stream_turn`` directly against a fresh
``ClaudeSDKClient`` — bypasses the FastAPI route layer entirely, so no
``STREAM_ENDPOINT_ENABLED`` flag or uvicorn restart is required.

Runs against the same credentials as the live server (loads ``.env``),
then verifies that the SSE code path emitted ``[turn-usage]`` from
``src.api.chat.stream_events`` and reports the captured line.

Usage:
    .venv/bin/python scripts/test_sse_turn_usage_inproc.py
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))


def _load_env(path: Path) -> None:
    """Populate ``os.environ`` from ``.env`` so SDK credentials resolve."""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(
            key.strip(), value.strip().strip('"').strip("'")
        )


class _RecordCapture(logging.Handler):
    """Capture every emitted LogRecord in-memory for post-run inspection."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def _run() -> int:
    _load_env(REPO / ".env")

    from _logging import configure_logging
    configure_logging(level="INFO", log_dir=REPO / "logs")

    capture = _RecordCapture()
    logging.getLogger().addHandler(capture)

    from claude_agent_sdk import ClaudeSDKClient
    from config import build_agent_options
    from api import csip
    from api.chat import stream_events

    with tempfile.TemporaryDirectory(prefix="sse-test-") as workspace:
        options = build_agent_options(
            project_name="agent-skill-demo",
            cwd_override=workspace,
        )
        catalog = csip._empty_catalog()

        event_counts: dict[str, int] = {}
        client = ClaudeSDKClient(options=options)
        async with client:
            await client.query("用一句话告诉我现在心情")

            async for _ch, evt in stream_events.stream_turn(
                client, catalog, timeout=60,
            ):
                event_counts[evt["event"]] = event_counts.get(evt["event"], 0) + 1

    print(">>> SSE events observed:")
    for name, count in sorted(event_counts.items(), key=lambda kv: -kv[1]):
        print(f"  {count:3d} {name}")

    # Filter for [turn-usage] entries from our SSE path. Logger name may be
    # "src.api.chat.stream_events" (when imported via the uvicorn runtime
    # path) or "api.chat.stream_events" (this script's sys.path layout) —
    # accept either; both prove the SSE codepath ran.
    sse_paths = {"api.chat.stream_events", "src.api.chat.stream_events"}
    sse_records = [
        rec for rec in capture.records
        if "[turn-usage]" in rec.getMessage() and rec.name in sse_paths
    ]
    batch_records = [
        rec for rec in capture.records
        if "[turn-usage]" in rec.getMessage()
        and rec.name in {"api.chat.turn", "src.api.chat.turn"}
    ]

    print()
    if not sse_records and not batch_records:
        print("FAIL: no [turn-usage] log records captured", file=sys.stderr)
        return 4

    for rec in sse_records + batch_records:
        print(f"[{rec.name}] {rec.getMessage()}")

    print()
    if sse_records:
        print(f"PASS: [turn-usage] emitted from {sse_records[0].name} (SSE path)")
        return 0
    print(
        f"FAIL: [turn-usage] came from batch path {batch_records[0].name} "
        "instead of stream_events — test driver hit the wrong code",
        file=sys.stderr,
    )
    return 5


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
