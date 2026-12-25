"""Maths typeset from LaTeX, with numbered parts that can be highlighted one at a time.

A part is marked in the LaTeX as \\part{1}{...}. ziamath typesets the whole line, each part in a colour of its
own that only serves to find its shapes again, so the parts keep the exact places they have in the equation.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache

import latex2mathml.converter
import ziamath
from reportlab.lib.colors import black, white
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Flowable

from .look import LATER, PARTS, fonts, light, tint

SIZE, MIN_SIZE = 28.0, 13.0
BADGE = 8.0  # radius
_PART, _NUM = re.compile(r"\\part\s*\{\s*(\d+)\s*\}\s*\{"), re.compile(r"-?\d*\.?\d+(?:e-?\d+)?")
_TOKEN = re.compile(r"[A-Za-z]|-?\d*\.?\d+(?:e-?\d+)?")


class EquationError(ValueError):
    pass


@dataclass
class _Shape:
    part: int                    # 0 is outside every part
    piece: int                   # a part may stand in several places; each is a piece
    path: list[tuple]            # ("M", x, y), ("L", x, y), ("Q", x1, y1, x, y), ("C", ...), ("Z",); y points down from the baseline
    box: tuple[float, float, float, float]


@dataclass
class Line:
    shapes: list[_Shape]
    box: tuple[float, float, float, float]
    pieces: list[tuple[int, tuple[float, float, float, float]]] = field(default_factory=list)


def _union(boxes):
    boxes = list(boxes)
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _parts(tex: str) -> list[tuple[int, int, int, str]]:
    """Every \\part{n}{...} as (start, end, n, what is inside)."""
    out, at = [], 0
    while m := _PART.search(tex, at):
        depth, end = 1, m.end()
        while end < len(tex) and depth:
            depth += {"{": 1, "}": -1}.get(tex[end], 0) if tex[end - 1] != "\\" else 0
            end += 1
        inside = tex[m.end():end - 1]
        if depth:
            raise EquationError(f"part {m[1]} is not closed")
        if _PART.search(inside):
            raise EquationError(f"part {m[1]} has another part inside it")
        out.append((m.start(), end, int(m[1]), inside))
        at = end
    return out


def part_tex(tex: str | list[str], n: int) -> str:
    """The LaTeX of one part, where it first stands."""
    return next((p[3] for t in ([tex] if isinstance(tex, str) else tex) for p in _parts(t) if p[2] == n), "")


def _path(d: str) -> list[tuple]:
    out, tokens, i, n = [], _TOKEN.findall(d), 0, {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0}
    while i < len(tokens):
        cmd = tokens[i]
        if cmd not in n:
            raise EquationError("this equation uses a shape that can't be drawn")
        out.append((cmd, *map(float, tokens[i + 1:i + 1 + n[cmd]])))
        i += 1 + n[cmd]
    return out


def _mathml(tex: str) -> str:
    try:
        ml = latex2mathml.converter.convert(tex)
        ET.fromstring(ml)
    except Exception as e:  # the converter has no error type of its own
        raise EquationError(f"cannot read the LaTeX {tex[:80]!r} ({type(e).__name__})") from None
    if unknown := re.search(r"\\[A-Za-z]+", ml):
        raise EquationError(f"unknown LaTeX command {unknown[0]}")
    return ml


@lru_cache(maxsize=512)
def typeset(tex: str, inline: bool = False) -> Line:
    """One line of LaTeX as shapes, at SIZE. Raises EquationError if any of it is not understood."""
    if not isinstance(tex, str) or not tex.strip() or len(tex) > 1500:
        raise EquationError("an equation needs its LaTeX as text")
    tex, marked, at = tex.strip().strip("$"), "", 0
    parts = _parts(tex)
    for k, (start, end, _, inside) in enumerate(parts, 1):
        marked += f"{tex[at:start]}{{\\textcolor{{#fe{k:04x}}}{{{inside}}}}}"
        at = end
    marked += tex[at:]
    _mathml(marked)
    try:
        ziamath.config.svg2 = False
        root = ET.fromstring(ziamath.Latex(marked, size=SIZE, inline=inline).svg())
    except Exception as e:  # nor has the typesetter
        raise EquationError(f"cannot typeset {tex[:80]!r} ({type(e).__name__})") from None
    shapes: list[_Shape] = []

    def walk(el, move):
        if t := el.get("transform"):
            sx, sy, dx, dy = move
            for k, args in re.findall(r"(\w+)\s*\(([^)]*)\)", t):
                v = [float(x) for x in _NUM.findall(args)]
                if k == "translate":
                    a = 1, 1, v[0], v[1] if len(v) > 1 else 0
                elif k == "scale":
                    a = v[0], v[-1], 0, 0
                elif k == "matrix" and v[1] == v[2] == 0:
                    a = v[0], v[3], v[4], v[5]
                else:
                    raise EquationError("this equation uses a shape that can't be drawn")
                sx, sy, dx, dy = sx * a[0], sy * a[1], dx + sx * a[2], dy + sy * a[3]
            move = sx, sy, dx, dy
        kind, path = el.tag.rpartition("}")[2], []
        if kind == "rect":
            x, y, w, h = (float(el.get(k, 0)) for k in ("x", "y", "width", "height"))
            path = [("M", x, y), ("L", x + w, y), ("L", x + w, y + h), ("L", x, y + h), ("Z",)]
        elif kind == "path":
            path = _path(el.get("d", ""))
        elif kind not in ("svg", "g"):
            raise EquationError(f"this equation uses a shape that can't be drawn ({kind})")
        if path and el.get("fill") != "none":
            sx, sy, dx, dy = move
            path = [(p[0], *(v * (sy if i % 2 else sx) + (dy if i % 2 else dx) for i, v in enumerate(p[1:]))) for p in path]
            xs, ys = [v for p in path for v in p[1::2]], [v for p in path for v in p[2::2]]
            piece = int(m[1], 16) if (m := re.fullmatch(r"#fe([0-9a-f]{4})", el.get("fill", ""))) else 0
            shapes.append(_Shape(parts[piece - 1][2] if piece else 0, piece, path, (min(xs), min(ys), max(xs), max(ys))))
        for child in el:
            walk(child, move)

    walk(root, (1.0, 1.0, 0.0, 0.0))
    if not shapes:
        raise EquationError("the equation is empty")
    line = Line(shapes, _union(s.box for s in shapes))
    for k, (_, _, n, _) in enumerate(parts, 1):
        if found := [s.box for s in shapes if s.piece == k]:
            line.pieces.append((n, _union(found)))
    return line


def draw_shape(c, path: list[tuple], at) -> None:
    p, here = c.beginPath(), (0.0, 0.0)
    for cmd, *v in path:
        pts = [at(v[i], v[i + 1]) for i in range(0, len(v), 2)]
        if cmd == "M":
            p.moveTo(*pts[0])
        elif cmd == "L":
            p.lineTo(*pts[0])
        elif cmd == "Q":  # PDF only has cubic curves
            q, end = pts
            p.curveTo(*(a + 2 / 3 * (b - a) for a, b in zip(here, q)), *(a + 2 / 3 * (b - a) for a, b in zip(end, q)), *end)
        elif cmd == "C":
            p.curveTo(*pts[0], *pts[1], *pts[2])
        else:
            p.close()
        here = pts[-1] if pts else here
    c.drawPath(p, stroke=0, fill=1)


class Formula:
    """A formula inside a line of text, at a font size. y is the baseline of the text."""

    def __init__(self, tex: str, size: float, inline: bool = True, color=black):
        self.line, self.k, self.color = typeset(tex, inline), size / SIZE, color
        x0, y0, x1, y1 = self.line.box
        self.width, self.up, self.down = (x1 - x0) * self.k + 1, max(-y0, 0) * self.k, max(y1, 0) * self.k

    def draw(self, c, x: float, y: float, shrink: float = 1.0) -> None:
        k, x0 = self.k * shrink, self.line.box[0]
        c.saveState()
        c.setFillColor(self.color)
        for s in self.line.shapes:
            draw_shape(c, s.path, lambda a, b: (x + 0.5 + (a - x0) * k, y - b * k))
        c.restoreState()


class Equation(Flowable):
    """focus None shows every part in its colour. A number highlights that part and greys the later ones."""

    def __init__(self, tex: str | list[str], width: float, size: float = SIZE, focus: int | None = None):
        super().__init__()
        lines = tex if isinstance(tex, list) else [tex]
        if not 0 < len(lines) <= 6:
            raise EquationError("an equation needs 1 to 6 lines")
        self.lines, self.width, self.focus = [typeset(t) for t in lines], width, focus
        self.parts = sorted({n for ln in self.lines for n, _ in ln.pieces})
        widest = max(ln.box[2] - ln.box[0] for ln in self.lines)
        self.k = min(size / SIZE, (width - 10) / widest)
        if self.k * SIZE < min(size, MIN_SIZE):
            raise EquationError('the equation is too wide for the page; give "tex" as a list of shorter lines')
        self.under = 2 * BADGE + 6 if self.parts else 0
        self.heights = [(ln.box[3] - ln.box[1]) * self.k + 14 + self.under for ln in self.lines]
        self.height = sum(self.heights)
        self.spaceBefore, self.spaceAfter = 2, 8

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        c, top = self.canv, self.height
        c.saveState()
        for ln, h in zip(self.lines, self.heights):
            x0, y0, x1, _ = ln.box
            left, up = (self.width - (x1 - x0) * self.k) / 2, top - 7
            at = lambda x, y: (left + (x - x0) * self.k, up - (y - y0) * self.k)
            for n, b in ln.pieces:
                if self.focus not in (None, n):
                    continue
                (ax, ay), (bx, by) = at(b[0], b[1]), at(b[2], b[3])
                col = PARTS[(n - 1) % len(PARTS)]
                c.setFillColor(tint(col))
                c.setStrokeColor(black if light(col) else col)
                c.setLineWidth(0.9 if light(col) else 1.6)
                c.roundRect(ax - 3, by - 3.5, bx - ax + 6, ay - by + 7, 3, stroke=1, fill=1)
                badge(c, (ax + bx) / 2, by - 6 - BADGE, n)
            for s in ln.shapes:
                c.setFillColor(LATER if self.focus and s.part > self.focus else black)
                draw_shape(c, s.path, at)
            top -= h
        c.restoreState()


def badge(c, x: float, y: float, n: int, r: float = BADGE) -> None:
    """A part's number in a filled circle."""
    col = PARTS[(n - 1) % len(PARTS)]
    c.setDash([])
    c.setLineWidth(0.9)
    c.setStrokeColor(black if light(col) else col)
    c.setFillColor(col)
    c.circle(x, y, r - 0.45, stroke=1, fill=1)
    c.setFillColor(black if light(col) else white)
    font, size = fonts()[1], r * 1.5
    c.setFont(font, size)
    c.drawString(x - pdfmetrics.stringWidth(str(n), font, size) / 2, y - size * 0.36, str(n))


