"""SDK ``ClaudeAgentOptions`` factory.

Thin wrapper around ``config.build_agent_options`` exposed for callers
that don't need to think about MCP injection or per-project security
policy. Lived in ``api.csip`` historically; pulled out so the protocol
module is left with grammar / schema / prompt construction only — no
SDK transport coupling.

Re-exported from ``api.csip`` for back-compat (``csip.build_options``
still works), but new code should import from here directly.
"""

from __future__ import annotations

from typing import Optional

from claude_agent_sdk import ClaudeAgentOptions

from config import build_agent_options


def build_options(
    project_name: Optional[str],
    *,
    model: Optional[str] = None,
    resume: Optional[str] = None,
    cwd_override: Optional[str] = None,
) -> ClaudeAgentOptions:
    """Wrap ``config.build_agent_options`` for the runner."""
    return build_agent_options(
        project_name=project_name,
        model=model,
        resume=resume,
        cwd_override=cwd_override,
    )
