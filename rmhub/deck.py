"""Deck and card model, JSON storage (atomic) and CSV import/export."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from .text import plain

SCHEMA_VERSION = 1
MAX_FRONT = 240  # characters; longest card still fits one page at >= 16 pt
MAX_BACK = 600


class DeckError(ValueError):
    """Raised when a deck or card fails validation."""


@dataclass
class Card:
    front: str
    back: str
    tags: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    # SM-2 state
    ease: float = 2.5
    interval: int = 0
    reps: int = 0
    lapses: int = 0
    due: str = ""  # ISO date; empty = new card, due immediately
    history: list[dict] = field(default_factory=list)

    def validate(self) -> None:
        if not isinstance(self.front, str) or not self.front.strip():
            raise DeckError(f"card {self.id}: front is empty")
        if not isinstance(self.back, str) or not self.back.strip():
            raise DeckError(f"card {self.id}: back is empty")
        if len(plain(self.front)) > MAX_FRONT:
            raise DeckError(f"card {self.id}: front longer than {MAX_FRONT} chars")
        if len(plain(self.back)) > MAX_BACK:
            raise DeckError(f"card {self.id}: back longer than {MAX_BACK} chars")
        if self.due:
            date.fromisoformat(self.due)
        if self.ease < 1.3 or self.interval < 0 or self.reps < 0:
            raise DeckError(f"card {self.id}: invalid scheduling state")


@dataclass
class Deck:
    name: str
    cards: list[Card] = field(default_factory=list)
    source: str = ""
    schema: int = SCHEMA_VERSION

    def validate(self) -> None:
        if not self.name.strip():
            raise DeckError("deck name is empty")
        ids = [c.id for c in self.cards]
        if len(ids) != len(set(ids)):
            raise DeckError("duplicate card ids")
        for c in self.cards:
            c.validate()

    def card(self, card_id: str) -> Card:
        for c in self.cards:
            if c.id == card_id:
                return c
        raise KeyError(card_id)

    # --- serialisation -------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Deck":
        if d.get("schema") != SCHEMA_VERSION:
            raise DeckError(f"unsupported deck schema {d.get('schema')!r}")
        cards = [Card(**c) for c in d.get("cards", [])]
        deck = cls(name=d["name"], cards=cards, source=d.get("source", ""))
        deck.validate()
        return deck

    def save(self, path: Path) -> None:
        """Validate, then write atomically so a crash never corrupts the file."""
        self.validate()
        write_atomic(Path(path), json.dumps(self.to_dict(), indent=2, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path) -> "Deck":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    # --- CSV (Anki-style "front,back,tags") ----------------------------
    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["front", "back", "tags"])
        for c in self.cards:
            w.writerow([c.front, c.back, " ".join(c.tags)])
        return buf.getvalue()

    @classmethod
    def from_csv(cls, name: str, text: str) -> "Deck":
        rows = list(csv.reader(io.StringIO(text)))
        if rows and [h.strip().lower() for h in rows[0][:2]] == ["front", "back"]:
            rows = rows[1:]
        cards = []
        for i, r in enumerate(rows, 1):
            if not r or all(not x.strip() for x in r):
                continue
            if len(r) < 2:
                raise DeckError(f"CSV row {i}: need at least front and back")
            tags = r[2].split() if len(r) > 2 else []
            cards.append(Card(front=r[0].strip(), back=r[1].strip(), tags=tags))
        deck = cls(name=name, cards=cards, source="csv")
        deck.validate()
        return deck


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
