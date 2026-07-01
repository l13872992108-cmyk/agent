#!/usr/bin/env python3
"""Generate a local SVG coverage badge from coverage.py Cobertura XML."""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path
import xml.etree.ElementTree as ET


def _badge_color(percent: float) -> str:
    if percent >= 90:
        return "#4c1"
    if percent >= 80:
        return "#97ca00"
    if percent >= 70:
        return "#a4a61d"
    if percent >= 60:
        return "#dfb317"
    return "#e05d44"


def _text_width(text: str, *, minimum: int) -> int:
    return max(minimum, len(text) * 7 + 10)


def _render_svg(percent: float) -> str:
    label = "coverage"
    value = f"{percent:.2f}%"
    label_width = _text_width(label, minimum=68)
    value_width = _text_width(value, minimum=50)
    total_width = label_width + value_width
    value_x = label_width + value_width / 2
    color = _badge_color(percent)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total_width}" height="20" role="img" aria-label="{escape(label)}: {escape(value)}">
  <title>{escape(label)}: {escape(value)}</title>
  <linearGradient id="s" x2="0" y2="100%">
    <stop offset="0" stop-color="#bbb" stop-opacity=".1"/>
    <stop offset="1" stop-opacity=".1"/>
  </linearGradient>
  <clipPath id="r">
    <rect width="{total_width}" height="20" rx="3" fill="#fff"/>
  </clipPath>
  <g clip-path="url(#r)">
    <rect width="{label_width}" height="20" fill="#555"/>
    <rect x="{label_width}" width="{value_width}" height="20" fill="{color}"/>
    <rect width="{total_width}" height="20" fill="url(#s)"/>
  </g>
  <g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" text-rendering="geometricPrecision" font-size="11">
    <text x="{label_width / 2}" y="15" fill="#010101" fill-opacity=".3">{escape(label)}</text>
    <text x="{label_width / 2}" y="14">{escape(label)}</text>
    <text x="{value_x}" y="15" fill="#010101" fill-opacity=".3">{escape(value)}</text>
    <text x="{value_x}" y="14">{escape(value)}</text>
  </g>
</svg>
"""


def coverage_percent(xml_path: Path) -> float:
    root = ET.parse(xml_path).getroot()
    try:
        line_rate = float(root.attrib["line-rate"])
    except (KeyError, ValueError) as exc:
        raise SystemExit(f"{xml_path} does not look like coverage.py XML") from exc
    return line_rate * 100


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="coverage.xml", type=Path)
    parser.add_argument("--output", default="badges/coverage.svg", type=Path)
    args = parser.parse_args()

    percent = coverage_percent(args.input)
    svg = _render_svg(percent)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists() and args.output.read_text(encoding="utf-8") == svg:
        return
    args.output.write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    main()
