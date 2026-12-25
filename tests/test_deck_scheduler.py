"""deck format, scheduler, atomic writes."""
import json
import os
from datetime import date, timedelta

import pytest

from rmhub import scheduler
from rmhub.deck import Card, Deck, DeckError

from conftest import TODAY


def test_json_roundtrip(tmp_path, deck):
    p = tmp_path / "d.json"
    deck.save(p)
    again = Deck.load(p)
    assert again == deck


def test_validation_rejects_bad_cards():
    with pytest.raises(DeckError):
        Deck("x", [Card(front=" ", back="b")]).validate()
    with pytest.raises(DeckError):
        Deck("x", [Card(front="a" * 241, back="b")]).validate()
    with pytest.raises(DeckError):
        Deck("x", [Card(front="a", back="b", id="1"), Card(front="c", back="d", id="1")]).validate()


def test_schema_version_checked(tmp_path, deck):
    d = deck.to_dict(); d["schema"] = 99
    with pytest.raises(DeckError):
        Deck.from_dict(d)


def test_csv_roundtrip(deck):
    csv_text = deck.to_csv()
    d2 = Deck.from_csv("Thermodynamics", csv_text)
    assert [(c.front, c.back) for c in d2.cards] == [(c.front, c.back) for c in deck.cards]


def test_csv_without_header_and_with_tags():
    d = Deck.from_csv("x", 'Q1,A1,physics heat\n"Q, with comma",A2\n\n')
    assert d.cards[0].tags == ["physics", "heat"] and d.cards[1].front == "Q, with comma"


def test_atomic_write_keeps_old_file_on_crash(tmp_path, deck, monkeypatch):
    p = tmp_path / "d.json"
    deck.save(p)
    before = p.read_text()
    deck.cards[0].front = "changed"

    def boom(*a):
        raise OSError("disk died")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        deck.save(p)
    assert p.read_text() == before
    assert [f for f in os.listdir(tmp_path) if f.endswith(".tmp")] == []


def test_sm2_good_sequence():
    c = Card(front="q", back="a")
    days = []
    d = TODAY
    for _ in range(4):
        scheduler.apply_grade(c, "good", d)
        days.append(c.interval)
        d = date.fromisoformat(c.due)
    assert days == [1, 6, 15, 38]          # 6*2.5=15, 15*2.5=37.5->38
    assert c.ease == 2.5


def test_sm2_again_resets_and_counts_lapse():
    c = Card(front="q", back="a", reps=3, interval=15)
    scheduler.apply_grade(c, "again", TODAY)
    assert (c.reps, c.interval, c.lapses) == (0, 1, 1)
    assert c.due == (TODAY + timedelta(days=1)).isoformat()


def test_sm2_ease_floor_and_easy_bonus():
    c = Card(front="q", back="a")
    for _ in range(10):
        scheduler.apply_grade(c, "again", TODAY)
    assert c.ease == 1.3
    e = Card(front="q", back="a")
    scheduler.apply_grade(e, "easy", TODAY)
    g = Card(front="q", back="a")
    scheduler.apply_grade(g, "good", TODAY)
    assert e.interval > g.interval


def test_scheduler_is_deterministic():
    a, b = Card(front="q", back="a", id="x"), Card(front="q", back="a", id="x")
    for grade in ["good", "hard", "easy", "again", "good"]:
        scheduler.apply_grade(a, grade, TODAY)
        scheduler.apply_grade(b, grade, TODAY)
    assert a == b


def test_due_cards_order_and_limits(deck):
    deck.cards[0].due = (TODAY - timedelta(days=3)).isoformat()
    deck.cards[1].due = (TODAY - timedelta(days=1)).isoformat()
    deck.cards[2].due = (TODAY + timedelta(days=5)).isoformat()
    ids = [c.id for c in scheduler.due_cards(deck, TODAY)]
    assert ids == ["c1", "c2", "c4"]        # overdue oldest first, then new; c3 not due
    assert len(scheduler.due_cards(deck, TODAY, limit=2)) == 2


def test_unknown_grade_rejected():
    with pytest.raises(ValueError):
        scheduler.apply_grade(Card(front="q", back="a"), "perfect", TODAY)
