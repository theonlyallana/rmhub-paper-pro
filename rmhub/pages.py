"""Turn AI answers into Paper Pro pages, and tablet pages into pictures an AI can read.

write_pdf understands a small, predictable subset of Markdown (headings, paragraphs, lists,
checkboxes, tables, code, and equations as $$LaTeX$$ on a line of their own) plus two commands on lines of their own:
  [space:6]   six ruled lines to write on
  [page]      start a new page
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import pymupdf
from reportlab.lib.colors import Color, black
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (Flowable, HRFlowable, PageBreak, Preformatted, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

from . import layout as L
from .equations import Equation, EquationError
from .look import GREY, RULE, fonts
from .text import Para, plain, with_maths

BODY = 14.0
WIDTH = L.PAGE_W - 2 * L.MARGIN
SHADE = Color(0.93, 0.93, 0.93)


# --- Markdown to PDF ---------------------------------------------------

class _Rules(Flowable):
    """Ruled lines to write on; moves to the next page rather than overflowing."""
    def __init__(self, lines: int):
        super().__init__()
        self.width, self.height = WIDTH, 30.0 * lines

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        self.canv.setStrokeColor(RULE)
        for i in range(int(self.height // 30)):
            self.canv.line(0, i * 30 + 2, self.width, i * 30 + 2)


class _Task(Para):
    """A list item with an empty (or crossed) box to tick with the pen."""
    done = False

    def draw(self):
        super().draw()
        c, s = self.canv, 13
        x, y = self.style.leftIndent - 22, self.height - 16
        c.setStrokeColor(black)
        c.rect(x, y, s, s)
        if self.done:
            c.line(x + 3, y + 3, x + s - 3, y + s - 3)
            c.line(x + 3, y + s - 3, x + s - 3, y + 3)


def _markup(text: str) -> str:
    s = escape(text.strip())
    s = re.sub(r"`([^`]+)`", r'<font backColor="#eeeeee">\1</font>', s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"_\{([^{}]+)\}", r'<sub rise="3" size="10">\1</sub>', s)
    s = re.sub(r"\^\{([^{}]+)\}", r'<super rise="5" size="10">\1</super>', s)
    return re.sub(r"(?<![\w*])\*(?![\s*])([^*]+?)(?<!\s)\*(?![\w*])", r"<u>\1</u>", s)


def _inline(text: str) -> str:
    return with_maths(text, _markup)


def _styles():
    reg, bold = fonts()
    st = lambda name, size, **k: ParagraphStyle(name, fontSize=size, leading=size * 1.38, **{"fontName": reg, **k})
    return {
        "p": st("p", BODY, spaceAfter=8), "cell": st("cell", 12),
        "code": st("code", 10, fontName="Mono", backColor=SHADE, borderPadding=5, spaceBefore=6, spaceAfter=12),
        "h1": st("h1", 22, fontName=bold, spaceAfter=10), "h2": st("h2", 18, fontName=bold, spaceBefore=10, spaceAfter=6),
        "h3": st("h3", 15, fontName=bold, spaceBefore=8, spaceAfter=4),
    }


_ITEM = re.compile(r"^(\s*)(?:([-*+])|(\d+)[.)])\s+(?:\[([ xX])\]\s+)?(.*)$")
_COMMAND = re.compile(r"^\[(space|page)(?::(\d+))?\]$")
_MATH = re.compile(r"^\$\$(.+)\$\$$")
_BLOCK = re.compile(r"^(#{1,6}\s|```|\$\$|\||\s*([-*+]|\d+[.)])\s|\[(space|page)|(-{3,}|\*{3,})\s*$)")


def _cells(rows: list[str]) -> list[list[str]]:
    cells = [[c.strip() for c in re.split(r"(?<!\\)\|(?=(?:[^$]*\$[^$]*\$)*[^$]*$)", r.strip().strip("|"))] for r in rows]
    cells = [r for i, r in enumerate(cells) if not (i == 1 and all(re.fullmatch(r":?-+:?", c) for c in r))]
    n = max(map(len, cells))
    return [r + [""] * (n - len(r)) for r in cells]


def parse(md: str) -> list[tuple]:
    """Markdown as a list of blocks, shared by the PDF and notebook writers:
    ("heading", level, text)  ("para", text)  ("code", text)  ("table", rows)  ("space", lines)  ("rule",)  ("page",)  ("math", latex)
    ("bullet", depth, text)   ("number", depth, text, n)   ("task", depth, text, done)
    """
    out: list[tuple] = []
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        s = line.strip()
        if not s:
            continue
        if s.startswith("```"):
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i]); i += 1
            i += 1
            out.append(("code", "\n".join(code)))
        elif m := _MATH.match(s):
            out.append(("math", m[1].strip()))
        elif m := _COMMAND.match(s):
            out.append(("page",) if m[1] == "page" else ("space", max(1, min(int(m[2] or 6), 18))))
        elif m := re.match(r"^(#{1,6})\s+(.*)$", s):
            out.append(("heading", len(m[1]), m[2]))
        elif re.fullmatch(r"-{3,}|\*{3,}", s):
            out.append(("rule",))
        elif s.startswith("|"):
            rows = [s]
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip()); i += 1
            out.append(("table", _cells(rows)))
        elif m := _ITEM.match(line):
            depth = min(len(m[1].expandtabs(4)) // 2, 3)
            if m[4] is not None:
                out.append(("task", depth, m[5], m[4] != " "))
            elif m[2]:
                out.append(("bullet", depth, m[5]))
            else:
                out.append(("number", depth, m[5], int(m[3])))
        else:
            para = [s]
            while i < len(lines) and lines[i].strip() and not _BLOCK.match(lines[i]):
                para.append(lines[i].strip()); i += 1
            out.append(("para", " ".join(para)))
    return out


def _table(rows: list[list[str]], st) -> Table:
    longest = [max(6, *(min(len(r[k]), 40) for r in rows)) for k in range(len(rows[0]))]
    data = [[Para(_inline(f"**{c}**" if i == 0 and c else c), st["cell"]) for c in r] for i, r in enumerate(rows)]
    return Table(data, colWidths=[WIDTH * w / sum(longest) for w in longest], repeatRows=1, spaceBefore=4, spaceAfter=12,
                 style=TableStyle([("GRID", (0, 0), (-1, -1), 0.7, GREY), ("BACKGROUND", (0, 0), (-1, 0), SHADE),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))


def _item(block: tuple, st) -> Para:
    kind, depth, text = block[:3]
    indent = 24 + 20 * depth
    style = ParagraphStyle("li", parent=st["p"], leftIndent=indent, bulletIndent=indent - 20, spaceAfter=5,
                           bulletFontName=st["p"].fontName, bulletFontSize=BODY)
    if kind == "task":
        p = _Task(_inline(text), style)
        p.done = block[3]
        return p
    return Para(_inline(text), style, bulletText="•" if kind == "bullet" else f"{block[3]}.")


def _math(tex: str, st) -> Flowable:
    try:
        return Equation(tex, WIDTH, size=20)
    except EquationError:  # better the LaTeX than nothing
        return Preformatted(tex, st["code"], maxLineLength=64)


def _flow(md: str) -> list[Flowable]:
    st = _styles()
    make = {
        "heading": lambda b: Para(_inline(b[2]), st[f"h{min(b[1], 3)}"]),
        "para": lambda b: Para(_inline(b[1]), st["p"]),
        "code": lambda b: Preformatted(b[1], st["code"], maxLineLength=64),
        "table": lambda b: _table(b[1], st),
        "math": lambda b: _math(b[1], st),
        "space": lambda b: _Rules(b[1]),
        "rule": lambda b: HRFlowable(width="100%", color=RULE, spaceBefore=6, spaceAfter=10),
        "page": lambda b: PageBreak(),
    }
    return [make.get(b[0], lambda b: _item(b, st))(b) for b in parse(md)]


def page_footer(title: str):
    def footer(c, doc):
        c.setFont(fonts()[0], 8)
        c.setFillColor(GREY)
        c.drawString(L.MARGIN, 12, f"{plain(title)[:70]} · {doc.page}")
    return footer


def write_pdf(title: str, markdown: str, out: Path) -> Path:
    """Typeset an answer at Paper Pro size. out only appears once it is complete."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")

    footer = page_footer(title)
    try:
        flow = [Para(_inline(title), _styles()["h1"])] + (_flow(markdown) or [Spacer(1, 1)])
        SimpleDocTemplate(str(tmp), pagesize=(L.PAGE_W, L.PAGE_H), title=plain(title), author="rmhub", leftMargin=L.MARGIN - 6,
                          rightMargin=L.MARGIN - 6, topMargin=L.MARGIN, bottomMargin=L.MARGIN,
                          ).build(flow, onFirstPage=footer, onLaterPages=footer)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


