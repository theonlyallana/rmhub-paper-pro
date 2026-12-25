"""A short explainer for one of the owner's handwritten notes: key terms, main ideas, diagrams and equations.

Only the written pages of the chosen note are sent. The AI describes each figure, diagrams.py and equations.py
draw it, and the AI then sees the result once and can correct it. An equation is built up one part at a time,
each part with a number and a colour that it keeps in the equation, the words and the picture.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import CondPageBreak, Flowable, HRFlowable, KeepTogether, SimpleDocTemplate, Spacer, Table, TableStyle

from . import ai
from . import layout as L
from .diagrams import MAX_H, SPEC, Diagram, DiagramError, picture
from .equations import Equation, EquationError, part_tex
from .look import PARTS, RULE, tint
from .pages import WIDTH, PageImage, _flow, _inline, _styles, page_footer
from .text import MATHS, Para, plain

MAX_EQUATIONS = 2
MAX_DIAGRAMS = 5
PAGE_ROOM = L.PAGE_H - 2 * L.MARGIN - 14  # between the margins, less the frame's own padding
MIN_PICTURE = 120.0

SYSTEM = f"""You write a short explainer that a student reads next to their own handwritten note, on an e-ink tablet about 18 cm wide. The pictures show the written pages from top to bottom, with a small overlap where one page is cut into several pictures.

Explain what the note is about so that it makes sense: the idea behind it, the key terms, and the steps that are easy to copy down without understanding. Do not retell the note line by line and do not add topics it does not touch. If words are circled or have a question mark beside them, explain those first. Where the handwriting cannot be read, leave it out; never guess.

The picture carries the explanation and the words support it. Each section is one step: a question the student would ask, something they can see in a picture or an equation, and the insight it gives. Keep it short: the idea in at most 3 sentences, 4 to 8 key terms, and 2 to 4 sections with a body of at most 70 words. The body stands under the picture. Use plain language.

For each equation the note is really about, at most {MAX_EQUATIONS}, give the section an "equation" instead of a "diagram". It is typeset large, and each part gets a colour and a number that come back wherever that part does. Then the equation and its picture are built up one part at a time, like the frames of a video:
{{"tex": "\\\\part{{1}}{{m\\\\vec{{a}}}} = \\\\part{{2}}{{-k\\\\vec{{x}}}} + \\\\part{{3}}{{m\\\\vec{{g}}}}",
 "parts": [{{"name": "2 to 5 words", "meaning": "what it says and what it points to in the picture, 1 or 2 sentences, with a rule of thumb if there is one", "note": "where it is in the student's note, or empty", "diagram": null}}],
 "diagram": {{...}}, "read": "{{1:Mass times acceleration}} equals {{2:the pull of the spring}} plus {{3:the pull of gravity}}.", "example": "..."}}
- "tex" is one line of LaTeX, or a list of lines if it is long. Wrap each part in \\\\part{{number}}{{...}}, numbered from 1 from left to right, at most 6 parts, none inside another. Keep a sign or an operator that belongs to a term inside its part. Do not split a fraction.
- "parts" describes them in that order.
- "diagram" is one picture of the whole situation, not much taller than half its width. Give each thing in it that shows a part of the equation "part": number, so that every part can be seen, those on the left side too: an acceleration, for example, is an arrow beside the object. If a part needs a picture of its own, give it in that part's "diagram", with the same "part" number in it.
- "read" is the whole equation as one plain English sentence, with each phrase marked by its part's number.
- "example" works the equation through once with simple, realistic numbers and units, in at most 60 words. Say that the numbers are chosen for the example. Check the arithmetic. Leave it empty if numbers would not help.

Other sections may have a "diagram", wherever a picture explains more than words, and none where it would only decorate. Each shows one idea, has few labels, and is physically and mathematically correct: directions, signs, proportions and shapes of curves matter. Prefer a computed curve, field or flow over a rough sketch.

{SPEC}

List real mistakes in the note in "check": wrong signs, wrong symbols, wrong statements, or a condition that is missing and matters. Say where it is, what the note says and what is right. Say "looks like" if it could be the handwriting. Leave the list empty if there are none.

