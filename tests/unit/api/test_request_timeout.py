"""``get_request_timeout`` membership test.

Pin both ``datavibe`` and ``datavibe_v2`` to the long timeout. The
literal ``== "datavibe"`` check that preceded the explicit set
collapsed ``datavibe_v2`` to the 300s default and surfaced as
``stream_failed`` after KB queries of ~5 min — see config.py.
"""

from __future__ import annotations

import pytest

from config import (
    _DATAVIBE_REQUEST_TIMEOUT_SECONDS,
    _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    get_request_timeout,
)


@pytest.mark.parametrize("project", ["datavibe", "datavibe_v2"])
def test_long_timeout_projects_get_extended_timeout(project):
    assert get_request_timeout(project) == _DATAVIBE_REQUEST_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "project",
    [
        None,
        "",
        "agent-skill-demo",
        # Naming-convention false positives must NOT inherit the long
        # timeout — membership is an explicit set, not a prefix match.
        "datavibe-research-experimental",
        "datavibe_v3_experimental",
    ],
)
def test_other_projects_get_default_timeout(project):
    assert get_request_timeout(project) == _DEFAULT_REQUEST_TIMEOUT_SECONDS