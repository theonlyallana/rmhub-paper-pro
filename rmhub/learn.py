"""Flashcards from the owner's own handwritten notes. Only the pages of the chosen note are sent to the AI."""

from __future__ import annotations

from . import ai
from .backup import safe_name
from .deck import Card
from .pages import PageImage

MAX_PAGES = 12  # in one request

SYSTEM = """You turn a student's handwritten notes into spaced-repetition flashcards. The pictures show the written pages from top to bottom, with a small overlap where one page is cut into several pictures.

Write cards only about what the notes cover. Test understanding as well as recall: ask why, how, when to use something, or to work a small example, not only for definitions. Each card tests one idea, is clear without seeing the notes, and is answered by hand in a few lines. Skip words you cannot read; never guess.

If something in the notes is wrong, write the card with the correct answer and list the mistake in "check".

Front under 200 characters, back under 400. Plain text with maths in Unicode, no LaTeX and no Markdown.
Reply with one JSON object and nothing else:
{"cards": [{"front": "...", "back": "...", "tags": ["..."]}], "check": ["page 2: what the notes say, and what is right"]}"""


class NoSuchNote(ValueError):
    pass


def find_note(index: dict[str, dict], wanted: str) -> str:
    """The backup path of a note, from its full path or only its name."""
    want = "/".join(safe_name(p) for p in wanted.strip("/").split("/")).lower()
    flat = safe_name(wanted).lower()  # a name that itself contains "/"
    paths = [e["path"] for e in index.values() if not e.get("deleted")]
    hits = [p for p in paths if p.lower() == want] or [p for p in paths if p.lower().rpartition("/")[2] in (want, flat)]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ValueError(f"several notes are called {wanted!r}: " + ", ".join(sorted(hits)))
    near = [p for p in paths if flat in p.lower()]
    raise NoSuchNote(f"no note called {wanted!r} in the backup" + (f"; did you mean {', '.join(sorted(near)[:5])}?" if near else ""))


def cards_from_notes(provider: ai.Provider, title: str, pages: list[PageImage], n: int, known: list[str]) -> tuple[list[Card], list[str]]:
    """New cards that don't repeat the known questions, and mistakes to check in the notes."""
    prompt = f'Make up to {n} flashcards from these notes, called "{title}". The pictures show, in order, page ' + ", ".join(
        f"{p.number}" + (f" ({len(p.tiles)} pictures)" if len(p.tiles) > 1 else "") for p in pages) + "."
    if known:
        prompt += "\n\nThe student already has these cards. Do not repeat them:\n" + "\n".join(f"- {k}" for k in known)
    data = ai.extract_json(provider.complete(SYSTEM, prompt, images=[t for p in pages for t in p.tiles]))
    check = [" ".join(str(c).split()) for c in data["check"]] if isinstance(data.get("check"), list) else []
    if known and data.get("cards") == []:
        return [], check
    seen = {k.casefold().strip() for k in known}
    return [c for c in ai.deck_from_cards(data.get("cards"), title, provider.name).cards if c.front.casefold() not in seen], check
