"""Read self-grades from the annotated PDF the tablet exports.

For each answer page we rasterise the inner area of the four grade boxes and
measure the share of "inked" pixels. Exactly one inked box gives a grade;
none or several are reported back and never guessed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pymupdf

INK_DELTA = 60        # a pixel is ink if min(R,G,B) is this far below white
MARK_FRACTION = 0.004  # box counts as marked if >= 0.4 % of its inner area is ink. On a real Paper Pro an empty
                       # box reads exactly 0 and one short stroke 1.8 %; a stray dot is about 0.1 %
ZOOM = 3.0


@dataclass
class CardResult:
    card_id: str
    status: str            # "graded" | "unmarked" | "ambiguous" | "missing"
    grade: str | None
    ink: list[float]       # ink fraction per box, for audit
    page: int | None


def _ink_fraction(page: pymupdf.Page, frac: list[float]) -> float:
    r = page.rect
    clip = pymupdf.Rect(r.x0 + frac[0] * r.width, r.y0 + frac[1] * r.height,
                        r.x0 + frac[2] * r.width, r.y0 + frac[3] * r.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM), clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    data = pix.samples
    n = pix.width * pix.height
    if n == 0:
        return 0.0
    inked = 0
    for i in range(0, len(data), 3):
        if 255 - min(data[i], data[i + 1], data[i + 2]) >= INK_DELTA:
            inked += 1
    return inked / n


def page_tag(review_id: str, card_id: str, side: str = "A") -> str:
    return f"rmhub {review_id} · card {card_id} · {side}"  # printed in the footer by render.py


def find_page(doc: pymupdf.Document, expected: int, tag: str) -> int | None:
    if 0 <= expected < doc.page_count and tag in doc[expected].get_text():
        return expected
    for i in range(doc.page_count):  # pages moved or inserted on the tablet
        if tag in doc[i].get_text():
            return i
    return None


def is_review(pdf: Path, review_id: str) -> bool:
    """Whether a tablet export is this review, not another one with the same title."""
    with pymupdf.open(pdf) as doc:
        return any(f"rmhub {review_id} " in page.get_text() for page in doc)


def read_grades(annotated_pdf: Path, manifest_path: Path) -> list[CardResult]:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    grades = manifest["grades"]
    results = []
    with pymupdf.open(annotated_pdf) as doc:
        for entry in manifest["cards"]:
            pno = find_page(doc, entry["a_page"], page_tag(manifest["review_id"], entry["card_id"]))
            if pno is None:
                results.append(CardResult(entry["card_id"], "missing", None, [], None))
                continue
            page = doc[pno]
            ink = [round(_ink_fraction(page, b), 4) for b in entry["boxes"]]
            marked = [i for i, f in enumerate(ink) if f >= MARK_FRACTION]
            if len(marked) == 1:
                results.append(CardResult(entry["card_id"], "graded", grades[marked[0]], ink, pno))
            elif not marked:
                results.append(CardResult(entry["card_id"], "unmarked", None, ink, pno))
            else:
                results.append(CardResult(entry["card_id"], "ambiguous", None, ink, pno))
    return results
