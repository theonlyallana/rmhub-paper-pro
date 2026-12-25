"""The fonts and colours every page shares."""

from __future__ import annotations

import os
from pathlib import Path

from reportlab.lib.colors import Color
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

GREY = Color(0.45, 0.45, 0.45)
RULE = Color(0.78, 0.78, 0.78)
LATER = Color(0.72, 0.72, 0.72)

# Chosen from photos of a real Paper Pro: colours come out dull there, a full green turns into plain grey, and orange
# into a pale yellow. So these differ in lightness as well as hue, the light ones get a black edge and black
# numbers, and a colour always comes with a number, so nothing hangs on colour.
PARTS = [Color(0.0, 0.42, 1.0), Color(0.95, 0.1, 0.1), Color(1.0, 0.82, 0.0),
         Color(0.35, 0.85, 1.0), Color(0.6, 0.15, 1.0), Color(0.6, 0.95, 0.15)]

_FONT_DIR = Path(__file__).parent / "fonts"  # bundled, so Greek and symbols print the same on every PC


def fonts() -> tuple[str, str]:
    """Register the body fonts once: RMHUB_FONT and RMHUB_FONT_BOLD if set, else the bundled DejaVu Sans."""
    if "Body" not in pdfmetrics.getRegisteredFontNames():
        custom = os.environ.get("RMHUB_FONT"), os.environ.get("RMHUB_FONT_BOLD")
        reg, bold = custom if all(custom) else (_FONT_DIR / "DejaVuSans.ttf", _FONT_DIR / "DejaVuSans-Bold.ttf")
        pdfmetrics.registerFont(TTFont("Body", str(reg)))
        pdfmetrics.registerFont(TTFont("Body-Bold", str(bold)))
        pdfmetrics.registerFont(TTFont("Mono", str(_FONT_DIR / "DejaVuSansMono.ttf")))
        pdfmetrics.registerFontFamily("Body", normal="Body", bold="Body-Bold", italic="Body", boldItalic="Body-Bold")
    return "Body", "Body-Bold"


def tint(c: Color, strength: float | None = None) -> Color:
    strength = strength or (0.6 if light(c) else 0.36)  # a faint tint of a light colour would look like paper
    return Color(*(1 - strength * (1 - v) for v in (c.red, c.green, c.blue)))


def light(c: Color) -> bool:
    """Too light to be seen on white without a black edge."""
    return 0.3 * c.red + 0.59 * c.green + 0.11 * c.blue > 0.5