# --- maths as plain characters, for places that can't show it typeset --------

_SUB = dict(zip("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ"))
_SUP = dict(zip("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ"))
_OVER = {"→": "\u20d7", "⃗": "\u20d7", "^": "\u0302", "ˆ": "\u0302", "˙": "\u0307", "¨": "\u0308", "¯": "\u0304", "―": "\u0304", "~": "\u0303"}


def _script(text: str, table: dict, mark: str) -> str:
    text = text.replace("−", "-")
    if not text or all(ch in table for ch in text):
        return "".join(table[ch] for ch in text)
    return mark + (text if text.isalnum() or len(text) == 1 else f"({text})")


def _group(text: str) -> str:
    return f"({text})" if re.search(r"[+\-−/ =]", text) else text


def as_characters(tex: str) -> str:
    """LaTeX as one line of Unicode, such as ∂u/∂t or x². Raises EquationError if it is not understood."""
    def read(el) -> str:
        kind, kids = el.tag.rpartition("}")[2], [read(k) for k in el]
        if kind == "mfrac":
            return f"{_group(kids[0])}/{_group(kids[1])}"
        if kind in ("msub", "munder"):
            return kids[0] + _script(kids[1], _SUB, "_")
        if kind == "msup":
            return kids[0] + _script(kids[1], _SUP, "^")
        if kind in ("msubsup", "munderover"):
            return kids[0] + _script(kids[1], _SUB, "_") + _script(kids[2], _SUP, "^")
        if kind == "mover":
            return kids[0] + _OVER.get(kids[1].strip(), "") if len(kids[0]) == 1 else kids[0]
        if kind == "msqrt":
            return "√" + _group("".join(kids))
        if kind == "mroot":
            return f"{kids[1]}√{_group(kids[0])}"
        if kind == "mtable":
            return "[" + "; ".join(kids) + "]"
        if kind == "mtr":
            return ", ".join(kids)
        if kind == "mspace":
            return " "
        text = unicodedata.normalize("NFKC", el.text or "")  # also turns bold and script letters into plain ones
        if kind == "mo" and text in "=+−-<>≤≥≈≠→×·∝≡" and text and not kids:
            return f" {text} "
        return text + "".join(kids)

    for start, end, _, inside in reversed(_parts(tex)):
        tex = tex[:start] + "{" + inside + "}" + tex[end:]
    out = re.sub(r"\s+", " ", read(ET.fromstring(_mathml(tex)))).strip()
    return re.sub(r"(^|[(=/,]\s*)([−+-]) ", r"\1\2", out).replace("( ", "(").replace(" )", ")")
