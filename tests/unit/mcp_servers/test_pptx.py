"""Unit tests for the deck-validation MCP server (``mcp_servers/pptx.py``).

Fixture decks are built by hand (zipfile + minimal OOXML). The validator only
reads ``ppt/presentation.xml`` (slide size) and ``ppt/slides/slideN.xml`` (shape
geometry), so a minimal zip with just those entries is enough — no python-pptx
dependency, fully hermetic.
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path

import mcp_servers.pptx as pptxmod

EMU = 914400
# Standard 16:9 canvas (10" x 5.625").
SW, SH = 9144000, 5143500


def _sp(x_in, y_in, w_in, h_in, text="", font_pt=None, name="Text 1"):
    """One <p:sp> with an explicit transform; optional text run + font size."""
    off = f'<a:off x="{int(x_in * EMU)}" y="{int(y_in * EMU)}"/>'
    ext = f'<a:ext cx="{int(w_in * EMU)}" cy="{int(h_in * EMU)}"/>'
    body = ""
    if text:
        sz = f' sz="{int(font_pt * 100)}"' if font_pt else ""
        body = (
            "<p:txBody><a:bodyPr/>"
            f"<a:p><a:r><a:rPr{sz}/><a:t>{text}</a:t></a:r></a:p>"
            "</p:txBody>"
        )
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="1" name="{name}"/></p:nvSpPr>'
        f"<p:spPr><a:xfrm>{off}{ext}</a:xfrm></p:spPr>{body}</p:sp>"
    )


def _slide(shapes_xml: str) -> str:
    return (
        '<?xml version="1.0"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<p:cSld><p:spTree>{shapes_xml}</p:spTree></p:cSld></p:sld>"
    )


def _deck(tmp: Path, slides: list[str], sw: int = SW, sh: int = SH) -> Path:
    pres = (
        '<?xml version="1.0"?>'
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        f'<p:sldSz cx="{sw}" cy="{sh}"/></p:presentation>'
    )
    path = tmp / "deck.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml", pres)
        for i, body in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", _slide(body))
    return path


def _validate(tmp: Path, slides: list[str], **kw):
    return pptxmod.validate_deck_file(_deck(tmp, slides, **kw))


# ── happy path ───────────────────────────────────────────────────────────


def test_clean_deck_passes(tmp_path):
    # A title comfortably inside the canvas, no overlaps.
    res = _validate(tmp_path, [_sp(0.5, 2.0, 9.0, 1.0, "标题", font_pt=44)])
    assert res["ok"] is True
    assert res["slides"] == 1
    assert res["failures"] == []


# ── failures (block) ─────────────────────────────────────────────────────


def test_off_slide_bottom_is_failure(tmp_path):
    # Box entirely below the 5.625in bottom edge → 100% off-canvas.
    res = _validate(tmp_path, [_sp(0.5, 6.0, 2.0, 0.3, "掉出底边")])
    assert res["ok"] is False
    assert any(f["kind"] == "off_slide" for f in res["failures"])


def test_mostly_off_right_is_failure(tmp_path):
    # 4in wide starting at x=8 → only 2in of 4in visible → 50% off-canvas.
    res = _validate(tmp_path, [_sp(8.0, 1.0, 4.0, 1.0, "超出右边")])
    assert any(f["kind"] == "off_slide" for f in res["failures"])


def test_mostly_off_top_is_failure(tmp_path):
    # h=2 starting at y=-1.5 → only 0.5in of 2in visible → 75% off-canvas.
    res = _validate(tmp_path, [_sp(1.0, -1.5, 2.0, 2.0, "顶部外")])
    assert any(f["kind"] == "off_slide" for f in res["failures"])


def test_decorative_bleed_is_not_flagged(tmp_path):
    # Full-bleed background overhanging every edge by a hair — the convergence
    # guard: a small overhang is intentional design, not a fault. Must NOT flag,
    # or the must-fix loop would fight legitimate bleed and never settle.
    res = _validate(tmp_path, [_sp(-0.05, -0.05, 10.1, 5.725, name="BG")])
    assert res["ok"] is True
    assert not any(f["kind"] == "off_slide" for f in res["failures"])


def test_text_on_text_overlap_is_failure(tmp_path):
    # Two text boxes at the same spot → fully stacked.
    shapes = _sp(1, 1, 3, 1, "甲", name="A") + _sp(1, 1, 3, 1, "乙", name="B")
    res = _validate(tmp_path, [shapes])
    assert res["ok"] is False
    assert any(f["kind"] == "overlap_text" for f in res["failures"])


def test_placeholder_text_is_failure(tmp_path):
    res = _validate(tmp_path, [_sp(1, 1, 4, 1, "TODO: 补充结论")])
    assert any(f["kind"] == "placeholder" for f in res["failures"])


# ── warnings (advisory, must NOT block) ──────────────────────────────────


def test_multiline_overflow_is_warning_not_failure(tmp_path):
    # Long text in a short, narrow box → wraps to many lines, exceeds height.
    long = "这是一段很长很长的中文文字会换很多行从而撑爆这个又矮又窄的文本框" * 2
    res = _validate(tmp_path, [_sp(1, 1, 2.0, 0.3, long, font_pt=18)])
    assert res["ok"] is True  # overflow never blocks
    assert any(w["kind"] == "overflow" for w in res["warnings"])


def test_single_line_does_not_overflow(tmp_path):
    # Regression guard: single-line label in a tight box is the #1 false
    # positive we tuned out — PowerPoint does not clip, so it must not warn.
    res = _validate(tmp_path, [_sp(1, 1, 1.5, 0.2, "执行摘要", font_pt=14)])
    assert res["ok"] is True
    assert not any(w["kind"] == "overflow" for w in res["warnings"])


def test_text_on_decorative_shape_is_not_flagged(tmp_path):
    # Text over a (text-less) background card is the dominant legitimate PPT
    # pattern — must be neither a failure nor a warning (we don't check it).
    shapes = _sp(1, 1, 4, 2, "", name="Card") + _sp(
        1.2, 1.2, 3, 1, "卡片标题", name="Title"
    )
    res = _validate(tmp_path, [shapes])
    assert res["ok"] is True
    assert res["warnings"] == []


# ── malformed input ──────────────────────────────────────────────────────


def test_failure_lists_are_capped(tmp_path):
    # A broken table can emit dozens of one fault; the reported list is capped
    # but the count and a truncation note reflect the true total.
    # Spread horizontally (no mutual overlap) but all below the bottom edge.
    shapes = "".join(
        _sp(0.1 + 0.15 * i, 6.0, 0.1, 0.2, "x", name=f"T{i}") for i in range(60)
    )
    res = _validate(tmp_path, [shapes])
    assert res["ok"] is False
    assert res["failure_count"] == 60
    assert len(res["failures"]) == pptxmod._MAX_REPORTED
    assert "note" in res


def test_not_a_zip_returns_error(tmp_path):
    bad = tmp_path / "bad.pptx"
    bad.write_text("not a zip")
    res = pptxmod.validate_deck_file(bad)
    assert res["ok"] is False
    assert "error" in res


def test_missing_slide_size_returns_error(tmp_path):
    path = tmp_path / "nosize.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/'
            'presentationml/2006/main"/>',
        )
    res = pptxmod.validate_deck_file(path)
    assert res["ok"] is False and "error" in res


# ── MCP wrapper: path confinement ────────────────────────────────────────


def test_wrapper_validates_default_path(tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    deck = _deck(tmp_path, [_sp(0.5, 2.0, 9.0, 1.0, "标题", font_pt=44)])
    deck.rename(out / "presentation.pptx")
    res = asyncio.run(pptxmod.run_validate_deck(tmp_path, {}))
    assert "is_error" not in res
    assert json.loads(res["content"][0]["text"])["ok"] is True


def test_wrapper_rejects_path_outside_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    res = asyncio.run(pptxmod.run_validate_deck(ws, {"path": "../escape.pptx"}))
    assert res.get("is_error") is True
    assert "outside" in res["content"][0]["text"]


def test_wrapper_missing_deck_is_error(tmp_path):
    res = asyncio.run(pptxmod.run_validate_deck(tmp_path, {}))
    assert res.get("is_error") is True
    assert "not found" in res["content"][0]["text"]


def test_build_server_returns_server(tmp_path):
    assert pptxmod.build_pptx_server(tmp_path) is not None
