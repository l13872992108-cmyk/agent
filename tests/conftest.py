"""Top-level test configuration.

Skips ``integration``-marked tests by default — they hit external services
and may be slow/flaky. Run them explicitly with::

    pytest -m integration

or by setting ``RUN_INTEGRATION=1`` in the environment.
"""

from __future__ import annotations

import os

import pytest


def _integration_explicitly_requested(config: pytest.Config) -> bool:
    if os.environ.get("RUN_INTEGRATION", "").strip().lower() in ("1", "true", "yes"):
        return True
    marker_expr = config.getoption("-m") or ""
    return "integration" in marker_expr


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _integration_explicitly_requested(config):
        return
    skip = pytest.mark.skip(
        reason="integration test — run with `pytest -m integration` or RUN_INTEGRATION=1",
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)
