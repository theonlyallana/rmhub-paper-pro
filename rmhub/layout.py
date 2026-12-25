"""Page geometry shared by the PDF renderer and the mark reader.

The Paper Pro display is 2160 x 1620 px at 229 ppi, i.e. 7.07 x 9.43 in in
portrait, so pages are 509 x 679 pt and show 1:1 with no letterboxing.

All grade-box positions are stored as fractions of the page so the reader
still finds them if the tablet's export rescales the page.
"""

from __future__ import annotations

PAGE_W = 509.0
PAGE_H = 679.0
MARGIN = 28.0

MIN_BODY_PT = 16.0      # R3 floor
QUESTION_PT = 22.0      # starting size; shrinks to MIN_BODY_PT if needed
ANSWER_PT = 20.0

# Buttons (tap targets) sit in the top band, away from where the pen writes.
BUTTON_H = 40.0
BUTTON_W = 150.0
TOP_BAND = MARGIN + BUTTON_H + 12  # content starts below this

# Grade boxes on the answer page (PDF coordinates, origin bottom-left).
GRADE_LABELS = ("Again", "Hard", "Good", "Easy")
BOX_W = 96.0
BOX_H = 64.0
BOX_GAP = (PAGE_W - 2 * MARGIN - 4 * BOX_W) / 3
BOX_Y = MARGIN + 40.0          # leaves room for labels and footer under the boxes
BOX_INSET = 7.0                # printed border is ignored when reading ink


def grade_box(i: int) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) of grade box i in PDF points, origin bottom-left."""
    x0 = MARGIN + i * (BOX_W + BOX_GAP)
    return (x0, BOX_Y, x0 + BOX_W, BOX_Y + BOX_H)


def grade_box_fraction(i: int) -> list[float]:
    """Inner detection area of box i as fractions of the page, origin TOP-left
    (the convention PyMuPDF uses when reading)."""
    x0, y0, x1, y1 = grade_box(i)
    x0, y0, x1, y1 = x0 + BOX_INSET, y0 + BOX_INSET, x1 - BOX_INSET, y1 - BOX_INSET
    return [x0 / PAGE_W, (PAGE_H - y1) / PAGE_H, x1 / PAGE_W, (PAGE_H - y0) / PAGE_H]
