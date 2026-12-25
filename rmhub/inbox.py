"""AI Inbox: write a request on the tablet, get the answer back as pages.

Each written page of the notebook "AI Inbox" is one request. Only those pages are sent to the AI.
A page is answered once; it is answered again if its writing changes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import ai
from .backup import safe_name
from .deck import Deck, write_atomic
from .notebook import write_notebook
from .pages import PageImage, write_pdf, written_pages
from .usb import USBError, USBTablet

INBOX, OUTBOX = "AI Inbox", "AI Outbox"

SYSTEM = """You answer requests from the owner of an e-ink tablet. Your reply is typeset as a PDF page they read and write on.

If pictures are attached, they show one handwritten page, top to bottom, with a small overlap between pictures. Read it and do what it asks. If it holds notes but no request, return a clean typed version of the notes followed by a list of action items, if there are any. Where a word cannot be read, write [unclear]; do not guess.

Reply with one JSON object and nothing else:
{"title": "3 to 8 words", "request": "what was asked, in one sentence", "body": "the answer in Markdown", "cards": []}

If flashcards are asked for, put them in "cards" as {"front": "...", "back": "...", "tags": ["..."]} with one fact per card, front under 120 characters and back under 300, and leave "body" empty. Otherwise leave "cards" empty.

"body" may use only headings, paragraphs, **bold**, bullet and numbered lists, "- [ ]" checkboxes, pipe tables of up to 4 columns, and fenced code. Do not repeat the title. Write maths in plain Unicode, not LaTeX. For a worksheet, put [space:6] on its own line where six ruled lines are needed to write on, and [page] on its own line before the answers."""


@dataclass
class Answer:
    title: str
    request: str
    body: str
    deck: Deck | None


def ask(provider: ai.Provider, prompt: str, images: list[bytes] | None = None) -> Answer:
    data = ai.extract_json(provider.complete(SYSTEM, prompt, images=images))
    title = str(data.get("title") or "").strip()[:80] or "Answer"
    body = str(data.get("body") or "").strip()
    deck = ai.deck_from_cards(data["cards"], title, provider.name) if data.get("cards") else None
    if not body and not deck:
        raise ai.AIError("the AI returned an empty answer")
    return Answer(title, str(data.get("request") or "").strip(), body, deck)


class State:
    """Which inbox pages have been answered, by notebook id and page content."""
    def __init__(self, path: Path):
        self.path = path
        self.answered: dict[str, dict] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def add(self, key: str, info: dict) -> None:
        self.answered[key] = info
        write_atomic(self.path, json.dumps(self.answered, indent=2, ensure_ascii=False))


def outbox_id(tablet: USBTablet) -> str | None:
    """The AI Outbox folder if there is one; otherwise answers go to the top folder."""
    return next((d["ID"] for d in tablet.find(OUTBOX) if d.get("Type") == "CollectionType"), None)


def new_pages(tablet: USBTablet, state: State, work: Path) -> list[tuple[str, PageImage]]:
    books = [d for d in tablet.find(INBOX) if d.get("Type") != "CollectionType"]
    if not books:
        raise USBError(f'no notebook called "{INBOX}" in the tablet\'s top folder: create one, '
                       "write one request per page, and run this again")
    found = []
    for book in books:
        pdf = tablet.download(book["ID"], work / f"{safe_name(book['ID'])}.pdf", "pdf")
        try:
            pages = written_pages(pdf)
        finally:
            pdf.unlink(missing_ok=True)
        found += [(k, p) for p in pages if (k := f"{book['ID']}:{p.key}") not in state.answered]
    return found


def save(answer: Answer, folder: Path, now: datetime, editable: bool = False) -> Path:
    out = folder / f"{now:%Y-%m-%d %H%M%S}" / safe_name(answer.title)
    if editable:
        return write_notebook(answer.title, answer.body, out.with_name(out.name + ".rmdoc"))
    return write_pdf(answer.title, answer.body, out.with_name(out.name + ".pdf"))
