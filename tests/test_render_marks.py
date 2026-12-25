"""page size and type size, links, layout, mark reading."""
import json

import pymupdf
import pytest

from rmhub import layout as L
from rmhub.deck import Card, Deck
from rmhub.marks import read_grades
from rmhub.render import LayoutError, render_review

from conftest import TODAY, pen_mark


@pytest.fixture
def review(tmp_path, deck):
    rv = render_review(deck, deck.cards, tmp_path / "r.pdf", today=TODAY)
    return rv, json.loads(rv.manifest.read_text())


def test_page_size_is_paper_pro(review):
    rv, man = review
    with pymupdf.open(rv.pdf) as doc:
        assert doc.page_count == man["page_count"] == 1 + 2 * 4 + 1
        for p in doc:
            assert (round(p.rect.width), round(p.rect.height)) == (509, 679)


def test_card_text_at_least_16pt(review, deck):
    rv, man = review
    with pymupdf.open(rv.pdf) as doc:
        for k, entry in enumerate(man["cards"]):
            for pno, text in ((entry["q_page"], deck.cards[k].front), (entry["a_page"], deck.cards[k].back)):
                head = text[:12]
                sizes = [s["size"] for b in doc[pno].get_text("dict")["blocks"] for l in b.get("lines", [])
                         for s in l["spans"] if s["text"].startswith(head)]
                assert sizes and min(sizes) >= L.MIN_BODY_PT - 0.01


def test_every_link_resolves_and_flow_is_correct(review):
    rv, man = review
    with pymupdf.open(rv.pdf) as doc:
        targets = {}
        for pno, page in enumerate(doc):
            links = page.get_links()
            for ln in links:
                assert ln["kind"] == pymupdf.LINK_GOTO
                assert 0 <= ln["page"] < doc.page_count
            targets[pno] = sorted(ln["page"] for ln in links)
        n = len(man["cards"])
        end = man["page_count"] - 1
        for k, e in enumerate(man["cards"]):
            nxt = man["cards"][k + 1]["q_page"] if k + 1 < n else end
            assert targets[e["q_page"]] == sorted([0, e["a_page"]])          # Index, Answer
            assert targets[e["a_page"]] == sorted([e["q_page"], nxt])        # Question, Next
        # index: Start + one row per card
        assert sorted(targets[0]) == sorted([man["cards"][0]["q_page"]] + [e["q_page"] for e in man["cards"]])
        assert targets[end] == [0]


def test_index_paginates_for_large_decks(tmp_path):
    d = Deck("Big", [Card(front=f"Question {i}", back=f"Answer {i}") for i in range(40)])
    rv = render_review(d, d.cards, tmp_path / "big.pdf", today=TODAY)
    man = json.loads(rv.manifest.read_text())
    assert man["cards"][0]["q_page"] == 3 and man["page_count"] == 3 + 80 + 1


def test_longest_valid_card_fits(tmp_path):
    from rmhub.deck import MAX_BACK, MAX_FRONT
    d = Deck("x", [Card(front=("Why " * 75)[:MAX_FRONT].strip(), back=("word " * 200)[:MAX_BACK].strip())])
    d.validate()
    render_review(d, d.cards, tmp_path / "max.pdf", today=TODAY)   # must not raise


def test_too_long_card_raises_instead_of_shrinking_below_16pt(tmp_path):
    d = Deck("x", [Card(front="q", back=("word " * 400).strip())])
    with pytest.raises(LayoutError):
        render_review(d, d.cards, tmp_path / "x.pdf", today=TODAY)


def test_grade_boxes_are_blank_and_present(review):
    rv, man = review
    res = read_grades(rv.pdf, rv.manifest)
    assert all(r.status == "unmarked" and max(r.ink) == 0 for r in res)
    with pymupdf.open(rv.pdf) as doc:
        text = doc[man["cards"][0]["a_page"]].get_text()
        for lab in L.GRADE_LABELS:
            assert lab in text


@pytest.mark.parametrize("style,color,width", [
    ("cross", (0.1, 0.1, 0.1), 2.0),        # ballpoint, black
    ("tick", (0.1, 0.3, 0.9), 1.5),         # blue fineliner
    ("cross", (0.55, 0.55, 0.55), 1.2),     # thin grey pencil
    ("highlight", (1.0, 0.92, 0.2), 0),     # yellow highlighter
])
def test_reads_one_mark_per_card(tmp_path, review, style, color, width):
    rv, man = review
    marked = tmp_path / "m.pdf"
    pen_mark(rv.pdf, marked, {0: [2], 1: [0], 2: [3], 3: [1]}, man, color=color, width=width, style=style)
    res = read_grades(marked, rv.manifest)
    assert [(r.status, r.grade) for r in res] == [
        ("graded", "good"), ("graded", "again"), ("graded", "easy"), ("graded", "hard")]


