"""AI Inbox, make, send and restore."""
import json
import zipfile
from pathlib import Path

import pymupdf
import pytest
import requests

from rmhub import ai, cli, inbox, pages
from rmhub.deck import Deck
from rmhub.usb import USBError, USBTablet

MD = """Intro with **bold**, *soft* and `code` & <tags>.

## Steps
1. First
2. Second
   - nested
- [ ] tick me
- [x] done

| Quantity | Symbol |
|---|:---:|
| Speed | v₀ |

```
v = u + at
```
[space:4]
[page]
### Answers
All of them ∝ x."""


class Fake:
    name = "claude"

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def complete(self, system, prompt, max_tokens=0, images=None):
        self.calls.append((prompt, images))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return json.dumps(r)


def notebook(path, texts, height=685):
    """Like a tablet export: grey template lines, dark writing. An empty text is a blank page."""
    with pymupdf.open() as doc:
        for t in texts:
            p = doc.new_page(width=514, height=height)
            for y in range(40, int(height), 30):
                p.draw_line((0, y), (514, y), color=(0.8, 0.8, 0.8))
            if t:
                p.insert_text((40, 100), t, fontsize=24)
                p.insert_text((40, height - 60), "end " + t, fontsize=24)
        doc.save(path)
    return path.read_bytes()


@pytest.fixture
def box(tablet, tmp_path, monkeypatch):
    url, server = tablet
    server.docs["inbox"] = {"name": "AI Inbox", "bytes": notebook(tmp_path / "n.pdf", ["Summarise entropy", "", "Make cards"])}

    def use(*replies):
        f = Fake(*replies)
        monkeypatch.setattr(ai, "get_provider", lambda name: f)
        return f
    return url, server, use


ANSWER = {"title": "Entropy summary", "request": "Summarise entropy", "body": MD, "cards": []}
CARDS = {"title": "Entropy cards", "request": "Make cards", "body": "", "cards": [{"front": "Q?", "back": "A"}]}


def test_markdown_pdf(tmp_path):
    out = pages.write_pdf("A title", MD, tmp_path / "a.pdf")
    with pymupdf.open(out) as doc:
        assert doc.page_count == 2 and {(round(p.rect.width), round(p.rect.height)) for p in doc} == {(509, 679)}
        text = "".join(p.get_text() for p in doc)
    for want in ("A title", "bold", "<tags>", "nested", "v₀", "v = u + at", "∝"):
        assert want in text
    assert "**" not in text and "[space" not in text and "|" not in text
    assert [p.name for p in tmp_path.iterdir()] == ["a.pdf"]


def test_long_and_awkward_markdown_never_crashes(tmp_path):
    long = "word " * 3000 + "\n\n- " + "item " * 2500 + "\n\n| a | b |\n|---|---|\n| only one |\n\n|x|\n* * *\n```\nunclosed " + "x" * 400
    pages.write_pdf("Long <b> & **odd", long, tmp_path / "l.pdf")
    pages.write_pdf("Empty", "", tmp_path / "e.pdf")


def test_written_pages_skip_blank_and_cut_tall_pages(tmp_path):
    notebook(tmp_path / "n.pdf", ["hello", ""], height=2500)
    found = pages.written_pages(tmp_path / "n.pdf")
    assert [(p.number, len(p.tiles)) for p in found] == [(1, 4)]
    assert all(t.startswith(b"\x89PNG") for t in found[0].tiles)
    last = pymupdf.Pixmap(found[0].tiles[-1])
    assert last.height <= 1500 and last.width == 1028


def test_inbox_answers_each_page_once(box, isolated_home):
    url, server, use = box
    f = use(ANSWER, CARDS)
    cli.main(["--url", url, "inbox"])
    assert len(f.calls) == 2 and all(images for _, images in f.calls)
    assert server.uploads[0] == "Entropy summary.pdf" and server.uploads[1].startswith("Entropy cards review")
    assert len(Deck.load(cli.deck_path("Entropy cards")).cards) == 1
    assert cli.load_state("Entropy cards")["pending"]
    f = use()
    cli.main(["--url", url, "inbox"])
    assert f.calls == [] and len(server.uploads) == 2


def test_changed_page_is_answered_again(box, tmp_path):
    url, server, use = box
    use(ANSWER, CARDS); cli.main(["--url", url, "inbox"])
    server.docs["inbox"]["bytes"] = notebook(tmp_path / "n2.pdf", ["Summarise entropy", "New question", "Make cards"])
    f = use(ANSWER); cli.main(["--url", url, "inbox"])
    assert len(f.calls) == 1


