"""Diagrams from a small description, so an AI decides what to draw and this module draws it accurately.

A diagram is a dict: {"title", "caption", "items": [...]}, with optional "x" and "y" ranges, "axes" and "equal".
SPEC below is the full description and is given to the AI word for word.
Curves and flows are computed from formulas, and labels are moved off lines and off each other.
"""

from __future__ import annotations

import ast
import math
import operator
import re

import pymupdf
from reportlab.lib.colors import Color, black, white
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Flowable

from .equations import EquationError, Formula, badge
from .look import GREY, PARTS, fonts, light, tint
from .text import formula as maths_formula, pieces

SPEC = """A diagram is {"title": "...", "caption": "what to notice, one or two sentences", "items": [...]}. Filled shapes are drawn first, then the rest in order. Kinds:
{"kind": "line", "points": [[0,0],[2,1]], "arrow": "end", "label": "F"}   straight segments; "arrow" is "end", "both" or absent; "close": true joins the ends; "fill": true shades a closed shape
{"kind": "curve", "x": "t", "y": "1 - t**2", "t": [-1, 1], "label": "height"}   a formula in t; takes the same options as line
{"kind": "circle", "at": [0,0], "r": 1, "fill": true, "label": "..."}
{"kind": "field", "u": "-y", "v": "x", "grid": [8, 6]}   arrows of a vector field, formulas in x and y
{"kind": "flow", "u": "1", "v": "0.3*x", "starts": [[-3,0],[-3,1]]}   streamlines from each start
{"kind": "box", "at": [0,0], "size": [3,1], "text": "Pump"}   a labelled block, "at" is its centre
{"kind": "text", "at": [1,2], "text": "wall", "to": [0,1]}   "to" is optional and draws a thin pointer to that point; use it where there is no free space beside the thing
In the diagrams of an equation, an item may have "part": 2 instead of a color: it then shows that part of the equation, in its colour and with its number. Everything else there is black or grey.
Every item may have "color" (black, blue, red, orange, grey) and "dash": true. field and flow may have "where", a condition such as "x**2 + y**2 > 1", to leave out a solid body.
A point may have three numbers [x,y,z] for a 3D sketch: x points right, y up and z towards the reader, drawn at a slant: a point at z lands 0.45z further left and 0.35z lower, so use that to keep arrows outside the outline of a box.
For a graph add "axes": {"x": "time", "y": "speed", "xticks": [0, 1], "yticks": []} and "equal": false. "x": [min, max] and "y": [min, max] set the visible range; they are required with field or flow and otherwise optional.
Formulas may use + - * / **, comparisons, and, or, pi, e, sqrt, exp, log, sin, cos, tan, asin, acos, atan, atan2, sinh, cosh, tanh, abs, min, max. 
Labels are short: a word or two, or maths as $LaTeX$ like everywhere else, such as "$\\\\vec{F}_{x}$". They are placed beside their item automatically.
The screen shows colours dull and thin lines faint, so draw few things and draw them big, and draw the outline of an object in black. Keep arrows clear of the edges of a shape: start a force arrow a small gap away from the face and draw a shear arrow beside the edge, never on top of it. Draw coordinate axes as two short arrows with labels, not as text."""

# Bright, because the Paper Pro's screen makes colours darker and duller; see look.py
COLORS = {"black": Color(0, 0, 0), "blue": PARTS[0], "red": PARTS[1], "green": PARTS[5], "orange": PARTS[2], "grey": GREY, "gray": GREY}
COLORS |= {f"part {n}": c for n, c in enumerate(PARTS, 1)}
MAX_H, SIZE, MIN_SIZE = 250.0, 12.0, 8.5
SLANT = 0.45, 0.35  # how far one unit of z moves a point left and down
MAX_ITEMS = 60


class DiagramError(ValueError):
    pass