Text may use **bold**, bullet and numbered lists and pipe tables of up to 3 columns; no headings. {MATHS}
Reply with one JSON object and nothing else:
{{"idea": "...", "terms": [{{"term": "...", "meaning": "one or two sentences"}}], "sections": [{{"heading": "...", "body": "...", "equation": {{...}} or null, "diagram": {{...}} or null}}], "check": ["..."]}}"""

REVIEW = f"""You check the figures of a student's explainer before they are printed: diagrams, and equations built up part by part. The pictures show how each one came out. Look for anything wrong or hard to read: wrong directions, signs or shapes, a wrong or badly typeset equation, wrong arithmetic in an example, a part number on the wrong thing, a part with nothing to see, arrows that do not match the words or that lie on top of an edge, labels on the wrong thing or on top of something, missing labels, empty or cramped drawings. Do not change what is already right.

{SPEC}

{MATHS}
Reply with one JSON object and nothing else, holding only the figures that need a change, each complete, in the form you were given, and by its number:
{{"fixes": [{{"number": 1, "why": "...", "figure": {{...}}}}]}}
If a figure cannot be made right, give null as its figure. If all are right, reply {{"fixes": []}}."""


@dataclass
class Section:
    heading: str
    body: str
    diagram: dict | None = None
    equation: dict | None = None


@dataclass
class Explainer:
    title: str
    idea: str
    terms: list[tuple[str, str]]
    sections: list[Section]
    check: list[str]
    dropped: list[str] = field(default_factory=list)  # figures that could not be drawn, and why

    def figures(self) -> list[tuple[Section, str]]:
        return [(s, k) for s in self.sections for k in ("equation", "diagram") if getattr(s, k)]


def _text(v) -> str:
    return str(v).strip() if isinstance(v, (str, int, float)) else ""


# --- an equation, part by part ----------------------------------------------

def _number(n: int) -> str:
    return f'<font backColor="{tint(PARTS[n - 1]).hexval().replace("0x", "#")}">{chr(0x2775 + n)}</font>'


def _shows(diagram: object, n: int) -> bool:
    return isinstance(diagram, dict) and any(isinstance(i, dict) and i.get("part") == n for i in diagram.get("items") or [])


def _phrases(text: str) -> str:
    """The sentence that reads the equation, each phrase on the colour of its part."""
    out, last = "", 0
    for m in re.finditer(r"\{([1-6]):((?:[^{}$]|\$[^$]*\$)+)\}", text):
        shade = tint(PARTS[int(m[1]) - 1]).hexval().replace("0x", "#")
        out += _inline(text[last:m.start()]) + f' <font backColor="{shade}">{chr(0x2775 + int(m[1]))} {_inline(m[2])}</font> '
        last = m.end()
    return re.sub(r" +([.,;])", r"\1", out + _inline(text[last:]))


def equation_blocks(spec: dict, above: float = 0.0, below: float = 0.0) -> list[list[Flowable]]:
    """The equation with its picture, one block for each part, and the example. A block stays on one page.
    above is the height of what stands above the first block; its picture shrinks until the block fits.
    below is the height of the words after it, which join it on the page if the picture stays large enough."""
    st, small = _styles(), 218.0
    tex, parts, shared = spec.get("tex"), spec.get("parts"), spec.get("diagram")
    whole = Equation(tex, WIDTH)
    if not isinstance(parts, list) or not all(isinstance(p, dict) and _text(p.get("name")) for p in parts):
        raise EquationError('"parts" needs a name for each part')
    if whole.parts != list(range(1, len(parts) + 1)) or len(parts) > len(PARTS):
        raise EquationError(f'"tex" marks the parts {whole.parts}, but "parts" describes {len(parts)}')
    lines = tex if isinstance(tex, list) else [tex]  # a part is shown with its own line only, to keep three on a page
    first = [whole]
    read = [Para(_phrases(_text(spec["read"])), st["p"])] if _text(spec.get("read")) else []
    if isinstance(shared, dict):
        missing = [n for n in whole.parts if not _shows(shared, n)]
        if missing and len(missing) < len(parts):
            names = " and ".join(chr(0x2775 + n) for n in missing)
            read.insert(0, Para(f"{names} {'is' if len(missing) == 1 else 'are'} not in this picture. See the next steps.", st["cell"]))
            read.insert(1, Spacer(1, 6))
        pic = _drawing(shared)
        full = _height([f for f in pic if isinstance(f, Diagram)])
        room = full + PAGE_ROOM - above - _height(first + pic + read)
        if room - below >= 0.65 * full:
            room -= below
        first += _drawing(shared, max(MIN_PICTURE, room)) if room < full else pic
    first += read
    blocks = [first]
    for n, p in enumerate(parts, 1):
        words = [Para(f"<b>{_number(n)} {_inline(_text(p['name']))}</b>", st["p"]), Para(_inline(_text(p.get("meaning"))), st["p"])]
        if _text(p.get("note")):
            words.append(Para("<b>In your note:</b> " + _inline(_text(p["note"])), st["cell"]))
        own = p.get("diagram") if isinstance(p.get("diagram"), dict) else None
        block: list[Flowable] = [HRFlowable(width="100%", color=RULE, spaceBefore=4, spaceAfter=2), Equation(next(t for t in lines if part_tex(t, n)), WIDTH, size=20, focus=n)]
        if own or _shows(shared, n):
            pic = Diagram(own or shared, small, upto=n, max_h=150)
            block.append(Table([[pic, words]], colWidths=[small + 6, WIDTH - small - 6], style=TableStyle(
                [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                 ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])))
        else:
            block += words
        blocks.append(block)
    if _text(spec.get("example")):
        blocks.append([Para("With numbers", st["h3"]), *_flow(_text(spec["example"]))])
    return blocks


def _height(flow: list[Flowable]) -> float:
    return sum(f.wrap(WIDTH, 10000)[1] + f.getSpaceBefore() + f.getSpaceAfter() for f in flow)


def _drawing(d: dict, max_h: float = MAX_H) -> list[Flowable]:
    st = _styles()
    title, caption = _text(d.get("title")), _text(d.get("caption"))
    return ([Para(f"<b>{_inline(title)}</b>", st["cell"])] if title else []) + [Diagram(d, WIDTH, max_h=max_h)] \
        + ([Para(_inline(caption), st["cell"]), Spacer(1, 8)] if caption else [])


def _picture(figure: dict, kind: str) -> bytes:
    """A figure as it will be printed. Raises DiagramError or EquationError if it can't be."""
    if kind == "diagram":
        return picture(figure, WIDTH)
    flow = [f for block in equation_blocks(figure) for f in block]
    heights = [f.wrap(WIDTH, 10000)[1] + 8 for f in flow]
    c = Canvas("", pagesize=(WIDTH + 12, sum(heights) + 12))
    y = sum(heights) + 6
    for f, h in zip(flow, heights):
        y -= h
        f.drawOn(c, 6, y + 4)
    with pymupdf.open(stream=c.getpdfdata(), filetype="pdf") as doc:
        return doc[0].get_pixmap(matrix=pymupdf.Matrix(1.8, 1.8), alpha=False).tobytes("png")


