"""AI marking of handwritten flashcard answers, with a log of mistakes.

Only question pages with writing on them are sent to the AI. The owner's own mark on a card always counts;
the AI's grade is used only for a card that was answered in writing but has no box marked.
"""

from __future__ import annotations

import io
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops

from . import ai
from . import layout as L
from .deck import Card, write_atomic
from .marks import INK_DELTA, find_page, page_tag

BATCH = 8            # answers per request
ZOOM = 2.0
WRITING = 0.00015    # share of the page that must be ink: about one written character, more than a stray dot
GRADES = {"correct": "good", "partly": "hard", "wrong": "again", "unreadable": None}

SYSTEM = """You mark a student's handwritten flashcard answers. Each picture shows one card: the printed question, then what the student wrote.

Compare the writing with the model answer you are given for that card. Mark the meaning, not the wording, spelling or neatness, and accept a correct answer that is put differently. Do not mark down for leaving out detail the question does not ask for.

Verdicts:
- "correct": every key point the question asks for is there
- "partly": the main idea is there, but a key point is missing or wrong
- "wrong": the main idea is missing or wrong
- "unreadable": the writing cannot be read well enough to judge; do not guess

Reply with one JSON object and nothing else, with one entry for every picture:
{"answers": [{"picture": 1, "read": "what the student wrote", "verdict": "correct", "missing": ["key point that is missing or wrong"], "feedback": "one short sentence to the student"}]}

Write maths in plain Unicode, not LaTeX, and use no Markdown. Leave "missing" empty for a correct answer."""


@dataclass
class Verdict:
    card_id: str
    verdict: str
    read: str
    missing: list[str]
    feedback: str

    @property
    def grade(self) -> str | None:
        return GRADES[self.verdict]


def _picture(page: pymupdf.Page) -> Image.Image:
    """The page between the buttons at the top and the footer."""
    r = page.rect
    clip = pymupdf.Rect(r.x0, r.y0 + r.height * L.TOP_BAND / L.PAGE_H, r.x1, r.y1 - r.height * 24 / L.PAGE_H)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM), clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _has_writing(marked: Image.Image, blank: Image.Image) -> bool:
    if marked.size != blank.size:
        blank = blank.resize(marked.size)
    changed = ImageChops.difference(marked, blank).split()
    strongest = ImageChops.lighter(ImageChops.lighter(changed[0], changed[1]), changed[2])
    return sum(strongest.histogram()[INK_DELTA:]) / (marked.width * marked.height) >= WRITING


def written_answers(marked_pdf: Path, manifest: Path) -> dict[str, bytes]:
    """PNG of each question page that has been written on, by card id."""
    man = json.loads(manifest.read_text(encoding="utf-8"))
    out = {}
    with pymupdf.open(marked_pdf) as doc, pymupdf.open(manifest.with_name(manifest.name.removesuffix(".manifest.json") + ".pdf")) as blank:
        for entry in man["cards"]:
            tag = page_tag(man["review_id"], entry["card_id"], "Q")
            pno, original = find_page(doc, entry["q_page"], tag), find_page(blank, entry["q_page"], tag)
            if pno is None or original is None:
                continue
            picture = _picture(doc[pno])
            if _has_writing(picture, _picture(blank[original])):
                buf = io.BytesIO()
                picture.save(buf, "PNG")
                out[entry["card_id"]] = buf.getvalue()
    return out


def _line(x: object) -> str:
    return " ".join(str(x or "").split())


def mark(provider: ai.Provider, answers: list[tuple[Card, bytes]]) -> list[Verdict]:
    out = []
    for i in range(0, len(answers), BATCH):
        batch = answers[i:i + BATCH]
        prompt = "\n\n".join(f"Picture {k}\nQuestion: {c.front}\nModel answer: {c.back}" for k, (c, _) in enumerate(batch, 1))
        got = ai.extract_json(provider.complete(SYSTEM, prompt, images=[png for _, png in batch])).get("answers")
        by_picture = {str(a.get("picture")): a for a in got if isinstance(a, dict)} if isinstance(got, list) else {}
        for k, (card, _) in enumerate(batch, 1):
            a = by_picture.get(str(k))
            if a is None or a.get("verdict") not in GRADES:
                raise ai.AIError(f"{provider.name} did not mark every answer")
            missing = a.get("missing") if isinstance(a.get("missing"), list) else []
            out.append(Verdict(card.id, a["verdict"], _line(a.get("read")), [_line(m) for m in missing if _line(m)],
                               _line(a.get("feedback"))))
    return out


def feedback_page(verdicts: list[Verdict], cards: dict[str, Card], own: dict[str, str]) -> str:
    """Markdown for the page sent back to the tablet. own holds the grades the student gave themselves."""
    count = {v: sum(x.verdict == v for x in verdicts) for v in GRADES}
    out = [", ".join(f"{n} {v}" for v, n in count.items() if n) + "."]
    order = list(GRADES)[::-1]
    for v in sorted(verdicts, key=lambda v: order.index(v.verdict)):
        out += [f"### {cards[v.card_id].front}", f"**{'Partly right' if v.verdict == 'partly' else v.verdict.capitalize()}.** {v.feedback}"]
        if v.read:
            out.append(f"You wrote: {v.read}")
        if v.verdict != "correct":
            out += [f"- {m}" for m in v.missing] + ["", f"Answer: {_line(cards[v.card_id].back)}"]
        if (mine := own.get(v.card_id)) and (v.verdict == "wrong") != (mine == "again") and v.grade:
            out.append(f"You marked this {mine.capitalize()}, and that is the grade saved.")
    return "\n\n".join(out)


class MistakeLog:
    """Every answer the AI marked, newest last. A card is an open mistake until its latest answer is correct."""

    def __init__(self, path: Path):
        self.path = path
        self.entries: list[dict] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def add(self, verdicts: list[Verdict], today: date) -> None:
        self.entries += [{"date": today.isoformat(), **asdict(v)} for v in verdicts if v.verdict != "unreadable"]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps(self.entries, indent=2, ensure_ascii=False))

    def open_mistakes(self) -> list[dict]:
        latest = {e["card_id"]: e for e in self.entries}
        return [e for e in latest.values() if e["verdict"] != "correct"]

    def page(self, cards: dict[str, Card]) -> str:
        out = []
        for e in self.open_mistakes():
            if card := cards.get(e["card_id"]):
                times = sum(x["card_id"] == e["card_id"] and x["verdict"] != "correct" for x in self.entries)
                out += [f"### {card.front}", f"Missed {times} time{'s' if times > 1 else ''}, last on {e['date']}."]
                out += [f"- {m}" for m in e["missing"]] + ["", f"Answer: {_line(card.back)}", "[space:3]"]
        return "\n\n".join(out)
