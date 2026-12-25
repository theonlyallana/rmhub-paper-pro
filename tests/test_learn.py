"""Flashcards from handwritten notes."""
import json

import pytest

from rmhub import ai, cli, learn
from rmhub.deck import Deck

from test_inbox import Fake, notebook

CARDS = {"cards": [{"front": "Why is a × a = 0?", "back": "The angle is 0, so sin θ = 0."}, {"front": "What does |a × b| measure?", "back": "Area."}],
         "check": ["page 1: says a × b = b × a;\nit is −(b × a)"]}


@pytest.fixture
def notes(isolated_home, monkeypatch):
    lib = cli.home() / "backup/library/Maths"
    lib.mkdir(parents=True)
    notebook(lib / "Wave Motion.pdf", ["one", "", "three"])
    notebook(lib / "Long.pdf", ["x"] * 14)
    index = {"1": {"path": "Maths/Wave Motion"}, "2": {"path": "Maths/Long"}, "3": {"path": "Old/Long", "deleted": "x"}}
    (cli.home() / "backup/index.json").write_text(json.dumps(index))

    def use(*replies):
        fake = Fake(*replies)
        monkeypatch.setattr(ai, "get_provider", lambda n: fake)
        return fake
    return use


def test_makes_a_deck_then_adds_to_it_and_keeps_progress(notes, capsys):
    fake = notes(CARDS)
    cli.main(["cards", "wave motion"])
    out = capsys.readouterr().out
    assert "page 1, 3." in fake.calls[0][0] and len(fake.calls[0][1]) == 2  # the blank page is not sent
    assert "Added 2 cards" in out and "page 1: says a × b = b × a; it is" in out
    deck = Deck.load(cli.deck_path("Wave Motion"))
    deck.cards[0].reps, deck.cards[0].due = 3, "2027-01-01"
    deck.save(cli.deck_path("Wave Motion"))
    fake = notes({"cards": [*CARDS["cards"][:1], {"front": "New?", "back": "Yes."}]})
    cli.main(["cards", "Maths/Wave Motion", "--pages", "3"])
    assert "- Why is a × a = 0?" in fake.calls[0][0] and len(fake.calls[0][1]) == 1
    after = Deck.load(cli.deck_path("Wave Motion")).cards
    assert [c.front for c in after] == ["Why is a × a = 0?", "What does |a × b| measure?", "New?"] and after[0].reps == 3


def test_nothing_new_is_not_an_error(notes, capsys):
    notes(CARDS, )
    cli.main(["cards", "Wave Motion"])
    notes({"cards": []})
    cli.main(["cards", "Wave Motion"])
    assert "Added 0 cards to 'Wave Motion', now 2" in capsys.readouterr().out


def test_upload_sends_the_review(notes, tablet):
    url, server = tablet
    notes(CARDS)
    cli.main(["--url", url, "cards", "Wave Motion", "--upload"])
    assert len(server.uploads) == 1 and "Wave Motion review" in server.uploads[0]


@pytest.mark.parametrize("args, why", [
    (["Wave"], "did you mean Maths/Wave Motion"), (["Long"], "14 written pages; do at most 12 at a time, e.g. --pages 1-12"),
    (["Wave Motion", "--pages", "2"], "no writing found"), (["Wave Motion", "--pages", "x"], "error"),
])
def test_clear_errors_before_the_ai_is_asked(notes, args, why):
    fake = notes()
    with pytest.raises(SystemExit, match=why):
        cli.main(["cards", *args])
    assert not fake.calls


def test_ai_failure_leaves_the_deck_alone(notes):
    notes(ai.AIError("no"))
    with pytest.raises(SystemExit, match="no"):
        cli.main(["cards", "Wave Motion"])
    assert not cli.deck_path("Wave Motion").exists()


def test_names_with_a_slash_and_same_names():
    index = {"1": {"path": "Ideas_Drafts"}, "2": {"path": "A/N"}, "3": {"path": "B/N"}}
    assert learn.find_note(index, "Ideas/Drafts") == "Ideas_Drafts" and learn.find_note(index, "b/n") == "B/N"
    with pytest.raises(ValueError, match="several notes"):
        learn.find_note(index, "N")
