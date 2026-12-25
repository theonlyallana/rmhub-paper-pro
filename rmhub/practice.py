"""Worked-problem practice: fresh problems on paper, marked step by step, and a log of what went wrong.

A sheet has two pages per problem and never shows the solution. Its solutions stay on the PC until the
working is marked. Problems written to retry an old mistake carry its id, and solving one closes it.
"""

from __future__ import annotations

import io
import json
import os
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pymupdf
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from . import ai
from . import layout as L
from .deck import write_atomic
from .grading import _has_writing, _line
from .pages import INK_LEVEL, MIN_INK, PageImage
from .render import GREY, RULE, LayoutError, _fit, _footer, black, fonts

LEVELS = {"easy": "a first exercise on the idea", "medium": "a typical exam or homework question", "hard": "a demanding question that combines ideas"}
VERDICTS = {"correct": "Correct", "partly": "Partly right", "wrong": "Not right yet", "unreadable": "Could not be read"}
MAX_QUESTION = 600
MAX_OLD = 12          # old mistakes offered to the AI at once
MARK_AT_ONCE = 4      # problems per request

WRITE = """You write practice problems for a student who solves them by hand on paper, showing their working.

- Each problem needs several steps of working, not only recall. Give every value and assumption it needs. Make the problems different from each other, from easier to harder.
- Work every problem out yourself and check the result before you give it. The solution must be right.
- If pictures are attached, they are the student's own notes. Stay within what the notes cover, use their notation, and do not copy an example from them.
- If old mistakes are listed, write a fresh problem that tests the same point for each one that fits the topic, and put its id in "retries". Do not mention the mistake.

A question is under 500 characters. Plain text with maths in Unicode, no LaTeX and no Markdown. No diagrams: describe any set-up in words.
Reply with one JSON object and nothing else:
{"title": "2 to 5 words", "problems": [{"question": "...", "skill": "what it tests, in 2 to 6 words", "steps": ["one step of the solution"], "answer": "final result", "retries": null}]}"""

MARK = """You mark a student's handwritten working, step by step. For each problem you get the question, a prepared solution and pictures of the student's pages in order.

- Follow the student's own method. A different correct method is correct. Accept unsimplified results and small rounding differences.
- Check every line of the working, not only the result. Find the first line that is wrong. Later lines that follow correctly from it are "follows", not new mistakes.
- Do not guess at writing you cannot read; say which part it is.
- The prepared solution can be wrong. If it is, mark against the right maths and explain in "solution_error"; otherwise leave that empty.

Verdicts: "correct" (method and result right), "partly" (right method, with a slip or an unfinished end), "wrong" (the method or the main idea is wrong), "unreadable".

Plain text with maths in Unicode, no LaTeX and no Markdown. Speak to the student as "you".
Reply with one JSON object and nothing else, with one entry for every problem:
{"problems": [{"problem": 1, "verdict": "partly", "steps": [{"wrote": "the student's step", "mark": "right", "note": ""}], "first_error": "the first wrong line and why it is wrong", "lesson": "the point to remember, in one sentence", "feedback": "one or two short sentences", "solution_error": ""}]}
"mark" is "right", "wrong", "follows" or "unclear". Leave "first_error" and "lesson" empty for a correct answer."""


@dataclass
class Problem:
    question: str
    skill: str
    steps: list[str]
    answer: str
    retries: str | None = None   # id of the old mistake it tests again
    verdict: str | None = None   # None until it has been marked


