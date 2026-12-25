"""Render a review session as a tappable PDF sized for the Paper Pro.

Page order: index page(s), then for each card a question page and an answer
page, then an end page. Every page is a named destination; buttons are PDF
GoTo links, which the stock reMarkable PDF reader follows on tap.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import Color, black, white
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from . import layout as L
from .deck import Card, Deck, write_atomic

GREY = Color(0.45, 0.45, 0.45)
RULE = Color(0.78, 0.78, 0.78)

_FONT_DIR = Path(__file__).parent / "fonts"  # bundled, so maths and Greek print the same on every PC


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


HOW_TO = ("Tap buttons with your finger. The pen only writes.",
          "1. Write your answer on the question page, then tap Answer.",
          "2. On the answer page, mark ONE box at the bottom with the pen.",
          "3. Tap Next. You can also swipe to turn pages.")


class LayoutError(ValueError):
    """A card does not fit on its page at the minimum readable size."""


@dataclass
class Review:
    pdf: Path
    manifest: Path
    review_id: str
    card_ids: list[str]


def _fit(text: str, width: float, height: float, start: float, bold: bool = False, color=black) -> tuple[Paragraph, float]:
    """Largest font size >= MIN_BODY_PT at which text fits the box."""
    reg, bd = fonts()
    size = start
    safe = escape(text).replace("\n", "<br/>")
    while size >= L.MIN_BODY_PT:
        style = ParagraphStyle("p", fontName=bd if bold else reg, fontSize=size, leading=size * 1.3, textColor=color)
        p = Paragraph(safe, style)
        _, h = p.wrap(width, height)
        if h <= height:
            return p, size
        size -= 1
    raise LayoutError(f"text does not fit at {L.MIN_BODY_PT} pt: {text[:60]!r}")


def _button(c: Canvas, x: float, label: str, dest: str, align_right: bool = False) -> None:
    _, bd = fonts()
    y = L.PAGE_H - L.MARGIN - L.BUTTON_H
    if align_right:
        x = L.PAGE_W - L.MARGIN - L.BUTTON_W
    c.setStrokeColor(black)
    c.setLineWidth(1.2)
    c.roundRect(x, y, L.BUTTON_W, L.BUTTON_H, 8, stroke=1, fill=0)
    c.setFont(bd, 15)
    c.setFillColor(black)
    c.drawCentredString(x + L.BUTTON_W / 2, y + L.BUTTON_H / 2 - 5, label)
    c.linkAbsolute(label, dest, Rect=(x, y, x + L.BUTTON_W, y + L.BUTTON_H), thickness=0)


def _footer(c: Canvas, text: str) -> None:
    reg, _ = fonts()
    c.setFont(reg, 8)
    c.setFillColor(GREY)
    c.drawString(L.MARGIN, 12, text)
    c.setFillColor(black)


def _header_note(c: Canvas, text: str) -> None:
    reg, _ = fonts()
    c.setFont(reg, 12)
    c.setFillColor(GREY)
    c.drawCentredString(L.PAGE_W / 2, L.PAGE_H - L.MARGIN - L.BUTTON_H / 2 - 4, text)
    c.setFillColor(black)


def render_review(deck: Deck, cards: list[Card], out_pdf: Path, today: date | None = None,
                  deck_path: str = "") -> Review:
    if not cards:
        raise ValueError("no cards to review")
    today = today or date.today()
    reg, bd = fonts()
    review_id = f"{today.isoformat()}-{uuid.uuid4().hex[:6]}"
    n = len(cards)
    width = L.PAGE_W - 2 * L.MARGIN

    # index pages: 14 rows each, which leaves room for the instructions
    per_index = 14
    n_index = (n + per_index - 1) // per_index
    q_page = lambda k: n_index + 2 * k          # 0-based page numbers
    a_page = lambda k: n_index + 2 * k + 1
    end_page = n_index + 2 * n

    out_pdf = Path(out_pdf)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    tmp_pdf = out_pdf.with_suffix(".tmp.pdf")
    c = Canvas(str(tmp_pdf), pagesize=(L.PAGE_W, L.PAGE_H))
    c.setTitle(f"{deck.name} review {today.isoformat()}")
    c.setAuthor("rmhub")

    # --- index ---------------------------------------------------------
    for ip in range(n_index):
        c.bookmarkPage(f"p{ip}")
        _button(c, 0, "Start  ›", f"p{q_page(0)}", align_right=True)
        c.setFont(bd, 22)
        c.drawString(L.MARGIN, L.PAGE_H - L.TOP_BAND - 24, deck.name[:34])
        c.setFont(reg, 16)
        c.setFillColor(GREY)
        c.drawString(L.MARGIN, L.PAGE_H - L.TOP_BAND - 48, f"Review for {today:%a %d %b %Y}  ·  {n} cards")
        c.setFillColor(black)
        y = L.PAGE_H - L.TOP_BAND - 84
        for k in range(ip * per_index, min(n, (ip + 1) * per_index)):
            label = f"{k + 1}.  {cards[k].front}".replace("\n", " ")
            while c.stringWidth(label, reg, 16) > width - 10 and len(label) > 4:
                label = label[:-2]
            if label != f"{k + 1}.  {cards[k].front}".replace("\n", " "):
                label = label.rstrip() + "…"
            c.setFont(reg, 16)
            c.drawString(L.MARGIN, y, label)
            c.linkAbsolute(label, f"p{q_page(k)}", Rect=(L.MARGIN, y - 6, L.PAGE_W - L.MARGIN, y + 18), thickness=0)
            y -= 28
        if ip == 0:
            how = Paragraph("<br/>".join(HOW_TO), ParagraphStyle("how", fontName=reg, fontSize=13, leading=20, textColor=GREY))
            _, h = how.wrap(width, 200)
            how.drawOn(c, L.MARGIN, L.MARGIN + 14)
        _footer(c, f"rmhub {review_id} · index {ip + 1}/{n_index}")
        c.showPage()

    manifest_cards = []
    for k, card in enumerate(cards):
        nxt = f"p{q_page(k + 1)}" if k + 1 < n else f"p{end_page}"

        # --- question page ---------------------------------------------
        c.bookmarkPage(f"p{q_page(k)}")
        _button(c, L.MARGIN, "‹  Index", "p0")
        _button(c, 0, "Answer  ›", f"p{a_page(k)}", align_right=True)
        _header_note(c, f"{k + 1} / {n}")
        q_top = L.PAGE_H - L.TOP_BAND - 8
        q_h = 200
        p, _ = _fit(card.front, width, q_h, L.QUESTION_PT, bold=True)
        _, ph = p.wrap(width, q_h)
        p.drawOn(c, L.MARGIN, q_top - ph)
        # answer area with light ruling
        area_top = q_top - ph - 28
        c.setFont(reg, 12)
        c.setFillColor(GREY)
        c.drawString(L.MARGIN, area_top, "Write your answer, then tap Answer with your finger to mark it.")
        c.setFillColor(black)
        box_top = area_top - 10
        box_bottom = L.MARGIN + 12
        c.setStrokeColor(RULE)
        c.setLineWidth(0.8)
        c.roundRect(L.MARGIN, box_bottom, width, box_top - box_bottom, 8, stroke=1, fill=0)
        yy = box_top - 34
        while yy > box_bottom + 12:
            c.line(L.MARGIN + 12, yy, L.PAGE_W - L.MARGIN - 12, yy)
            yy -= 34
        c.setStrokeColor(black)
        _footer(c, f"rmhub {review_id} · card {card.id} · Q")
        c.showPage()

        # --- answer page -----------------------------------------------
        c.bookmarkPage(f"p{a_page(k)}")
        _button(c, L.MARGIN, "‹  Question", f"p{q_page(k)}")
        _button(c, 0, "Next  ›" if k + 1 < n else "Finish  ›", nxt, align_right=True)
        _header_note(c, f"{k + 1} / {n}")
        top = L.PAGE_H - L.TOP_BAND - 8
        qsmall, _ = _fit(card.front, width, 150, 16, color=GREY)
        _, qh = qsmall.wrap(width, 150)
        qsmall.drawOn(c, L.MARGIN, top - qh)
        c.setStrokeColor(RULE)
        c.line(L.MARGIN, top - qh - 12, L.PAGE_W - L.MARGIN, top - qh - 12)
        c.setStrokeColor(black)
        ans_top = top - qh - 28
        grade_top = L.BOX_Y + L.BOX_H + 34
        avail = ans_top - grade_top
        ap, _ = _fit(card.back, width, avail, L.ANSWER_PT)
        _, ah = ap.wrap(width, avail)
        ap.drawOn(c, L.MARGIN, ans_top - ah)
        # grade boxes
        c.setFont(reg, 12)
        c.setFillColor(GREY)
        c.drawString(L.MARGIN, L.BOX_Y + L.BOX_H + 12, "Mark ONE box with the pen, then tap Next with your finger.")
        c.setFillColor(black)
        c.setLineWidth(1.4)
        for i, lab in enumerate(L.GRADE_LABELS):
            x0, y0, x1, y1 = L.grade_box(i)
            c.roundRect(x0, y0, x1 - x0, y1 - y0, 8, stroke=1, fill=0)
            c.setFont(bd, 14)
            c.drawCentredString((x0 + x1) / 2, y0 - 18, lab)
        _footer(c, f"rmhub {review_id} · card {card.id} · A")
        c.showPage()

        manifest_cards.append({
            "card_id": card.id,
            "q_page": q_page(k),
            "a_page": a_page(k),
            "boxes": [L.grade_box_fraction(i) for i in range(4)],
        })

    # --- end page ----------------------------------------------------------
    c.bookmarkPage(f"p{end_page}")
    _button(c, L.MARGIN, "‹  Index", "p0")
    c.setFont(bd, 26)
    c.drawCentredString(L.PAGE_W / 2, L.PAGE_H / 2 + 30, "Review complete")
    c.setFont(reg, 16)
    c.setFillColor(GREY)
    c.drawCentredString(L.PAGE_W / 2, L.PAGE_H / 2 - 4, "Plug the tablet in and run:  rmhub sync")
    c.setFillColor(black)
    _footer(c, f"rmhub {review_id} · end")
    c.showPage()
    c.save()
    os.replace(tmp_pdf, out_pdf)

    manifest = {
        "review_id": review_id,
        "date": today.isoformat(),
        "deck_name": deck.name,
        "deck_path": deck_path,
        "page_count": end_page + 1,
        "grades": [g.lower() for g in L.GRADE_LABELS],
        "cards": manifest_cards,
    }
    man_path = out_pdf.with_suffix(".manifest.json")
    write_atomic(man_path, json.dumps(manifest, indent=2))
    return Review(pdf=out_pdf, manifest=man_path, review_id=review_id, card_ids=[c.id for c in cards])
