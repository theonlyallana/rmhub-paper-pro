"""generation, USB transport, keys, failure safety, end-to-end CLI."""
import json
from datetime import date
from pathlib import Path

import pytest
import requests

from rmhub import ai, cli
from rmhub.deck import Deck
from rmhub.usb import USBError, USBTablet

from conftest import TODAY, pen_mark


class FakeProvider:
    name = "fake"

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def complete(self, system, prompt, max_tokens=4000):
        self.calls.append((system, prompt))
        return self.reply


GOOD = '```json\n{"cards": [{"front": "Q1?", "back": "A1", "tags": ["t"]}, {"front": "Q2?", "back": "A2"}]}\n```'


def test_generate_deck_parses_fenced_json():
    p = FakeProvider(GOOD)
    d = ai.generate_deck(p, "Test", "some notes", n=2)
    assert [c.front for c in d.cards] == ["Q1?", "Q2?"] and d.source == "ai:fake"
    assert "some notes" in p.calls[0][1] and "Make 2 flashcards" in p.calls[0][1]


def test_generate_deck_drops_bad_cards_and_rejects_empty():
    reply = json.dumps({"cards": [{"front": "", "back": "x"}, {"front": "ok", "back": "y" * 2000}, {"front": "fine", "back": "good"}, "junk"]})
    assert [c.front for c in ai.generate_deck(FakeProvider(reply), "T", "m").cards] == ["fine"]
    with pytest.raises(ai.AIError):
        ai.generate_deck(FakeProvider("sorry, I can't"), "T", "m")
    with pytest.raises(ai.AIError):
        ai.generate_deck(FakeProvider('{"cards": []}'), "T", "m")


def test_missing_keys_give_clear_errors():
    with pytest.raises(ai.AIError, match="ANTHROPIC_API_KEY"):
        ai.get_provider("claude-api")
    with pytest.raises(ai.AIError, match="XAI_API_KEY"):
        ai.get_provider("grok")
    with pytest.raises(ai.AIError):
        ai.get_provider("bard")


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def test_claude_and_grok_request_shapes(monkeypatch):
    sent = []

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.append((url, headers, json))
        if "anthropic" in url:
            return Resp(200, {"content": [{"type": "text", "text": "hi"}]})
        return Resp(200, {"choices": [{"message": {"content": "yo"}}]})
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    assert ai.get_provider("claude-api").complete("sys", "p") == "hi"
    assert ai.get_provider("grok").complete("sys", "p") == "yo"
    (u1, h1, b1), (u2, h2, b2) = sent
    assert u1 == "https://api.anthropic.com/v1/messages" and h1["x-api-key"] == "sk-ant-test" and b1["system"] == "sys"
    assert u2 == "https://api.x.ai/v1/chat/completions" and h2["authorization"] == "Bearer xai-test"
    assert b2["messages"][0] == {"role": "system", "content": "sys"}


def test_api_error_does_not_touch_existing_deck(monkeypatch, isolated_home, deck):
    deck.save(cli.deck_path("Thermodynamics"))
    before = cli.deck_path("Thermodynamics").read_text()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp(529, {"error": "overloaded"}))
    with pytest.raises(SystemExit, match="529"):
        cli.main(["new", "Thermodynamics", "--topic", "heat", "--force", "--provider", "claude-api"])
    assert cli.deck_path("Thermodynamics").read_text() == before


def test_api_key_never_written(monkeypatch, isolated_home):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET123")
    monkeypatch.setattr(ai, "get_provider", lambda name: FakeProvider(GOOD))
    cli.main(["new", "Keys", "--topic", "x"])
    cli.main(["review", "Keys"])
    for f in Path(isolated_home).rglob("*"):
        if f.is_file():
            assert b"SECRET123" not in f.read_bytes()


def test_usb_list_upload_download(tmp_path, tablet):
    url, server = tablet
    t = USBTablet(url)
    pdf = tmp_path / "My review.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    t.upload(pdf)
    assert server.uploads == ["My review.pdf"]
    hit = t.find("My review")
    assert len(hit) == 1
    out = t.download_pdf(hit[0]["ID"], tmp_path / "back.pdf")
    assert out.read_bytes() == b"%PDF-1.4 test"


def test_usb_unreachable_message():
    with pytest.raises(USBError, match="USB web interface"):
        USBTablet("http://127.0.0.1:9", timeout=1).list()


def test_end_to_end_review_grade_cycle(tmp_path, isolated_home, deck):
    csv_file = tmp_path / "cards.csv"
    csv_file.write_text(deck.to_csv(), encoding="utf-8")
    cli.main(["import-csv", "Thermo", str(csv_file)])
    cli.main(["review", "Thermo"])
    st = cli.load_state("Thermo")
    man = json.loads(Path(st["pending"]["manifest"]).read_text())
    marked = tmp_path / "marked.pdf"
    pen_mark(Path(st["pending"]["pdf"]), marked, {0: [2], 1: [0], 2: [3]}, man)
    cli.main(["grade", "Thermo", "--pdf", str(marked)])
    d = Deck.load(cli.deck_path("Thermo"))
    today = date.today()
    assert [c.history[-1]["grade"] if c.history else None for c in d.cards] == ["good", "again", "easy", None]
    assert cli.load_state("Thermo")["pending"] is None
    with pytest.raises(SystemExit, match="already graded"):
        cli.main(["grade", "Thermo", "--pdf", str(marked), "--manifest", st["pending"]["manifest"]])