# --- formulas: a fixed list of operations, never Python's eval ---------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow,
        ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_FUNCS = {n: getattr(math, n) for n in ("sqrt", "exp", "log", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinh", "cosh", "tanh")}
_FUNCS |= {"abs": abs, "min": min, "max": max}


def formula(text: object, *names: str):
    """A function of the given names. Where it has no real value it returns None."""
    src = str(text).replace("^", "**")
    try:
        if len(src) > 300:
            raise SyntaxError
        tree = ast.parse(src.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        raise DiagramError(f"cannot read the formula {src[:80]!r}") from None

    def build(n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return lambda v, c=float(n.value): c
        if isinstance(n, ast.Name) and n.id in names:
            return lambda v, k=n.id: v[k]
        if isinstance(n, ast.Name) and n.id in ("pi", "e"):
            return lambda v, c=getattr(math, n.id): c
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            a, s = build(n.operand), -1 if isinstance(n.op, ast.USub) else 1
            return lambda v: s * a(v)
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b, op = build(n.left), build(n.right), _OPS[type(n.op)]
            return lambda v: op(a(v), b(v))
        if isinstance(n, ast.Compare) and all(type(o) in _OPS for o in n.ops):
            parts, ops = [build(p) for p in (n.left, *n.comparators)], [_OPS[type(o)] for o in n.ops]
            return lambda v: all(op(parts[i](v), parts[i + 1](v)) for i, op in enumerate(ops))
        if isinstance(n, ast.BoolOp):
            parts, both = [build(p) for p in n.values], all if isinstance(n.op, ast.And) else any
            return lambda v: both(p(v) for p in parts)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and n.args and not n.keywords:
            f, args = _FUNCS[n.func.id], [build(a) for a in n.args]
            return lambda v: f(*(a(v) for a in args))
        raise DiagramError(f"cannot use {ast.unparse(n)[:60]!r} in a formula")

    f = build(tree)

    def call(*values):
        try:
            r = f(dict(zip(names, map(float, values))))
            return r if isinstance(r, bool) else r if isinstance(r, (int, float)) and math.isfinite(r) else None
        except (ArithmeticError, ValueError):
            return None
        except TypeError:
            raise DiagramError(f"wrong use of a function in {src[:80]!r}") from None
    return call


# --- reading a description ---------------------------------------------------

def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e9:
        raise DiagramError(f"{what} must be a number, not {v!r}")
    return float(v)


def _point(p) -> tuple[float, float]:
    if not isinstance(p, (list, tuple)) or len(p) not in (2, 3):
        raise DiagramError(f"a point needs 2 or 3 numbers, not {p!r}")
    x, y, z = [_num(v, "a coordinate") for v in p] + [0.0] * (3 - len(p))
    return x - SLANT[0] * z, y - SLANT[1] * z


def _range(r, what: str) -> tuple[float, float]:
    if not isinstance(r, (list, tuple)) or len(r) != 2:
        raise DiagramError(f"{what} needs [min, max]")
    a, b = _num(r[0], what), _num(r[1], what)
    if a >= b:
        raise DiagramError(f"{what} needs min below max")
    return a, b


def _shapes(items: list[dict]) -> list[dict]:
    """Items with formulas for curves turned into points, and every value checked."""
    out = []
    for n, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise DiagramError(f"item {n} is not an object")
        kind, s = it.get("kind"), dict(it)
        try:
            if it.get("part") is not None:
                if type(it["part"]) is not int or not 1 <= it["part"] <= len(PARTS):
                    raise DiagramError(f'"part" must be a number from 1 to {len(PARTS)}')
                s["color"] = f"part {it['part']}"
                key = "text" if kind in ("text", "box") else "label"
                if kind not in ("field", "flow"):
                    s[key] = f"{chr(0x2775 + it['part'])} {it.get(key) or ''}".strip()
            elif str(it.get("color", "black")) not in COLORS:
                raise DiagramError(f"unknown color {it['color']!r}")
            if it.get("arrow") not in (None, False, "", "none", "end", "both"):
                raise DiagramError('"arrow" must be "end" or "both"')
            if kind == "line":
                s["runs"] = [[_point(p) for p in it.get("points") or []]]
                if len(s["runs"][0]) < 2:
                    raise DiagramError("a line needs at least 2 points")
                if it.get("close"):
                    s["runs"][0].append(s["runs"][0][0])
            elif kind == "curve":
                fx, fy, (a, b) = formula(it.get("x"), "t"), formula(it.get("y"), "t"), _range(it.get("t"), '"t"')
                runs: list[list] = [[]]
                for i in range(201):
                    t = a + (b - a) * i / 200
                    p = fx(t), fy(t)
                    if None in p:
                        runs.append([])
                    else:
                        runs[-1].append((float(p[0]), float(p[1])))
                s["runs"] = [r for r in runs if len(r) > 1]
                if not s["runs"]:
                    raise DiagramError("the curve has no real values")
            elif kind == "circle":
                s["at"], s["r"] = _point(it.get("at")), _num(it.get("r"), '"r"')
                if s["r"] <= 0:
                    raise DiagramError('"r" must be above 0')
            elif kind in ("field", "flow"):
                s["u"], s["v"] = formula(it.get("u"), "x", "y"), formula(it.get("v"), "x", "y")
                s["where"] = formula(it["where"], "x", "y") if it.get("where") else lambda x, y: True
                if kind == "field":
                    g = it.get("grid") or [9, 6]
                    s["grid"] = [max(2, min(16, int(_num(v, '"grid"')))) for v in g]
                    if len(s["grid"]) != 2:
                        raise DiagramError('"grid" needs 2 numbers')
                else:
                    s["starts"] = [_point(p) for p in it.get("starts") or []][:24]
                    if not s["starts"]:
                        raise DiagramError('a flow needs "starts"')
            elif kind == "box":
                s["at"], size = _point(it.get("at")), it.get("size")
                if not isinstance(size, (list, tuple)) or len(size) != 2 or min(_num(v, '"size"') for v in size) <= 0:
                    raise DiagramError('"size" needs [width, height]')
            elif kind == "text":
                s["at"] = _point(it.get("at"))
                if not str(it.get("text") or "").strip():
                    raise DiagramError("the text is empty")
                if it.get("to") is not None:
                    s["to"] = _point(it["to"])
            else:
                raise DiagramError(f"unknown kind {kind!r}")
            for key in ("label", "text"):
                _check_label(str(s.get(key) or ""))
        except DiagramError as e:
            raise DiagramError(f"item {n} ({kind}): {e}") from None
        out.append(s)
    if any(s.get("part") for s in out):  # there, a colour means a part of the equation and nothing else
        for s in out:
            if not s.get("part") and s.get("color") not in ("grey", "gray"):
                s["color"] = "black"
    return out


def _extent(shapes: list[dict]) -> tuple[list[float], list[float]]:
    xs, ys = [], []
    for s in shapes:
        pts = [p for r in s.get("runs", []) for p in r]
        if s["kind"] in ("circle", "box", "text"):
            (x, y), (w, h) = s["at"], (s["r"],) * 2 if s["kind"] == "circle" else [v / 2 for v in s.get("size", (0, 0))]
            pts = [(x - w, y - h), (x + w, y + h)]
        xs += [p[0] for p in pts]
        ys += [p[1] for p in pts]
    return xs, ys


# --- labels with maths, subscripts and powers --------------------------------

_SCRIPT = re.compile(r"([_^])\{([^{}]*)\}")


def _runs(text: str) -> list[tuple[str, int]]:
    """Text as (piece, level): -1 below the line, 0 on it, 1 above."""
    out, last = [], 0
    for m in _SCRIPT.finditer(text):
        out += [(text[last:m.start()], 0), (m[2], -1 if m[1] == "_" else 1)]
        last = m.end()
    return [r for r in out + [(text[last:], 0)] if r[0]]


class _Label:
    """One line of a label: its width, and how far it reaches above and below its baseline."""

    def __init__(self, text: str, size: float):
        self.size, self.up, self.down, self.parts = size, size * 0.95, size * 0.3, []
        for maths, t in pieces(text):
            if maths:
                f = maths_formula(t, size)
                self.up, self.down = max(self.up, f.up + 1), max(self.down, f.down + 1)
                self.parts.append((f, f.width))
            else:
                if m := re.match("[❶-❻] ?", t):
                    self.parts.append((ord(m[0][0]) - 0x2775, size * 1.35 + (5 if len(t) > 2 else 0)))
                    t = t[m.end():]
                for run, level in _runs(t):
                    s = size * (0.72 if level else 1)
                    self.parts.append(((run, level, s), pdfmetrics.stringWidth(run, "Body", s)))
        self.width, self.height = sum(w for _, w in self.parts), self.up + self.down

    def draw(self, c: Canvas, x: float, y: float, color=None) -> None:
        for part, w in self.parts:
            if isinstance(part, Formula):
                part.color = color or part.color
                part.draw(c, x, y)
            elif isinstance(part, int):
                c.saveState()
                badge(c, x + self.size * 0.62, y + self.size * 0.32, part, self.size * 0.62)
                c.restoreState()
            else:
                run, level, s = part
                c.setFont("Body", s)
                c.drawString(x, y + (0.36 * self.size if level > 0 else -0.2 * self.size if level else 0), run)
            x += w


def _check_label(text: str) -> None:
    try:
        pieces(text)
    except EquationError as e:
        raise DiagramError(str(e)) from None


# --- drawing ------------------------------------------------------------------

class Diagram(Flowable):
    """upto draws an equation's picture as far as that part: later parts are left out,
    earlier ones turn grey, and arrows keep only their number, as the picture is small."""

    def __init__(self, spec: dict, width: float, upto: int | None = None, max_h: float = MAX_H):
        super().__init__()
        fonts()
        if not isinstance(spec, dict) or not isinstance(spec.get("items"), list) or not spec["items"]:
            raise DiagramError('a diagram needs "items"')
        if len(spec["items"]) > MAX_ITEMS:
            raise DiagramError(f"at most {MAX_ITEMS} items")
        self.shapes, self.axes = _shapes(spec["items"]), spec.get("axes") if isinstance(spec.get("axes"), dict) else None
        xs, ys = _extent(self.shapes)
        ranges = []
        for key, vals in (("x", xs), ("y", ys)):
            if spec.get(key) is not None:
                ranges.append(_range(spec[key], f'"{key}"'))
            elif not vals or any(s["kind"] in ("field", "flow") for s in self.shapes):
                raise DiagramError(f'"{key}" range is missing')
            else:
                ranges.append((min(vals), max(vals)))
        (self.x0, x1), (self.y0, y1) = ranges
        dx, dy = max(x1 - self.x0, 1e-9), max(y1 - self.y0, 1e-9)
        if spec.get("equal", True) is not False:  # flat drawings still need some height
            dx, dy = max(dx, dy / 20), max(dy, dx / 20)
        self.pad_l, self.pad_b = (34.0, 30.0) if self.axes else (22.0, 20.0)
        self.width = width
        room_w, room_h = width - self.pad_l - 22, max_h - self.pad_b - 20
        if spec.get("equal", True) is False:
            self.sx, self.sy = room_w / dx, min(room_h, room_w * 0.55) / dy
        else:
            self.sx = self.sy = min(room_w / dx, room_h / dy)
        self.w, self.h = dx * self.sx, dy * self.sy
        self.pad_l += (room_w - self.w) / 2
        self.height = self.h + self.pad_b + 20
        if upto:  # only now, so that every step has the same scale
            self.shapes = [{**s, "color": "grey", "label": ""} if s.get("part", upto) < upto
                           else {**s, "label": s["label"][:1]} if s.get("part") and s.get("label") else s for s in self.shapes
                           if s.get("part", upto) == upto or (s["part"] < upto and s["kind"] != "text")]
        self.ink: list[tuple[float, float]] = []       # points on lines, for placing labels
        self.taken: list[tuple[float, float, float, float]] = []

    def wrap(self, aw, ah):
        return self.width, self.height

    def _at(self, p) -> tuple[float, float]:
        return self.pad_l + (p[0] - self.x0) * self.sx, self.pad_b + (p[1] - self.y0) * self.sy

    def _pen(self, s: dict, width: float = 1.9) -> None:
        if s.get("part") and str(s.get("color")).startswith("part"):
            width *= 1.7
        col = COLORS[str(s.get("color", "black"))]
        self.canv.setStrokeColor(col)
        self.canv.setFillColor(col)
        self.canv.setLineWidth(width)
        self.canv.setDash([5, 4] if s.get("dash") else [])

    def _path(self, pts, fill=None) -> None:
        p = self.canv.beginPath()
        p.moveTo(*pts[0])
        for q in pts[1:]:
            p.lineTo(*q)
        if fill:
            self.canv.saveState()
            self.canv.setFillColor(fill)
            self.canv.drawPath(p, stroke=0, fill=1)
            self.canv.restoreState()
        self.canv.drawPath(p, stroke=1, fill=0)
        for a, b in zip(pts, pts[1:]):
            n = max(1, min(200, int(math.dist(a, b) / 3)))
            self.ink += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1)]

    def _head(self, tip, back, size: float = 8.0) -> None:
        a = math.atan2(tip[1] - back[1], tip[0] - back[0])
        self.canv.setDash([])
        p, corners = self.canv.beginPath(), [(tip[0] + size * math.cos(a + da), tip[1] + size * math.sin(a + da)) for da in (2.72, -2.72)]
        p.moveTo(*tip)
        for q in corners:
            p.lineTo(*q)
        p.close()
        self.canv.drawPath(p, stroke=0, fill=1)
        for q in corners:  # a label must not hide half of the head
            self.ink += [(tip[0] + (q[0] - tip[0]) * i / 4, tip[1] + (q[1] - tip[1]) * i / 4) for i in range(5)] * 3

    @staticmethod
    def _back(pts, reach: float = 8.0):
        """The point about one arrow head before the end, so heads on curves point the right way."""
        return next((p for p in reversed(pts) if math.dist(p, pts[-1]) >= reach), pts[0])

    def _stroke(self, pts, s: dict, fill=None) -> None:
        self._pen(s)
        arrow, col = s.get("arrow"), COLORS[str(s.get("color", "black"))]
        heads = arrow in ("end", "both") and math.dist(pts[0], pts[-1]) + len(pts) > 2
        size = 12.0 if str(s.get("color")).startswith("part") else 9.0
        if light(col):  # a black line and head underneath, a little larger, make its edge
            width = self.canv._lineWidth
            self.canv.setStrokeColor(black)
            self.canv.setFillColor(black)
            self.canv.setLineWidth(width + 1.6)
            self._path(pts)
            for back, on in ((pts, heads), (pts[::-1], arrow == "both")):
                if on:
                    end, from_ = back[-1], self._back(back, size)
                    far = 1.8 / max(math.dist(end, from_), 1e-9)
                    self._head((end[0] + (end[0] - from_[0]) * far, end[1] + (end[1] - from_[1]) * far), from_, size + 3.2)
            self._pen(s)
        self._path(pts, fill)
        if heads:
            self._head(pts[-1], self._back(pts, size), size)
            if arrow == "both":
                self._head(pts[0], self._back(pts[::-1], size), size)

    @staticmethod
    def _tint(s: dict) -> Color:
        return tint(COLORS[str(s.get("color", "black"))], 0.2)

    def _streamline(self, s: dict, start) -> list[tuple[float, float]]:
        """Follow the flow from a start until it leaves the picture, meets the body or stops."""
        x1, y1 = self.x0 + self.w / self.sx, self.y0 + self.h / self.sy
        step = 2.0

        def slope(p):
            if not (self.x0 <= p[0] <= x1 and self.y0 <= p[1] <= y1) or not s["where"](*p):
                return None
            u, v = s["u"](*p), s["v"](*p)
            if u is None or v is None:
                return None
            speed = math.hypot(u * self.sx, v * self.sy)
            return (u * step / speed, v * step / speed) if speed > 1e-9 else None

        pts = [start]
        for _ in range(900):
            p = pts[-1]
            if (k1 := slope(p)) is None or (k2 := slope((p[0] + k1[0] / 2, p[1] + k1[1] / 2))) is None:
                break
            pts.append((p[0] + k2[0], p[1] + k2[1]))
            if len(pts) > 20 and math.dist(self._at(pts[-1]), self._at(start)) < step * 0.8:
                pts.append(start)  # a closed loop
                break
        return [self._at(p) for p in pts]

    def _arrows(self, s: dict) -> None:
        nx, ny = s["grid"]
        cw, ch = self.w / nx, self.h / ny
        found = []
        for i in range(nx):
            for j in range(ny):
                p = self.x0 + (i + 0.5) * cw / self.sx, self.y0 + (j + 0.5) * ch / self.sy
                u, v = s["u"](*p), s["v"](*p)
                if s["where"](*p) and u is not None and v is not None:
                    found.append((self._at(p), u * self.sx, v * self.sy))
        top = max((math.hypot(u, v) for _, u, v in found), default=0)
        if top <= 1e-12:
            raise DiagramError("the field is zero or has no real values")
        # The longest arrows that all stay inside their own cell, so lengths can be compared.
        full = min(top / max(abs(u) / cw, abs(v) / ch) for _, u, v in found if u or v) * 0.92
        self._pen(s, 1.4)
        for (x, y), u, v in found:
            size = math.hypot(u, v) / top * min(full, 60)
            if size < 2.5:
                continue
            a = math.atan2(v, u)
            dx, dy = size / 2 * math.cos(a), size / 2 * math.sin(a)
            self._path([(x - dx, y - dy), (x + dx, y + dy)])
            self._head((x + dx, y + dy), (x - dx, y - dy), min(6.5, size * 0.55))

    def _place(self, near, text: str, color: str, centred: bool, to) -> None:
        """Write a label close to a point, where it covers the least, with a pointer if it has one."""
        lines = [_Label(t.strip(), SIZE) for t in text.split("\n") if t.strip()]
        w, h = max(t.width for t in lines), sum(t.height for t in lines)
        spots = [(0.0, 0.0)] if centred else []
        for gap in (5, 11, 18, 27):
            for k in range(12):
                a = math.pi * (0.25 + k / 6)
                spots.append(((w / 2 + gap) * math.cos(a), (h / 2 + gap) * math.sin(a)))

        def cost(d):
            x, y = near[0] + d[0] - w / 2, near[1] + d[1] - h / 2
            box = x - 3, y - 3, x + w + 3, y + h + 3  # room for the thickness of a line
            over = sum(max(0, min(box[2], b[2]) - max(box[0], b[0])) * max(0, min(box[3], b[3]) - max(box[1], b[1])) for b in self.taken)
            ink = sum(box[0] < p[0] < box[2] and box[1] < p[1] < box[3] for p in self.ink)
            out = max(0, -box[0]) + max(0, box[2] - self.width) + max(0, -box[1]) + max(0, box[3] - self.height)
            return over * 4 + ink * 4 + out * 60 + math.hypot(*d) * 0.35

        d = min(spots, key=cost)
        x, y = near[0] + d[0] - w / 2, near[1] + d[1] - h / 2
        self.taken.append((x, y, x + w, y + h))
        self.canv.setFillColor(white)
        self.canv.rect(x - 1, y, w + 2, h, stroke=0, fill=1)
        top = y + h
        for t in lines:  # black, as coloured letters are hard to read on the tablet
            self.canv.setFillColor(COLORS["grey" if color == "grey" else "black"])
            t.draw(self.canv, x + (w - t.width) / 2, top - t.up)
            top -= t.height
        if to:
            edge = min(max(to[0], x), x + w), min(max(to[1], y), y + h)
            if math.dist(edge, to) > 8:
                self._pen({"color": color}, 1.0)
                self._path([edge, to])
                self._head(to, edge, 6)

    def _axes(self) -> None:
        self._pen({"color": "grey"}, 1.2)
        o = self.pad_l, self.pad_b
        for end in ((o[0] + self.w + 12, o[1]), (o[0], o[1] + self.h + 12)):
            self._path([o, end])
            self._head(end, o, 7)
        for key, k in (("xticks", 0), ("yticks", 1)):
            for v in (self.axes.get(key) or [])[:9]:
                v = _num(v, f'"{key}"')
                x, y = self._at((v, self.y0) if k == 0 else (self.x0, v))
                if not (o[0] - 1 <= x <= o[0] + self.w + 1 and o[1] - 1 <= y <= o[1] + self.h + 1):
                    continue
                t = f"{v:g}".replace("-", "−")
                mark = _Label(t, 9.5)
                w = mark.width
                self.canv.line(x, y, x - 4 * k, y - 4 * (1 - k))
                tx, ty = (x - w / 2, y - 14) if k == 0 else (x - w - 6, y - 3.5)
                mark.draw(self.canv, tx, ty)
                self.taken.append((tx, ty - 2, tx + w, ty + 9))

    def draw(self) -> None:
        c, labels = self.canv, []
        self.ink, self.taken = [], []
        c.saveState()
        c.setLineCap(1)
        c.setLineJoin(1)
        if self.axes:
            self._axes()
        c.saveState()
        clip = c.beginPath()
        clip.rect(self.pad_l - 9, self.pad_b - 9, self.w + 18, self.h + 18)
        c.clipPath(clip, stroke=0, fill=0)
        for s in sorted(self.shapes, key=lambda s: not s.get("fill")):
            kind, label, col = s["kind"], str(s.get("label") or ""), str(s.get("color", "black"))
            spot = None
            if kind in ("line", "curve"):
                for run in s["runs"]:
                    pts = [self._at(p) for p in run]
                    self._stroke(pts, s, self._tint(s) if s.get("fill") else None)
                spot = pts[-1] if s.get("arrow") in ("end", "both") and len(pts) == 2 else pts[len(pts) // 2]
                if len(pts) == 2 and s.get("arrow") != "end":
                    spot = (pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2
            elif kind == "circle":
                (x, y), r = self._at(s["at"]), s["r"] * self.sx
                self._stroke([(x + r * math.cos(a / 36 * math.pi), y + s["r"] * self.sy * math.sin(a / 36 * math.pi)) for a in range(73)],
                             s, self._tint(s) if s.get("fill") else None)
                spot = x, y
            elif kind == "field":
                self._arrows(s)
            elif kind == "flow":
                for start in s["starts"]:
                    pts = self._streamline(s, start)
                    if len(pts) > 6:
                        self._pen(s)
                        self._path(pts)
                        m = len(pts) // 2
                        self._head(pts[m], self._back(pts[:m + 1]))
            elif kind == "box":
                (x, y), (w, h) = self._at(s["at"]), (s["size"][0] * self.sx, s["size"][1] * self.sy)
                self._pen(s)
                self._path([(x - w / 2, y - h / 2), (x + w / 2, y - h / 2), (x + w / 2, y + h / 2), (x - w / 2, y + h / 2),
                            (x - w / 2, y - h / 2)], white)
                self._fit(x, y, w, h, str(s.get("text") or ""))
            if label and spot:
                inside = kind == "circle" or bool(s.get("fill"))
                if kind == "line" and inside:
                    spot = tuple(sum(p[k] for p in set(pts)) / len(set(pts)) for k in (0, 1))
                labels.append((spot, label, col, inside, None))
            if kind == "text":
                labels.append((self._at(s["at"]), str(s["text"]), col, True, self._at(s["to"]) if s.get("to") else None))
        c.restoreState()
        if self.axes:
            x, y = self.pad_l + self.w + 12, self.pad_b
            for text, near in ((self.axes.get("x"), (x, y)), (self.axes.get("y"), (self.pad_l, y + self.h + 12))):
                if text:
                    labels.insert(0, (near, str(text), "grey", False, None))
        for lab in labels:
            self._place(*lab)
        c.restoreState()

    def _fit(self, x, y, w, h, text: str) -> None:
        """Text inside a box, wrapped, and smaller if it has to be."""
        for size in (12.0, 11.0, 10.0, 9.0, MIN_SIZE):
            lines = [""]
            for word in re.split(r" (?=(?:[^$]*\$[^$]*\$)*[^$]*$)", text.replace("\n", " \n ")):  # not inside maths
                if word == "\n" or (lines[-1] and _Label(f"{lines[-1]} {word}", size).width > w - 8):
                    lines.append("" if word == "\n" else word)
                else:
                    lines[-1] = f"{lines[-1]} {word}".strip()
            done = [_Label(t, size) for t in lines]
            if sum(t.height for t in done) <= h - 4 and max(t.width for t in done) <= w - 6:
                break
        else:
            raise DiagramError(f"{text[:40]!r} does not fit in its box; make the box bigger or the text shorter")
        top = y + sum(t.height for t in done) / 2
        for t in done:
            t.draw(self.canv, x - t.width / 2, top - t.up)
            top -= t.height
        self.taken.append((x - w / 2, y - h / 2, x + w / 2, y + h / 2))


def picture(spec: dict, width: float) -> bytes:
    """One diagram as a PNG. Raises DiagramError if it cannot be drawn."""
    d = Diagram(spec, width)
    c = Canvas("", pagesize=(d.width, d.height))
    d.drawOn(c, 0, 0)
    with pymupdf.open(stream=c.getpdfdata(), filetype="pdf") as doc:
        return doc[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).tobytes("png")
