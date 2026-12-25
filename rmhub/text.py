"""Text with maths in it: $...$ inside a sentence and $$...$$ for an equation that should stand out."""

from __future__ import annotations

import base64
import re
from xml.sax.saxutils import escape

from reportlab.lib.colors import black
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph

from .equations import EquationError, Formula, as_characters, typeset

# Goes into every request whose answer is printed. JSON needs each backslash doubled, which is easy to forget.
MATHS = r"""Write all maths in LaTeX, as it will be typeset: $\\lambda_n$ inside a sentence, and any equation that matters alone on its own line between double dollars, such as $$\\frac{\\partial f}{\\partial t} = 0$$. Use real fractions with \\frac, \\partial, sub- and superscripts, \\vec{v} or \\mathbf{v} for vectors, and pmatrix for matrices. Put even a single symbol between dollars. Use only standard maths commands, no packages, no \\begin{align} and no \\tag. The reply is JSON, so write every backslash twice."""

_MATHS = re.compile(r"\$\$(?P<shown>[^$]+)\$\$|(?<![\\$\w])\$(?=\S)(?P<inline>[^$\n]{1,600}?)(?<=\S)\$(?!\d)")
_PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAG7buVgAAAABJRU5ErkJggg=="
_SCALE = 1.16      # the maths font is smaller than the body font at the same size
_FRACTION = 0.98   # fractions inside a sentence are set full size, as TeX's small ones are too small on the tablet
_LONG = 190.0      # points at 14 pt; a longer formula may break before = + and −


def formula(tex: str, size: float, shown: bool = False, color=black) -> Formula:
    big = shown or "frac" in tex
    return Formula(tex, size * (_FRACTION if big and not shown else _SCALE), not big, color)


def _breaks(tex: str) -> list[str]:
    """A long formula cut before each = + − that is not inside anything."""
    out, depth, last, i = [], 0, 0, 0
    while i < len(tex):
        if m := re.match(r"\\(left|right|begin|end)(?![A-Za-z])|\\(approx|le|ge|leq|geq|equiv|Rightarrow)(?![A-Za-z])|\\([A-Za-z]+|.)|[{}=+\-(\[)\]]", tex[i:]):
            t = m[0]
            if t in ("{", "(", "[", r"\begin", r"\left"):
                depth += 1
            elif t in ("}", ")", "]", r"\end", r"\right"):
                depth -= 1
            elif depth == 0 and (t in "=+-" or m[2]) and tex[last:i].strip() and not re.search(r"[=+\-(,]\s*$|\\(times|cdot|approx)\s*$", tex[last:i]):
                out.append(tex[last:i])
                last = i
            i += len(t)
            if t in (r"\left", r"\right"):  # the bracket belongs to it
                i += len(re.match(r"\s*(\\?[A-Za-z]+|\\?.)?", tex[i:])[0])
        else:
            i += 1
    return out + [tex[last:]]


def _tag(tex: str, shown: bool) -> str:
    code = base64.urlsafe_b64encode(tex.encode()).decode()
    return f'<img src="data:image/png;{"shown" if shown else "inline"}={code};base64,{_PIXEL}" width="1" height="1"/>'


def with_maths(text: str, convert=escape) -> str:
    """Paragraph markup. convert turns everything except the maths into markup; what can't be typeset stays as it is."""
    found: list[str] = []

    def take(m):
        shown, tex = m["inline"] is None, (m["shown"] or m["inline"]).strip()
        try:
            pieces = [tex]
            if formula(tex, 14, shown).width > _LONG and "\\part" not in tex:
                pieces = [p if i == 0 else "{}" + p for i, p in enumerate(_breaks(tex))]
                for p in pieces:
                    formula(p, 14, shown)
        except EquationError:
            return m[0]
        found.append(" ".join(_tag(p, shown) for p in pieces))
        return f"\x00{len(found) - 1}\x00"

    return re.sub("\x00(\\d+)\x00", lambda m: found[int(m[1])], convert(_MATHS.sub(take, text.replace("\x00", ""))))


_LOST = {"\f": "\\f", "\b": "\\b", "\t": "\\t", "\r": "\\r"}


