"""Claude SDK client pool with sliding TTL window."""

import asyncio
from datetime import datetime, timezone
from typing import Optional

from claude_agent_sdk import ClaudeSDKClient

from . import csip

logger = __import__("logging").getLogger(__name__)

# Key = (project_name, model) for new sessions; Value = (client, last_accessed_at)
_pool: dict[tuple[str, Optional[str]], tuple[ClaudeSDKClient, datetime]] = {}
_pool_metadata: dict[tuple[str, Optional[str]], Optional[str]] = {}
_pool_lock = asyncio.Lock()
POOL_TTL_SECONDS = 180


async def _get_pooled_client(
    project_name: str, model: Optional[str]
) -> tuple[ClaudeSDKClient, csip._CsipCapture, Optional[str]]:
    """Return a cached (client, capture) for new sessions, creating if needed or TTL expired.

    Each call gets its own _CsipCapture bound to a per-request MCP server —
    the client subprocess is shared across sessions; per-request state is isolated
    through the capture. TTL is refreshed on each access (sliding window).
    """
    key = (project_name, model)
    now = datetime.now(timezone.utc)

    async with _pool_lock:
        if key in _pool:
            client, last_accessed = _pool[key]
            age = (now - last_accessed).total_seconds()
            if age < POOL_TTL_SECONDS:
                logger.info("[POOL hit] key=%s age=%.0fs", key, age)
                capture = csip._CsipCapture()
                return client, capture, _pool_metadata.get(key)
            logger.info("[POOL evict] key=%s age=%.0fs (TTL exceeded)", key, age)
            asyncio.create_task(client.disconnect())
            del _pool[key]
            _pool_metadata.pop(key, None)

    capture = csip._CsipCapture()
    options = csip._build_options(project_name, capture)
    client = ClaudeSDKClient(options=options)
    await client.connect()
    resolved_model = options.model
    logger.info("[POOL created] key=%s model=%s", key, resolved_model)
    async with _pool_lock:
        _pool[key] = (client, datetime.now(timezone.utc))
        _pool_metadata[key] = resolved_model
    return client, capture, resolved_model


async def _close_pool() -> None:
    """Disconnect and clear all pooled clients. Call on shutdown."""
    async with _pool_lock:
        for key, (client, _) in list(_pool.items()):
            asyncio.create_task(client.disconnect())
        _pool.clear()


def _release_pooled_client(key: tuple[str, Optional[str]]) -> None:
    """Refresh the TTL of a pooled client after request completion.

    Called from run_skill() once the skill execution turn is done —
    so the TTL window reflects idle time, not busy time.
    """
    if key in _pool:
        _pool[key] = (_pool[key][0], datetime.now(timezone.utc))