@dataclass
class Sheet:
    id: str
    title: str                   # also its name on the tablet
    topic: str
    problems: list[Problem]

    @property
    def waiting(self) -> list[int]:
        return [k for k, p in enumerate(self.problems) if p.verdict is None]

    def save(self, folder: Path) -> None:
        write_atomic(folder / f"{self.id}.json", json.dumps(
            {**vars(self), "problems": [vars(p) for p in self.problems]}, indent=2, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path) -> "Sheet":
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(**{**d, "problems": [Problem(**p) for p in d["problems"]]})


def sheets(folder: Path) -> list[Sheet]:
    return [Sheet.load(p) for p in sorted(folder.glob("*.json"))]


# --- mistakes -----------------------------------------------------------

class Log:
    """What went wrong in practice. A mistake stays open until a problem that retries it is solved."""

    def __init__(self, path: Path):
        self.path = path
        self.entries: list[dict] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def open(self) -> list[dict]:
        return [e for e in self.entries if not e.get("closed")]

    def record(self, topic: str, p: Problem, result: dict, today: date) -> None:
        old = next((e for e in self.entries if e["id"] == p.retries), None)
        if p.verdict == "correct":
            if old:
                old["closed"] = today.isoformat()
        elif p.verdict in ("partly", "wrong"):
            new = {"date": today.isoformat(), "topic": topic, "skill": p.skill, "question": p.question, "answer": p.answer,
                   "went_wrong": result["first_error"], "lesson": result["lesson"]}
            if old:
                old.update(new, times=old["times"] + 1, closed=None)
            else:
                self.entries.append({"id": f"m{uuid.uuid4().hex[:6]}", "times": 1, "closed": None, **new})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps(self.entries, indent=2, ensure_ascii=False))

    def page(self) -> str:
        out, by_topic = [], {}
        for e in self.open():
            by_topic.setdefault(e["topic"], []).append(e)
        for topic, entries in by_topic.items():
            out.append(f"## {topic}")
            for e in entries:
                out += [f"### {e['skill'] or 'Problem'}", e["question"], f"**What went wrong:** {e['went_wrong'] or 'see the marked sheet'}"]
                if e["lesson"]:
                    out.append(f"**Remember:** {e['lesson']}")
                out.append(f"Missed {e['times']} time{'s' if e['times'] > 1 else ''}, last on {e['date']}. Result: {e['answer']}")
        return "\n\n".join(out)


# --- writing a sheet ----------------------------------------------------

def _strings(x: object) -> list[str]:
    return [s for s in map(_line, x) if s] if isinstance(x, list) else []


def write_problems(provider: ai.Provider, topic: str, n: int, level: str, notes: list[PageImage], old: list[dict],
                   earlier: list[str]) -> tuple[str, list[Problem]]:
    prompt = f"Write {n} problems on: {topic}\nLevel: {level}, {LEVELS[level]}."
    if notes:
        prompt += f"\nThe pictures are the student's notes on this, {len(notes)} pages in order."
    if old:
        prompt += "\n\nOld mistakes:\n" + "\n".join(
            f"- id {e['id']} ({e['topic']}, {e['skill']}): {e['question']} | went wrong: {e['went_wrong']}" for e in old[:MAX_OLD])
    if earlier:
        prompt += "\n\nThe student has already done these. Do not repeat them:\n" + "\n".join(f"- {q}" for q in earlier[-20:])
    data = ai.extract_json(provider.complete(WRITE, prompt, images=[t for p in notes for t in p.tiles] or None))
    ids, out = {e["id"] for e in old}, []
    for p in data.get("problems") if isinstance(data.get("problems"), list) else []:
        if not isinstance(p, dict):
            continue
        question, answer, steps = str(p.get("question") or "").strip(), _line(p.get("answer")), _strings(p.get("steps"))
        if question and answer and steps and len(question) <= MAX_QUESTION:
            out.append(Problem(question, _line(p.get("skill")), steps, answer, p.get("retries") if p.get("retries") in ids else None))
    if not out:
        raise ai.AIError(f"{provider.name} returned no usable problems")
    return _line(data.get("title"))[:60] or topic[:60], out[:n]


def _tag(sheet_id: str, k: int, page: int) -> str:
    return f"rmhub {sheet_id} · problem {k + 1} · page {page}"