def _problem(figure: dict, kind: str) -> str | None:
    try:
        _picture(figure, kind)
    except (DiagramError, EquationError) as e:
        return str(e)
    return None


# --- asking -------------------------------------------------------------------

def write(provider: ai.Provider, title: str, pages: list[PageImage]) -> Explainer:
    prompt = f'Explain this note, called "{title}".'
    data = ai.extract_json(provider.complete(SYSTEM, prompt, images=[t for p in pages for t in p.tiles]))
    rows = lambda key: [r for r in data.get(key) or [] if isinstance(r, dict)] if isinstance(data.get(key), list) else []
    ex = Explainer(title, _text(data.get("idea")),
                   [(_text(t.get("term")), _text(t.get("meaning"))) for t in rows("terms") if _text(t.get("term"))][:10],
                   [Section(_text(s.get("heading")), _text(s.get("body")), *(s[k] if isinstance(s.get(k), dict) else None for k in ("diagram", "equation")))
                    for s in rows("sections") if _text(s.get("body")) or s.get("diagram") or s.get("equation")][:6],
                   [" ".join(_text(c).split()) for c in data.get("check") or [] if _text(c)] if isinstance(data.get("check"), list) else [])
    if not ex.sections and not ex.terms:
        raise ai.AIError("the AI returned an empty explainer")
    for kind, most in (("equation", MAX_EQUATIONS), ("diagram", MAX_DIAGRAMS)):
        for s in [s for s in ex.sections if getattr(s, kind)][most:]:
            setattr(s, kind, None)
    return ex