def repair(value, tex: bool = False):
    """Undo what JSON does to LaTeX with single backslashes: "\\frac" arrives as a form feed and "rac"."""
    if isinstance(value, dict):
        return {k: repair(v, k == "tex") for k, v in value.items()}
    if isinstance(value, list):
        return [repair(v, tex) for v in value]
    if not isinstance(value, str):
        return value

    def fix(s: str) -> str:
        s = re.sub(r"\n(?=(?:u|abla|eq?|ot|i|ewline)(?![A-Za-z]))", r"\\n", s)
        return re.sub("[\f\b\t\r](?=[A-Za-z])", lambda m: _LOST[m[0]], s)
    return fix(value) if tex else re.sub(r"\$\$[^$]+\$\$|\$[^$]{1,600}?\$", lambda m: fix(m[0]), value)


def plain(text: str) -> str:
    """The same text for a terminal, a list or an editable notebook."""
    def take(m):
        try:
            return as_characters(m["shown"] or m["inline"])
        except EquationError:
            return m[0]
    return _MATHS.sub(take, text)


def pieces(text: str) -> list[tuple[bool, str]]:
    """A label cut into (is maths, text). Raises EquationError for maths that can't be typeset."""
    out, last = [], 0
    for m in _MATHS.finditer(text):
        tex = (m["shown"] or m["inline"]).strip()
        typeset(tex, True)
        out += [(False, text[last:m.start()]), (True, tex)]
        last = m.end()
    return [p for p in out + [(False, text[last:])] if p[1]]


KEEP_WHOLE = 240.0  # points, about 12 lines and a third of a page


class Para(Paragraph):
    """A paragraph whose maths, marked by with_maths, is drawn as shapes on the line of the text."""

    def __init__(self, text, style=None, *args, **kw):
        super().__init__(text, style, *args, **kw)
        for f in self.frags:
            d = getattr(f, "cbDefn", None)
            if d is not None and isinstance(getattr(d, "src", None), str) and (m := re.match(r"data:image/png;(shown|inline)=([^;]+);", d.src)):
                d.image = formula(base64.urlsafe_b64decode(m[2]).decode(), f.fontSize, m[1] == "shown", f.textColor)
                d.src = None
        lines = "min" if self._formulas() else ""  # "min" makes them as tall as wrap() says; half of a split paragraph may have no maths
        if getattr(self.style, "autoLeading", "") != lines:
            self.style = ParagraphStyle(self.style.name, parent=self.style, autoLeading=lines)

    def _formulas(self):
        """The formulas in this paragraph. reportlab groups the pieces of a word into lists once it has wrapped them."""
        out, todo = [], list(self.frags)
        while todo:
            f = todo.pop()
            if isinstance(f, (list, tuple)):
                todo += f
            elif isinstance(getattr(getattr(f, "cbDefn", None), "image", None), Formula):
                out.append(f.cbDefn)
        return out

    def wrap(self, aw, ah):
        room = aw - self.style.leftIndent - self.style.rightIndent
        for d in self._formulas():
            k = min(1.0, room / d.image.width)
            d.width, d.height, d.valign = d.image.width * k, (d.image.up + d.image.down) * k, -d.image.down * k
        size = super().wrap(aw, ah)
        if not self._formulas():
            return size
        lead = self.style.leading
        for ln in self.blPara.lines:
            tall = [w.cbDefn for w in ln.words if isinstance(getattr(getattr(w, "cbDefn", None), "image", None), Formula)]
            ln.ascent = max([lead * 0.78] + [d.height + d.valign + 3 for d in tall])
            ln.descent = -max([lead * 0.22] + [3 - d.valign for d in tall])
        self.height = sum(ln.ascent - ln.descent for ln in self.blPara.lines)
        return self.width, self.height

    def split(self, aw, ah):
        """A short paragraph moves to the next page rather than being cut in two."""
        return [] if self.wrap(aw, ah)[1] < KEEP_WHOLE else super().split(aw, ah)

    def draw(self):
        c, plain_draw = self.canv, self.canv.drawImage

        def draw_image(image, x, y, width=None, height=None, **kw):
            if not isinstance(image, Formula):
                return plain_draw(image, x, y, width, height, **kw)
            k = width / image.width
            image.draw(c, x, y + image.down * k, k)

        c.saveState()
        if self._formulas():  # reportlab starts one font size below the top, even if the first line is taller
            c.translate(0, self.blPara.lines[0].fontSize - self.blPara.lines[0].ascent)
        c.drawImage = draw_image
        try:
            super().draw()
        finally:
            del c.drawImage
            c.restoreState()
