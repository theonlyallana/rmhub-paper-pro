"""AI marking of written answers."""
import json
from pathlib import Path

import pymupdf
import pytest

from rmhub import ai, cli, grading
from rmhub.deck import Deck

from conftest import pen_mark


class Marker:
    name = "claude"

    def __init__(self, *verdicts, drop=0):
        self.verdicts, self.drop, self.calls = list(verdicts), drop, []

    def complete(self, system, prompt, max_tokens=0, images=None):
        self.calls.append((prompt, images))
        got = [{"picture": k, "read": f"text {k}", "verdict": self.verdicts.pop(0), "missing": ["Q is\nheat"], "feedback": "Close."}
               for k in range(1, len(images) + 1 - self.drop)]
        return json.dumps({"answers": got})


def write_on(server, doc, manifest, tmp_path, answers, boxes=None):
    """Pen writing on question pages; {card index: "words", "dot" or "button"}"""
    src, out = tmp_path / "s.pdf", tmp_path / "o.pdf"
    src.write_bytes(server.docs[doc]["bytes"])
    man = json.loads(manifest.read_text())
    if boxes:
        pen_mark(src, out, boxes, man)
        src.write_bytes(out.read_bytes())
    pdf = pymupdf.open(src)
    for k, kind in answers.items():
        page = pdf[man["cards"][k]["q_page"]]
        if kind == "words":
            page.draw_polyline([(60, 200), (75, 230), (90, 200), (105, 230)], width=2)
        elif kind == "dot":
            page.draw_circle((100, 250), 1.2, fill=(0, 0, 0))
        else:
            page.draw_line((400, 40), (420, 55), width=2)
    pdf.save(out)
    server.docs[doc]["bytes"] = out.read_bytes()


@pytest.fixture
def review(tmp_path, deck, tablet, monkeypatch):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    cli.main(["--url", url, "review", "Thermo", "--upload"])
    manifest = Path(cli.load_state("Thermo")["pending"]["manifest"])

    def run(marker, answers, boxes=None):
        write_on(server, "id1", manifest, tmp_path, answers, boxes)
        monkeypatch.setattr(ai, "get_provider", lambda n: marker)
        cli.main(["--url", url, "sync", "Thermo", "--ai"])
        return {c.id: c.history for c in Deck.load(cli.deck_path("Thermo")).cards}
    return run, server


def test_own_mark_counts_first_and_ai_fills_the_gaps(review, capsys):
    run, server = review
    m = Marker("wrong", "partly", "unreadable")
    got = run(m, {0: "words", 1: "words", 2: "words", 3: "dot"}, {0: [2]})
    assert [h["grade"] for h in got["c1"]] == ["good"] and "by" not in got["c1"][0]
    assert [(h["grade"], h["by"]) for h in got["c2"]] == [("hard", "ai")]
    assert got["c3"] == got["c4"] == []
    prompt, images = m.calls[0]
    assert len(images) == 3 and "Joules per kelvin" in prompt and "Carnot" not in prompt
    assert "4 cards: 1 graded, 1 graded by AI, 2 unmarked" in capsys.readouterr().out
    page = next(d for d in server.docs.values() if "feedback" in d["name"])
    text = " ".join(" ".join(p.get_text() for p in pymupdf.open(stream=page["bytes"])).split())
    assert "You marked this Good" in text and "Q is heat" in text and "1 partly, 1 wrong, 1 unreadable." in text
    assert [e["card_id"] for e in grading.MistakeLog(cli.mistakes_path("Thermo")).open_mistakes()] == ["c1", "c2"]


def test_pen_marks_on_buttons_are_not_answers(review):
    run, _ = review
    m = Marker()
    run(m, {0: "button", 1: "dot"}, {0: [3]})
    assert m.calls == []


def test_ai_failure_changes_nothing(review):
    run, server = review
    before = cli.load_state("Thermo")
    with pytest.raises(SystemExit, match="did not mark every answer. Nothing was changed"):
        run(Marker("correct", drop=1), {0: "words", 1: "words"}, {0: [3]})
    assert cli.load_state("Thermo") == before and not any(c.history for c in Deck.load(cli.deck_path("Thermo")).cards)
    assert len(server.uploads) == 1


def test_many_answers_are_sent_in_batches(deck):
    m = Marker(*["correct"] * 20)
    cards = [(deck.cards[i % 4], b"png") for i in range(20)]
    assert len(grading.mark(m, cards)) == 20 and [len(i) for _, i in m.calls] == [8, 8, 4]


def test_mistakes_page_and_closing_a_mistake(review, tablet, deck, capsys):
    run, _ = review
    run(Marker("wrong"), {1: "words"})
    cli.main(["--url", tablet[0], "mistakes", "Thermo", "--upload"])
    assert "Cards to go over: 1" in capsys.readouterr().out
    log = grading.MistakeLog(cli.mistakes_path("Thermo"))
    from conftest import TODAY
    log.add([grading.Verdict("c2", "correct", "", [], "")], TODAY)
    cli.main(["mistakes", "Thermo"])
    assert "No open mistakes" in capsys.readouterr().out
