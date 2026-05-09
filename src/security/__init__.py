"""Defensive primitives: hooks, audit, sanitise, prompt guard.

The package is the public boundary; submodules can be imported directly when
test code wants to monkey-patch internals.
"""

from .audit import (
    get_audit_logger,
    hook_audit_post_tool,
    hook_audit_pre_tool,
    hook_log_tool_failure,
    hook_session_stop,
    init_audit_logging,
)
from .guard import (
    PromptInjectionError,
    check_prompt_injection,
    hook_block_ssrf,
    hook_detect_injection,
    hook_protect_sensitive_files,
    hook_scan_tool_response,
    make_hook_bash_policy,
    make_hook_protect_sensitive_files,
    make_hook_protect_writes,
)
from .sanitize import sanitize_text, scan_output_patterns
from .streaming_sanitizer import StreamingSanitizer

__all__ = [
    "PromptInjectionError",
    "check_prompt_injection",
    "get_audit_logger",
    "hook_audit_post_tool",
    "hook_audit_pre_tool",
    "hook_block_ssrf",
    "hook_detect_injection",
    "hook_log_tool_failure",
    "hook_protect_sensitive_files",
    "hook_scan_tool_response",
    "hook_session_stop",
    "init_audit_logging",
    "make_hook_bash_policy",
    "make_hook_protect_sensitive_files",
    "make_hook_protect_writes",
    "sanitize_text",
    "scan_output_patterns",
    "StreamingSanitizer",
]