def image_to_pdf(image: Path, out: Path) -> Path:
    """A picture at the top of a Paper Pro page, with the rest left blank to write on."""
    pix = pymupdf.Pixmap(str(image))
    scale = min(WIDTH / pix.width, (L.PAGE_H - 2 * L.MARGIN) / pix.height)
    with pymupdf.open() as doc:
        page = doc.new_page(width=L.PAGE_W, height=L.PAGE_H)
        page.insert_image(pymupdf.Rect(L.MARGIN, L.MARGIN, L.MARGIN + pix.width * scale, L.MARGIN + pix.height * scale),
                          filename=str(image))
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        doc.save(out)
    return Path(out)


# --- tablet pages to pictures ------------------------------------------

TILE_H = 750.0    # points; a scrolled page can be over 7,000 pt long, so it is cut into readable pieces
OVERLAP = 40.0    # so a line of writing on a cut is whole in one of the pieces
INK_LEVEL = 140   # template lines are lighter than this, pen strokes darker
MIN_INK = 150     # inked pixels at 72 dpi; fewer is a stray dot


@dataclass
class PageImage:
    number: int       # from 1
    key: str          # changes when anything on the page changes
    tiles: list[bytes]  # PNG, top to bottom


def written_pages(pdf: Path) -> list[PageImage]:
    """The pages of a tablet export that have writing on them."""
    found = []
    with pymupdf.open(pdf) as doc:
        for n, page in enumerate(doc, 1):
            small = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
            if sum(1 for v in small.samples if v < INK_LEVEL) < MIN_INK:
                continue
            r = page.rect
            tiles, top = [], r.y0
            while True:
                bottom = min(top + TILE_H, r.y1)
                clip = pymupdf.Rect(r.x0, top, r.x1, bottom)
                tiles.append(page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip, alpha=False).tobytes("png"))
                if bottom >= r.y1:
                    break
                top = bottom - OVERLAP
            found.append(PageImage(n, hashlib.sha256(small.samples).hexdigest()[:16], tiles))
    return found