def test_unmarked_and_double_marked_are_reported_not_guessed(tmp_path, review):
    rv, man = review
    marked = tmp_path / "m.pdf"
    pen_mark(rv.pdf, marked, {0: [1, 2], 2: [0]}, man)
    res = read_grades(marked, rv.manifest)
    assert [r.status for r in res] == ["ambiguous", "unmarked", "graded", "unmarked"]
    assert res[0].grade is None and res[1].grade is None


def test_writing_elsewhere_does_not_count(tmp_path, review):
    rv, man = review
    doc = pymupdf.open(rv.pdf)
    for e in man["cards"]:
        for pno in (e["q_page"], e["a_page"]):
            p = doc[pno]
            for y in range(200, 420, 12):   # scribble answers over the middle of the page
                p.draw_line((40, y), (460, y + 8), color=(0, 0, 0), width=2)
    out = tmp_path / "scribble.pdf"
    doc.save(out)
    assert all(r.status == "unmarked" for r in read_grades(out, rv.manifest))


def test_finds_pages_after_insertions_and_rescaling(tmp_path, review):
    rv, man = review
    marked = tmp_path / "m.pdf"
    pen_mark(rv.pdf, marked, {0: [2], 3: [3]}, man)
    src = pymupdf.open(marked)
    out = pymupdf.open()
    out.new_page(width=600, height=800)                 # user inserted a blank page at the front
    for i in range(src.page_count):                     # export rescales every page by 1.25
        page = out.new_page(width=509 * 1.25, height=679 * 1.25)
        page.show_pdf_page(page.rect, src, i)
    p = tmp_path / "shifted.pdf"
    out.save(p)
    res = read_grades(p, rv.manifest)
    assert (res[0].grade, res[3].grade) == ("good", "easy")
    assert res[0].page == man["cards"][0]["a_page"] + 1


def test_missing_page_reported(tmp_path, review):
    rv, man = review
    doc = pymupdf.open(rv.pdf)
    doc.delete_page(man["cards"][1]["a_page"])
    p = tmp_path / "deleted.pdf"
    doc.save(p)
    assert read_grades(p, rv.manifest)[1].status == "missing"


def test_unicode_renders(tmp_path):
    d = Deck("Greek", [Card(front="What is ΔG° for a spontaneous reaction?", back="ΔG° < 0  (Gibbs free energy, kJ·mol⁻¹)")])
    rv = render_review(d, d.cards, tmp_path / "u.pdf", today=TODAY)
    with pymupdf.open(rv.pdf) as doc:
        assert "ΔG°" in doc[1].get_text() and "kJ·mol⁻¹" in doc[2].get_text()


def test_short_stroke_counts_but_stray_dot_does_not(tmp_path, review):
    rv, man = review
    pen_mark(rv.pdf, tmp_path / "s.pdf", {0: [2]}, man, style="stroke", color=(0.8, 0.1, 0.1))
    pen_mark(tmp_path / "s.pdf", tmp_path / "m.pdf", {1: [1]}, man, style="dot")
    res = read_grades(tmp_path / "m.pdf", rv.manifest)
    assert [(r.status, r.grade) for r in res[:2]] == [("graded", "good"), ("unmarked", None)]


def test_symbols_are_in_the_bundled_font():
    from reportlab.pdfbase import pdfmetrics
    from rmhub.render import fonts
    for f in fonts():
        glyphs = pdfmetrics.getFont(f).face.charToGlyph
        assert all(ord(c) in glyphs for c in "∝₀₁ₑΔμ²√∫∂≈≤⇒→∇·×π°")


def test_instructions_are_on_the_pages_and_clear_the_index(tmp_path):
    d = Deck("Big", [Card(front=f"Question {i}", back=f"Answer {i}") for i in range(14)])
    rv = render_review(d, d.cards, tmp_path / "r.pdf", today=TODAY)
    with pymupdf.open(rv.pdf) as doc:
        how = doc[0].search_for("Tap buttons with your finger")[0]
        assert max(ln["from"].y1 for ln in doc[0].get_links()) < how.y0
        assert "tap Answer with your finger" in doc[1].get_text() and "Mark ONE box" in doc[2].get_text()
        for page in list(doc)[:3]:
            assert all(b[2] <= L.PAGE_W - 20 for b in page.get_text("blocks"))
