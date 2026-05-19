"""Audit logging — non-blocking observation hooks.

Audit logger has ``propagate=False`` (so security events don't bleed into
application logs). pytest's ``caplog`` listens via the root by default, so we
attach its handler directly to the audit logger to observe records.
"""

import logging

import pytest

from security import audit


@pytest.fixture
def audit_caplog(caplog):
    """``caplog``-equivalent for the isolated audit logger."""
    audit_logger = logging.getLogger("audit")
    audit_logger.addHandler(caplog.handler)
    audit_logger.setLevel(logging.DEBUG)
    yield caplog
    audit_logger.removeHandler(caplog.handler)


@pytest.mark.asyncio
async def test_pre_tool_hook_logs_async_marker(audit_caplog):
    result = await audit.hook_audit_pre_tool(
        {"tool_name": "Read", "tool_input": {"file_path": "/tmp/x.md"}},
        "id-1",
        None,
    )
    assert result == {"async_": True}
    assert any("PRE  tool=Read" in record.message for record in audit_caplog.records)


@pytest.mark.asyncio
async def test_pre_tool_hook_sanitizes_bash_command(audit_caplog):
    """Bash commands flow through the model's prose; argv can contain
    secrets the model echoed from env / context. Audit must scrub them
    before writing — otherwise the audit log itself becomes the leak channel."""
    bash_cmd = (
        "curl -H 'Authorization: Bearer abc.def.ghi' "
        "http://10.0.0.5/api?token=secret-xyz-123"
    )
    await audit.hook_audit_pre_tool(
        {"tool_name": "Bash", "tool_input": {"command": bash_cmd}},
        "id-bash",
        None,
    )
    pre_lines = [r.message for r in audit_caplog.records if "PRE  tool=Bash" in r.message]
    assert pre_lines, "expected at least one PRE Bash audit line"
    full = "\n".join(pre_lines)
    assert "10.0.0.5" not in full
    assert "secret-xyz-123" not in full
    assert "abc.def.ghi" not in full


@pytest.mark.asyncio
async def test_post_tool_hook_logs_completion(audit_caplog):
    result = await audit.hook_audit_post_tool(
        {"tool_name": "Read"},
        "id-42",
        None,
    )
    assert result == {"async_": True}
    assert any(
        "POST tool=Read id=id-42" in record.message for record in audit_caplog.records
    )


@pytest.mark.asyncio
async def test_log_failure_records_error(audit_caplog):
    await audit.hook_log_tool_failure(
        {"tool_name": "WebFetch", "error": "timeout"},
        "id-7",
        None,
    )
    assert any("FAIL tool=WebFetch" in record.message for record in audit_caplog.records)


@pytest.mark.asyncio
async def test_session_stop_records_reason(audit_caplog):
    await audit.hook_session_stop({"stop_reason": "user_initiated"}, None, None)
    assert any(
        "STOP reason=user_initiated" in record.message for record in audit_caplog.records
    )


def test_init_audit_logging_is_idempotent():
    audit.init_audit_logging()
    handlers_before = list(audit.get_audit_logger().handlers)
    audit.init_audit_logging()
    handlers_after = list(audit.get_audit_logger().handlers)
    assert handlers_before == handlers_after


def test_audit_logger_does_not_propagate():
    """Audit events must NOT bleed into application logs."""
    audit.init_audit_logging()
    assert audit.get_audit_logger().propagate is False
