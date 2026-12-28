"""Thin Visualization Facade delegating AIBench-2026 Apex v10.0 rendering to engine.visualizer_v5."""

from __future__ import annotations

from engine.visualizer_v5 import (
    generate_html_dashboard,
    generate_multi_tier_charts,
    generate_png_chart,
    generate_svg_chart,
)

__all__ = [
    "generate_svg_chart",
    "generate_png_chart",
    "generate_html_dashboard",
    "generate_multi_tier_charts",
]
