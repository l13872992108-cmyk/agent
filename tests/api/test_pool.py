"""Unit tests for the Claude SDK client pool module."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from api.pool import (
    _pool,
    _pool_metadata,
    POOL_TTL_SECONDS,
    _get_pooled_client,
    _release_pooled_client,
    _close_pool,
)


def _make_mock_client():
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    return client


def _run(coro):
    """Run a coroutine in a fresh event loop, no plugin needed."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# _get_pooled_client — new client creation
# ---------------------------------------------------------------------------


def test_get_pooled_client_first_call_creates_client():
    """First call for a key creates and connects a new client."""
    _pool.clear()
    _pool_metadata.clear()

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model="claude-3-5-sonnet-4-20250514")

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        client, capture, resolved_model = _run(_get_pooled_client("radar", None))

        MockSDK.assert_called_once()
        mock_client.connect.assert_called_once()
        assert client is mock_client
        assert resolved_model == "claude-3-5-sonnet-4-20250514"


def test_get_pooled_client_returns_fresh_capture_per_call():
    """Each call gets its own _CsipCapture, even when reusing the pooled client."""
    _pool.clear()
    _pool_metadata.clear()

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_captures = [MagicMock(), MagicMock()]
        mock_csip._CsipCapture.side_effect = mock_captures
        mock_csip._build_options.return_value = MagicMock(model="claude-3-5-sonnet-4-20250514")

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        _, cap1, _ = _run(_get_pooled_client("radar", None))
        _, cap2, _ = _run(_get_pooled_client("radar", None))

        assert cap1 is not cap2
        assert mock_csip._CsipCapture.call_count == 2


def test_get_pooled_client_model_none_key():
    """model=None is a valid pool key; same project returns same client."""
    _pool.clear()
    _pool_metadata.clear()

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model=None)

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        _run(_get_pooled_client("radar", None))
        _run(_get_pooled_client("radar", None))

        assert MockSDK.call_count == 1


def test_get_pooled_client_different_project_different_client():
    """Different project_name uses different pool slot."""
    _pool.clear()
    _pool_metadata.clear()

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model=None)

        client1 = _make_mock_client()
        client2 = _make_mock_client()
        MockSDK.side_effect = [client1, client2]

        c1, _, _ = _run(_get_pooled_client("radar", None))
        c2, _, _ = _run(_get_pooled_client("spyglass", None))

        assert c1 is client1
        assert c2 is client2
        assert MockSDK.call_count == 2


# ---------------------------------------------------------------------------
# _get_pooled_client — TTL behaviour
# ---------------------------------------------------------------------------


def test_get_pooled_client_reuses_within_ttl():
    """Within POOL_TTL_SECONDS, same key returns existing client (no new connect)."""
    _pool.clear()
    _pool_metadata.clear()

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model=None)

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        c1, _, _ = _run(_get_pooled_client("radar", None))
        c2, _, _ = _run(_get_pooled_client("radar", None))

        assert c1 is c2
        assert MockSDK.call_count == 1
        mock_client.connect.assert_called_once()


def test_get_pooled_client_evicts_on_ttl_expiry():
    """Client older than POOL_TTL_SECONDS is disconnected and replaced."""
    _pool.clear()
    _pool_metadata.clear()

    key = ("radar", None)
    old_client = _make_mock_client()

    # Set client to 1 second past TTL
    past = datetime.now(timezone.utc) - timedelta(seconds=POOL_TTL_SECONDS + 1)
    _pool[key] = (old_client, past)
    _pool_metadata[key] = "claude-3-5"

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model="claude-3-5-sonnet-4-20250514")

        new_client = _make_mock_client()
        MockSDK.return_value = new_client

        client, _, _ = _run(_get_pooled_client("radar", None))

        assert client is new_client
        old_client.disconnect.assert_called_once()


def test_get_pooled_client_within_ttl_not_evicted():
    """Client just under TTL boundary is NOT evicted."""
    _pool.clear()
    _pool_metadata.clear()

    key = ("radar", None)
    old_client = _make_mock_client()

    # Set client to TTL - 1 second old → still within TTL
    past = datetime.now(timezone.utc) - timedelta(seconds=POOL_TTL_SECONDS - 1)
    _pool[key] = (old_client, past)
    _pool_metadata[key] = "claude-3-5"

    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model=None)

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        client, _, _ = _run(_get_pooled_client("radar", None))

        # Should reuse the old client
        assert client is old_client
        MockSDK.assert_not_called()


# ---------------------------------------------------------------------------
# _release_pooled_client
# ---------------------------------------------------------------------------


def test_release_pooled_client_refreshes_ttl():
    """_release_pooled_client updates last_accessed so next call reuses client."""
    _pool.clear()
    _pool_metadata.clear()

    key = ("radar", None)
    old_client = _make_mock_client()

    # Set client just under TTL boundary
    past = datetime.now(timezone.utc) - timedelta(seconds=POOL_TTL_SECONDS - 1)
    _pool[key] = (old_client, past)
    _pool_metadata[key] = "claude-3-5"

    # Release refreshes TTL
    _release_pooled_client(key)

    # Now it should be fresh enough to reuse without creating new client
    with patch("api.pool.csip") as mock_csip, \
         patch("api.pool.ClaudeSDKClient") as MockSDK:
        mock_csip._CsipCapture.return_value = MagicMock()
        mock_csip._build_options.return_value = MagicMock(model=None)

        mock_client = _make_mock_client()
        MockSDK.return_value = mock_client

        client, _, _ = _run(_get_pooled_client("radar", None))

        # Should reuse the OLD client (still in _pool after release)
        assert client is old_client
        MockSDK.assert_not_called()


def test_release_pooled_client_unknown_key_is_noop():
    """Unknown key does not raise."""
    _pool.clear()
    _pool_metadata.clear()
    # Should not raise
    _release_pooled_client(("ghost", None))


# ---------------------------------------------------------------------------
# _close_pool
# ---------------------------------------------------------------------------


def test_close_pool_disconnects_all():
    """_close_pool disconnects every pooled client and clears the pool."""
    _pool.clear()
    _pool_metadata.clear()

    client1 = _make_mock_client()
    client2 = _make_mock_client()
    _pool[("p1", None)] = (client1, datetime.now(timezone.utc))
    _pool[("p2", None)] = (client2, datetime.now(timezone.utc))

    _run(_close_pool())

    client1.disconnect.assert_called_once()
    client2.disconnect.assert_called_once()
    assert _pool == {}


def test_close_pool_empty_pool_is_noop():
    """Calling _close_pool on empty pool does not raise."""
    _pool.clear()
    _pool_metadata.clear()
    _run(_close_pool())  # must not raise