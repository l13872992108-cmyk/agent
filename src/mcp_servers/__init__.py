"""In-process MCP servers mounted by the platform runtime.

``ALL_MCP_TOOL_NAMES`` is the **single source of truth** for every
``mcp__<server>__<tool>`` name the model can see. Each server module owns its
own ``TOOL_NAMES`` (derived from its server / tool constants); this aggregates
them. Two consumers read it so a new tool is covered by both from one edit:

- ``config._build_options`` — what goes into ``allowed_tools``.
- ``security.register_mcp_tool_names`` (called at app startup) — the global
  output-redaction denylist, so an internal tool name never reaches the user
  regardless of which session emits it. This is the structural fix for the
  "discover a leak, patch the regex" loop: a new MCP tool joins the denylist
  automatically instead of waiting for a regex edge case to be found in prod.
"""

from .amap import TOOL_NAMES as _AMAP_TOOL_NAMES
from .csip_state import TOOL_NAMES as _PLATFORM_TOOL_NAMES
from .figures import TOOL_NAMES as _FIGURES_TOOL_NAMES
from .html_check import TOOL_NAMES as _HTML_TOOL_NAMES
from .knowledge_qa import TOOL_NAMES as _KB_TOOL_NAMES
from .online_search import TOOL_NAMES as _ONLINE_TOOL_NAMES
from .pptx import TOOL_NAMES as _PPTX_TOOL_NAMES

ALL_MCP_TOOL_NAMES: tuple[str, ...] = (
    *_PLATFORM_TOOL_NAMES,
    *_ONLINE_TOOL_NAMES,
    *_KB_TOOL_NAMES,
    *_AMAP_TOOL_NAMES,
    *_FIGURES_TOOL_NAMES,
    *_PPTX_TOOL_NAMES,
    *_HTML_TOOL_NAMES,
)

__all__ = ["ALL_MCP_TOOL_NAMES"]