def test_sync_downloads_grades_and_uploads_next(tmp_path, isolated_home, deck, tablet):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    cli.main(["--url", url, "review", "Thermo", "--upload"])
    st = cli.load_state("Thermo")
    man = json.loads(Path(st["pending"]["manifest"]).read_text())
    # simulate the user marking the PDF on the tablet
    doc_id = next(iter(server.docs))
    marked = tmp_path / "m.pdf"
    Path(tmp_path / "orig.pdf").write_bytes(server.docs[doc_id]["bytes"])
    pen_mark(tmp_path / "orig.pdf", marked, {0: [3], 1: [3], 2: [3], 3: [3]}, man)
    server.docs[doc_id]["bytes"] = marked.read_bytes()
    cli.main(["--url", url, "sync", "Thermo"])
    d = Deck.load(cli.deck_path("Thermo"))
    assert all(c.history and c.history[-1]["grade"] == "easy" for c in d.cards)
    assert len(server.uploads) == 1   # nothing due after all-easy, so no new upload


def test_sync_keeps_pending_review_when_it_was_moved(isolated_home, deck, tablet):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    cli.main(["review", "Thermo"])  # built but not on the tablet
    before = cli.load_state("Thermo")
    with pytest.raises(SystemExit, match="Move it back"):
        cli.main(["--url", url, "sync", "Thermo"])
    assert cli.load_state("Thermo") == before and server.uploads == []


def test_deck_name_with_characters_windows_forbids(isolated_home, deck):
    deck.name = "Thermo: part 1/2"
    deck.save(cli.deck_path("Thermo"))
    cli.main(["review", "Thermo"])
    assert Path(cli.load_state("Thermo")["pending"]["pdf"]).name.startswith("Thermo_ part 1_2 review")


def test_sync_picks_the_right_review_when_two_share_a_title(tmp_path, isolated_home, deck, tablet):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    cli.main(["--url", url, "review", "Thermo", "--upload"])
    old = dict(server.docs["id1"])
    cli.main(["--url", url, "review", "Thermo", "--upload"])
    st = cli.load_state("Thermo")
    man = json.loads(Path(st["pending"]["manifest"]).read_text())
    marked = tmp_path / "m.pdf"
    pen_mark(Path(st["pending"]["pdf"]), marked, {0: [3], 1: [3], 2: [3], 3: [3]}, man)
    server.docs["id1"] = {"name": st["pending"]["title"], "bytes": old["bytes"]}
    server.docs["id2"] = {"name": st["pending"]["title"], "bytes": marked.read_bytes()}
    cli.main(["--url", url, "sync", "Thermo"])
    assert all(c.history[-1]["grade"] == "easy" for c in Deck.load(cli.deck_path("Thermo")).cards)


def test_sync_without_marks_keeps_the_same_review(isolated_home, deck, tablet, capsys):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    cli.main(["--url", url, "review", "Thermo", "--upload"])
    before = cli.load_state("Thermo")
    cli.main(["--url", url, "sync", "Thermo"])
    assert "No marks yet" in capsys.readouterr().out
    assert cli.load_state("Thermo") == before and len(server.uploads) == 1


def two_reviews(url, server, monkeypatch):
    """Two reviews of the same cards on the tablet; returns their manifests, oldest first."""
    import os
    from datetime import datetime
    out = []
    for minute in (49, 51):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 25, 10, minute)
        monkeypatch.setattr(cli, "datetime", Clock)
        cli.main(["--url", url, "review", "Thermo", "--upload"])
        m = Path(cli.load_state("Thermo")["pending"]["manifest"])
        os.utime(m, (minute, minute))
        out.append(m)
    return out


def mark(server, doc, manifest, tmp_path, boxes):
    src, out = tmp_path / "s.pdf", tmp_path / "o.pdf"
    src.write_bytes(server.docs[doc]["bytes"])
    pen_mark(src, out, boxes, json.loads(manifest.read_text()))
    server.docs[doc]["bytes"] = out.read_bytes()


def test_sync_reads_marks_in_an_older_review(tmp_path, isolated_home, deck, tablet, monkeypatch, capsys):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    old, new = two_reviews(url, server, monkeypatch)
    mark(server, "id1", old, tmp_path, {0: [3], 1: [3], 2: [3], 3: [3]})
    cli.main(["--url", url, "sync", "Thermo"])
    assert "4 cards: 4 graded" in capsys.readouterr().out
    assert [len(c.history) for c in Deck.load(cli.deck_path("Thermo")).cards] == [1] * 4
    assert cli.waiting_reviews("Thermo") == [] and cli.load_state("Thermo")["pending"] is None


def test_newest_mark_wins_and_each_card_is_graded_once(tmp_path, isolated_home, deck, tablet, monkeypatch):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    old, new = two_reviews(url, server, monkeypatch)
    mark(server, "id1", old, tmp_path, {0: [0], 1: [3], 2: [3]})
    mark(server, "id2", new, tmp_path, {0: [3], 2: [1, 2]})
    cli.main(["--url", url, "sync", "Thermo"])
    got = {c.id: [h["grade"] for h in c.history] for c in Deck.load(cli.deck_path("Thermo")).cards}
    assert got == {"c1": ["easy"], "c2": ["easy"], "c3": [], "c4": []}


def test_review_missing_from_the_tablet_is_closed_once_a_newer_one_is_graded(tmp_path, isolated_home, deck, tablet, monkeypatch):
    url, server = tablet
    deck.save(cli.deck_path("Thermo"))
    old, new = two_reviews(url, server, monkeypatch)
    del server.docs["id1"]
    mark(server, "id2", new, tmp_path, {0: [3], 1: [3], 2: [3], 3: [3]})
    cli.main(["--url", url, "sync", "Thermo"])
    assert cli.waiting_reviews("Thermo") == []