def check_figures(provider: ai.Provider, ex: Explainer) -> int:
    """Show the AI its figures as printed and take its corrections. Returns how many changed."""
    figures = ex.figures()
    if not figures:
        return 0
    images, lines, faults = [], [], {}
    for n, (s, kind) in enumerate(figures, 1):
        spec = getattr(s, kind)
        faults[n] = _problem(spec, kind)
        if faults[n]:
            seen = f"could not be drawn: {faults[n]}"
        else:
            images.append(_picture(spec, kind))
            seen = f"is picture {len(images)}"
        lines.append(f'Figure {n} ({kind}) {seen}\nSection "{s.heading}": {s.body}\nDescription: {json.dumps(spec, ensure_ascii=False)}')
    changed = 0
    try:
        data = ai.extract_json(provider.complete(REVIEW, f'Explainer for "{ex.title}".\n\n' + "\n\n".join(lines), images=images))
        fixes = data.get("fixes") if isinstance(data.get("fixes"), list) else []
    except ai.AIError:
        fixes = []  # the explainer is still worth having; anything that can't be drawn is left out below
    for f in fixes:
        n = f.get("number") if isinstance(f, dict) else None
        if n not in faults or "figure" not in f:
            continue
        (s, kind), new = figures[n - 1], f["figure"]
        if new is None:
            ex.dropped.append(f"{s.heading}: {_text(f.get('why')) or 'not right'}")
            setattr(s, kind, None)
            faults[n] = None
            changed += 1
        elif isinstance(new, dict) and not _problem(new, kind):
            setattr(s, kind, new)
            faults[n] = None
            changed += 1
    for n, why in faults.items():
        if why:
            s, kind = figures[n - 1]
            ex.dropped.append(f"{s.heading}: {why}")
            setattr(s, kind, None)
    return changed


def render(ex: Explainer, out: Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp, st = out.with_name(out.name + ".part"), _styles()
    flow = [Para(_inline(ex.title), st["h1"])]
    if ex.idea:
        flow += _flow(ex.idea)
    if ex.check:
        head, *rest = _flow("\n".join(f"- {c}" for c in ex.check))
        flow += [KeepTogether([Para("Check in your note", st["h2"]), head]), *rest]
    if ex.terms:
        head, *rest = [Para(f"<b>{_inline(t)}</b>: {_inline(m)}", st["p"]) for t, m in ex.terms]
        flow += [KeepTogether([Para("Key terms", st["h2"]), head]), *rest]
    for s in ex.sections:
        body = _flow(s.body)
        top = [Para(_inline(s.heading), st["h2"])] if s.heading else []
        if s.equation:
            blocks = equation_blocks(s.equation, _height(top), _height(body))
            flow += [CondPageBreak(L.PAGE_H * 0.55), KeepTogether(top + blocks[0]), *body, *map(KeepTogether, blocks[1:])]
        elif s.diagram:
            pic = _drawing(s.diagram)
            flow += [KeepTogether(top + pic + body[:1]), *body[1:]]
        else:
            flow += [KeepTogether(top + body[:1]), *body[1:]]
    try:
        SimpleDocTemplate(str(tmp), pagesize=(L.PAGE_W, L.PAGE_H), title=plain(ex.title), author="rmhub", leftMargin=L.MARGIN - 6,
                          rightMargin=L.MARGIN - 6, topMargin=L.MARGIN, bottomMargin=L.MARGIN,
                          ).build(flow, onFirstPage=page_footer(ex.title), onLaterPages=page_footer(ex.title))
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