def test_failed_page_is_reported_and_retried(box, capsys):
    url, server, use = box
    use(ai.AIError("overloaded"), CARDS)
    with pytest.raises(SystemExit):
        cli.main(["--url", url, "inbox"])
    assert "FAILED: overloaded" in capsys.readouterr().out
    f = use(ANSWER); cli.main(["--url", url, "inbox"])
    assert len(f.calls) == 1 and "Entropy summary.pdf" in server.uploads


def test_limit_and_missing_notebook(box, tablet):
    url, server, use = box
    f = use(ANSWER); cli.main(["--url", url, "inbox", "--limit", "1"])
    assert len(f.calls) == 1
    server.docs.clear()
    with pytest.raises(SystemExit, match="create one"):
        cli.main(["--url", url, "inbox"])


def test_new_deck_never_replaces_an_existing_one(isolated_home, monkeypatch, deck):
    deck.name = "Entropy cards"; deck.save(cli.deck_path("Entropy cards"))
    monkeypatch.setattr(ai, "get_provider", lambda n: Fake(CARDS))
    cli.main(["make", "cards on entropy", "--no-upload"])
    assert len(Deck.load(cli.deck_path("Entropy cards")).cards) == 4
    assert len(Deck.load(cli.deck_path("Entropy cards 2")).cards) == 1


def test_make_saves_and_uploads(box, isolated_home):
    url, server, use = box
    use(ANSWER); cli.main(["--url", url, "make", "summarise entropy"])
    assert server.uploads == ["Entropy summary.pdf"] and list((isolated_home / "answers").rglob("*.pdf"))


def test_outbox_folder_is_used_when_present():
    class T:
        def find(self, name):
            return [{"ID": "doc", "Type": "DocumentType"}, {"ID": "dir", "Type": "CollectionType"}]
    assert inbox.outbox_id(T()) == "dir"


@pytest.mark.parametrize("status,msg", [("max_tokens", "cut off"), ("refusal", "declined")])
def test_claude_sends_images_and_checks_stop_reason(monkeypatch, status, msg):
    sent = {}

    class R:
        status_code, text = 200, ""

        def json(self):
            return {"stop_reason": sent.get("reason", "end_turn"), "content": [{"type": "text", "text": "{}"}]}
    monkeypatch.setattr(requests, "post", lambda url, **k: sent.update(body=k["json"]) or R())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    c = ai.get_provider("claude-api")
    c.complete("s", "p", images=[b"png"])
    kinds = [b["type"] for b in sent["body"]["messages"][0]["content"]]
    assert kinds == ["image", "text"] and sent["body"]["messages"][0]["content"][0]["source"]["data"] == "cG5n"
    sent["reason"] = status
    with pytest.raises(ai.AIError, match=msg):
        c.complete("s", "p")


def test_restore_sends_a_separate_copy(tmp_path, tablet):
    url, server = tablet
    lib = tmp_path / "b/library/Uni"; lib.mkdir(parents=True)
    with zipfile.ZipFile(lib / "Notes.rmdoc", "w") as z:
        z.writestr("abc.metadata", json.dumps({"visibleName": "Notes", "parent": "folder1", "type": "DocumentType"}))
        z.writestr("abc.content", "{}"); z.writestr("abc/page1.rm", b"ink")
    cli.main(["--url", url, "restore", "Uni/Notes", "--dest", str(tmp_path / "b")])
    assert server.uploads == ["Notes (restored).rmdoc"]
    (tmp_path / "back.rmdoc").write_bytes(server.docs["id1"]["bytes"])
    z = zipfile.ZipFile(tmp_path / "back.rmdoc")
    new = z.namelist()[0].split(".")[0]
    assert new != "abc" and set(z.namelist()) == {f"{new}.metadata", f"{new}.content", f"{new}/page1.rm"}
    assert json.loads(z.read(f"{new}.metadata")) == {"visibleName": "Notes (restored)", "parent": "", "type": "DocumentType"}
    assert z.read(f"{new}/page1.rm") == b"ink"
    with pytest.raises(SystemExit, match="no backup"):
        cli.main(["--url", url, "restore", "Nope", "--dest", str(tmp_path / "b")])


def test_send_converts_text_and_pictures(tmp_path, tablet):
    url, server = tablet
    (tmp_path / "n.md").write_text("# Hi", encoding="utf-8")
    pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 300, 200), False).save(tmp_path / "pic.png")
    cli.main(["--url", url, "send", str(tmp_path / "n.md"), str(tmp_path / "pic.png")])
    assert server.uploads == ["n.pdf", "pic.pdf"]
    (tmp_path / "x.docx").write_bytes(b"x")
    with pytest.raises(USBError):
        USBTablet(url).upload(tmp_path / "x.docx")