def render(sheet: Sheet, out: Path) -> Path:
    """Two pages per problem: the question with room to work, then a full page of room."""
    reg, bold = fonts()
    width, bottom = L.PAGE_W - 2 * L.MARGIN, L.MARGIN + 8
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    c = Canvas(str(tmp), pagesize=(L.PAGE_W, L.PAGE_H))
    c.setTitle(sheet.title)
    c.setAuthor("rmhub")

    def squares(top: float) -> None:
        c.setStrokeColor(RULE)
        c.setLineWidth(0.4)
        size = width / 26
        rows = int((top - bottom) // size)
        for i in range(27):
            c.line(L.MARGIN + i * size, bottom, L.MARGIN + i * size, bottom + rows * size)
        for i in range(rows + 1):
            c.line(L.MARGIN, bottom + i * size, L.MARGIN + width, bottom + i * size)
        c.setStrokeColor(black)

    try:
        for k, p in enumerate(sheet.problems):
            for page in (1, 2):
                top = L.PAGE_H - L.MARGIN
                c.setFont(bold, 14)
                c.drawString(L.MARGIN, top - 12, f"Problem {k + 1} of {len(sheet.problems)}" + (", more working" if page == 2 else ""))
                top -= 26
                if page == 1:
                    q, _ = _fit(p.question, width, 330, 18)
                    _, h = q.wrap(width, 330)
                    q.drawOn(c, L.MARGIN, top - h)
                    top -= h + 24
                    c.setFont(reg, 10)
                    c.setFillColor(GREY)
                    c.drawString(L.MARGIN, top, "Show every step. There is another page for this problem.")
                    c.setFillColor(black)
                    top -= 8
                squares(top)
                _footer(c, _tag(sheet.id, k, page))
                c.showPage()
        c.save()
        os.replace(tmp, out)
    except LayoutError as e:
        raise ai.AIError(f"a problem was too long for the page; try again ({e})") from e
    finally:
        tmp.unlink(missing_ok=True)
    return out


# --- marking ------------------------------------------------------------

def _picture(page: pymupdf.Page) -> Image.Image:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _png(picture: Image.Image) -> bytes:
    buf = io.BytesIO()
    picture.save(buf, "PNG")
    return buf.getvalue()


def working(marked: Path, blank: Path, sheet: Sheet) -> dict[int, list[bytes]]:
    """Pictures of the pages with writing, by problem. A page added on the tablet belongs to the problem before it."""
    found: dict[int, list[bytes]] = {}
    tags = {_tag(sheet.id, k, page): (k, page) for k in range(len(sheet.problems)) for page in (1, 2)}
    with pymupdf.open(marked) as doc, pymupdf.open(blank) as original:
        now = None
        for page in doc:
            text = page.get_text()
            here = next((v for t, v in tags.items() if t in text), None)
            if here:
                now = here[0]
                picture = _picture(page)
                written = _has_writing(picture, _picture(original[2 * here[0] + here[1] - 1]))
            elif now is None:
                continue
            else:
                small = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
                written = sum(v < INK_LEVEL for v in small.samples) >= MIN_INK
                picture = _picture(page) if written else None
            if written:
                found.setdefault(now, []).append(_png(picture))
    return found


def mark(provider: ai.Provider, sheet: Sheet, work: dict[int, list[bytes]]) -> dict[int, dict]:
    """Mark the working of these problems. Nothing is saved here, so a failure changes nothing."""
    out: dict[int, dict] = {}
    todo = sorted(work)
    for i in range(0, len(todo), MARK_AT_ONCE):
        batch, images, parts = todo[i:i + MARK_AT_ONCE], [], []
        for j, k in enumerate(batch, 1):
            p, first = sheet.problems[k], len(images) + 1
            images += work[k]
            where = f"picture {first}" if len(images) == first else f"pictures {first} to {len(images)}"
            parts.append(f"Problem {j}, {where}\nQuestion: {p.question}\nPrepared solution:\n"
                         + "\n".join(f"- {s}" for s in p.steps) + f"\nResult: {p.answer}")
        got = ai.extract_json(provider.complete(MARK, "\n\n".join(parts), images=images)).get("problems")
        by_number = {str(r.get("problem")): r for r in got if isinstance(r, dict)} if isinstance(got, list) else {}
        for j, k in enumerate(batch, 1):
            r = by_number.get(str(j))
            if r is None or r.get("verdict") not in VERDICTS:
                raise ai.AIError(f"{provider.name} did not mark every problem")
            steps = [s for s in r["steps"] if isinstance(s, dict)] if isinstance(r.get("steps"), list) else []
            out[k] = {"verdict": r["verdict"], "steps": [{f: _line(s.get(f)) for f in ("wrote", "mark", "note")} for s in steps],
                      **{f: _line(r.get(f)) for f in ("first_error", "lesson", "feedback", "solution_error")}}
    return out


_SIGN = {"right": "✓", "wrong": "✗", "follows": "→", "unclear": "?"}


def feedback(sheet: Sheet, results: dict[int, dict]) -> str:
    out = []
    for k, r in sorted(results.items()):
        p = sheet.problems[k]
        out += [f"## Problem {k + 1}: {VERDICTS[r['verdict']]}", p.question, r["feedback"]]
        if r["first_error"]:
            out.append(f"**Where it went wrong:** {r['first_error']}")
        if r["steps"]:
            out.append("**Your steps**")
            out.append("\n".join(f"- {_SIGN.get(s['mark'], '?')} {s['wrote']}" + (f" ({s['note']})" if s["note"] else "") for s in r["steps"]))
        if r["lesson"]:
            out.append(f"**Remember:** {r['lesson']}")
        if r["solution_error"]:
            out.append(f"**The prepared solution had a mistake:** {r['solution_error']}")
        elif r["verdict"] != "correct":
            out.append("**Worked solution**")
            out.append("\n".join(f"{n}. {s}" for n, s in enumerate(p.steps, 1)))
            out.append(f"Result: {p.answer}")
    if any(s["mark"] == "follows" for r in results.values() for s in r["steps"]):
        out.append("→ means the step follows correctly from an earlier mistake.")
    return "\n\n".join(filter(None, out))
