"""Figure validation MCP server — ``mcp__figures__validate_figures``.

Renders every figure-spec in a session's ``figures.json`` through ECharts
**SSR (Node, headless, no browser)** using the *same* canonical renderer the
report HTML embeds (``references/figure-render.js``). A figure that would throw
in the browser — the classic being a radar with its ``indicator`` misplaced, or
a heatmap with out-of-range data — throws here too, so the model can fix it
*before* delivering a report that blanks on load.

Why SSR and not a browser: ECharts ships a Node SSR path
(``echarts.init(null, null, {ssr:true, renderer:'svg'})``); validating the
option SHAPE is exactly what catches this bug class, and it needs no 300 MB
Chromium in the image — just the ``echarts`` node module (added alongside the
existing pptxgenjs node toolchain).

Self-disables (``build_figures_server`` → ``None``) when ``node`` isn't on PATH,
mirroring how ``amap`` disables without its key.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import get_logger
from paths import REPO_ROOT

logger = get_logger(__name__)

_SERVER_NAME = "figures"
_TOOL_NAME = "validate_figures"

TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)

# Platform figure-spec convention: skills write their figure-spec array to this
# basename under ``output/``. Single source of truth for the per-gate content
# gate (``api.storage.scanner``) so it triggers on the same file the model is
# told to write and ``validate_figures`` checks — no skill-specific patching.
FIGURES_JSON_BASENAME = "figures.json"

# The Node SSR harness (ships next to this module) and the canonical renderer
# it loads (the single source of truth the report HTML also embeds — keeping
# both consumers on one file means a passing validation matches what renders).
_HARNESS = Path(__file__).with_name("figure_validate.js")
_RENDERER = (
    REPO_ROOT
    / "project_sources"
    / "skills"
    / "workflow"
    / "single-site-positioning-workflow"
    / "references"
    / "figure-render.js"
)

# A single report has tens of figures; SSR for all of them is sub-second, but
# cap so a pathological input can't hang the runtime.
_VALIDATE_TIMEOUT_S = 30.0

_TOOL_DESCRIPTION = (
    "Validate a report's figures.json by SSR-rendering every figure through the "
    "canonical ECharts renderer (headless, no browser). Call this AFTER writing "
    "figures.json and BEFORE writing the report HTML; fix every reported figure "
    "until ok=true. Catches the figure-spec mistakes that otherwise ship a report "
    "that throws on load and blanks its charts (e.g. radar indicators misplaced, "
    "heatmap data indices out of range, missing required fields).\n"
    "\n"
    "Pass `figures`: the FULL array you wrote to figures.json. Returns "
    "{ok, total, checked, failures:[{id, type, stage, error}]}. The report HTML "
    "MUST embed references/figure-render.js verbatim and call renderAllFigures() "
    "— do not hand-write ECharts option code; that is the exact thing this guards."
)


def build_figures_server() -> Any:
    """Create the SDK MCP server (``figures``). ``None`` when Node is absent."""
    if shutil.which("node") is None:
        logger.info("[figures] node not on PATH — validate_figures disabled")
        return None
    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[validate_figures])


def validate_figures_file(path: Path) -> bool | None:
    """SSR-validate a ``figures.json`` FILE synchronously, for the per-gate hard gate.

    The MCP ``validate_figures`` tool is model-invoked and async; this is its
    sync sibling the platform calls itself during the per-gate output scan, so a
    malformed figures.json is caught even when the model skips the tool or ships
    despite failures. Returns a verdict rather than MCP content:

    - ``True``  — every figure renders (harness ``ok``).
    - ``False`` — a definite defect to BLOCK on: non-JSON / non-array content, or
      a figure that fails SSR (the string-node sankey / out-of-range heatmap
      class the browser would blank on).
    - ``None``  — could not validate; **FAIL OPEN** (never block delivery on
      infrastructure): node/renderer absent, echarts missing (``harness_error``),
      spawn/timeout failure, or unparseable harness output.

    Fail-open is deliberate: blocking a valid report because echarts isn't in
    some runtime would be worse than letting a rare bad figure through; the
    block path fires only on an unambiguous figure-spec defect.
    """
    node = shutil.which("node")
    if node is None or not _RENDERER.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None  # unreadable → fail open (cheap exists/empty checks own this)
    try:
        figures = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False  # a figures.json that isn't valid JSON is a definite defect
    if not isinstance(figures, list):
        return False  # must be the figure-spec array

    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed explicitly below
        "w", suffix=".json", encoding="utf-8", delete=False
    )
    try:
        json.dump(figures, tmp, ensure_ascii=False)
        tmp.close()
        proc = subprocess.run(  # noqa: S603 — argv are platform constants (_HARNESS/_RENDERER) + our own tempfile; no untrusted input
            [node, str(_HARNESS), str(_RENDERER), tmp.name],
            capture_output=True,
            timeout=_VALIDATE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("[figures] sync validate spawn failed: %s", exc)
        return None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)

    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning("[figures] sync validate: unparseable harness output")
        return None
    if result.get("harness_error"):
        return None  # echarts missing / renderer load failure → fail open
    ok = bool(result.get("ok"))
    if not ok:
        logger.info(
            "[figures] gate validate failures=%d", len(result.get("failures") or [])
        )
    return ok


@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "figures": {
                "type": "array",
                "items": {"type": "object"},
                "description": "The full figures.json array (every figure-spec). lng,lat not relevant here — these are the declarative figure-specs.",
            },
        },
        "required": ["figures"],
    },
)
async def validate_figures(args: dict[str, Any]) -> dict[str, Any]:
    """SSR-validate the passed figure-specs; return per-figure failures."""
    figures = args.get("figures")
    if not isinstance(figures, list):
        return {
            "content": [
                {
                    "type": "text",
                    "text": "Error: `figures` must be the figures.json array.",
                }
            ],
            "is_error": True,
        }
    if not _RENDERER.is_file():
        return {
            "content": [
                {"type": "text", "text": f"Error: renderer not found at {_RENDERER}."}
            ],
            "is_error": True,
        }

    # The harness reads the figures from a temp file (avoids argv length limits
    # for a report with many figures) and prints a single JSON object.
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed explicitly below
        "w", suffix=".json", encoding="utf-8", delete=False
    )
    try:
        json.dump(figures, tmp, ensure_ascii=False)
        tmp.close()
        # Inherit NODE_PATH so ``require('echarts')`` resolves from the image's
        # global node_modules (same place pptxgenjs lives); harness fail-softs
        # with harness_error if echarts is missing.
        env = dict(os.environ)
        proc = await asyncio.create_subprocess_exec(
            "node",
            str(_HARNESS),
            str(_RENDERER),
            tmp.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), _VALIDATE_TIMEOUT_S
            )
        except TimeoutError:
            proc.kill()
            return {
                "content": [
                    {"type": "text", "text": "Error: figure validation timed out."}
                ],
                "is_error": True,
            }
    except OSError as exc:
        logger.warning("[figures] node spawn failed: %s", exc)
        return {
            "content": [
                {"type": "text", "text": f"Error: could not run validator: {exc}"}
            ],
            "is_error": True,
        }
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)

    try:
        result = json.loads(stdout.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        tail = (stderr.decode("utf-8", "replace") or stdout.decode("utf-8", "replace"))[
            -500:
        ]
        logger.warning("[figures] unparseable harness output: %s", tail)
        return {
            "content": [
                {"type": "text", "text": f"Error: validator produced no JSON. {tail}"}
            ],
            "is_error": True,
        }

    logger.info(
        "[figures] validate ok=%s total=%s failures=%d",
        result.get("ok"),
        result.get("total"),
        len(result.get("failures") or []),
    )
    return {
        "content": [
            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
        ]
    }
