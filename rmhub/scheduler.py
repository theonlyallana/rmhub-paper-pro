"""SM-2 spaced repetition, deterministic for a given date.

Grades follow Anki's four buttons and map to SM-2 quality scores.
"""

from __future__ import annotations

from datetime import date, timedelta

from .deck import Card, Deck

GRADES = ("again", "hard", "good", "easy")
_QUALITY = {"again": 1, "hard": 3, "good": 4, "easy": 5}
EASY_BONUS = 1.3


def is_due(card: Card, today: date) -> bool:
    return not card.due or date.fromisoformat(card.due) <= today


def due_cards(deck: Deck, today: date, limit: int | None = None, new_limit: int = 20) -> list[Card]:
    """Cards to review today: overdue first (oldest due first), then new cards."""
    review = sorted((c for c in deck.cards if c.due and is_due(c, today)), key=lambda c: (c.due, c.id))
    new = [c for c in deck.cards if not c.due][:new_limit]
    out = review + new
    return out[:limit] if limit else out


def apply_grade(card: Card, grade: str, today: date) -> Card:
    """Update the card's SM-2 state in place and return it."""
    if grade not in _QUALITY:
        raise ValueError(f"unknown grade {grade!r}; expected one of {GRADES}")
    q = _QUALITY[grade]
    if q < 3:
        card.reps = 0
        card.interval = 1
        card.lapses += 1
    else:
        card.reps += 1
        if card.reps == 1:
            card.interval = 1
        elif card.reps == 2:
            card.interval = 6
        else:
            card.interval = max(1, round(card.interval * card.ease))
        if grade == "easy":
            card.interval = max(card.interval + 1, round(card.interval * EASY_BONUS))
    card.ease = max(1.3, round(card.ease + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02), 4))
    card.due = (today + timedelta(days=card.interval)).isoformat()
    card.history.append({"date": today.isoformat(), "grade": grade, "interval": card.interval})
    return card
