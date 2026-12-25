"""Explainers for handwritten notes, and the diagrams in them."""
import json

import pymupdf
import pytest

from rmhub import ai, cli, diagrams, explain
from rmhub.pages import WIDTH

from test_backup import tab  # noqa: F401  a tablet with folders
from test_inbox import Fake, notebook

ARROW = {"title": "Push", "caption": "It points right.", "items": [{"kind": "line", "points": [[0, 0], [2, 0]], "arrow": "end", "label": "F_{x}"}]}
REPLY = {"idea": "Forces change **motion**.", "terms": [{"term": "μ_{s}", "meaning": "Friction."}],
         "sections": [{"heading": "Why", "body": "Because x^{2}.", "diagram": ARROW}, {"heading": "Then", "body": "More.", "diagram": None}],
         "check": ["Line 2: says F = m;\nit is ma"]}
FINE = {"fixes": []}


def words(pdf):
    with pymupdf.open(pdf) as d:
        return " ".join("".join(p.get_text() for p in d).split())


@pytest.fixture
def ask(monkeypatch):
    def use(*replies):
        fake = Fake(*replies)
        monkeypatch.setattr(ai, "get_provider", lambda n: fake)
        return fake
    return use


@pytest.fixture
def note(isolated_home):
    lib = cli.home() / "backup/library/Maths"
    lib.mkdir(parents=True)
    notebook(lib / "Wave Motion.pdf", ["one", "", "three"])
    (cli.home() / "backup/index.json").write_text(json.dumps({"n1": {"path": "Maths/Wave Motion"}}))


def test_explains_a_note_and_shows_the_ai_its_drawings(note, ask, capsys):
    fake = ask(REPLY, FINE)
    cli.main(["explain", "wave motion", "--no-upload"])
    out = capsys.readouterr().out
    assert len(fake.calls[0][1]) == 2 and len(fake.calls[1][1]) == 1 and fake.calls[1][1][0].startswith(b"\x89PNG")
    assert "Check in your note: Line 2: says F = m; it is ma" in out
    text = words(cli.home() / "explainers/Wave Motion - explained.pdf")
    for part in ("Wave Motion, explained", "Forces change motion.", "Key terms", "Friction.", "Push", "It points right.", "More."):
        assert part in text
    assert "_{" not in text and "^{" not in text
    ask(REPLY, FINE)
    cli.main(["explain", "wave motion", "--no-upload"])  # an earlier explainer may have writing on it
    assert (cli.home() / "explainers/Wave Motion - explained 2.pdf").exists()


def test_corrections_are_used_only_if_they_can_be_drawn():
    bad = {"items": [{"kind": "blob"}]}
    three = lambda: explain.Explainer("t", "", [], [explain.Section(h, "b", d) for h, d in (("A", ARROW), ("B", bad), ("C", ARROW))], [])
    better = {**ARROW, "title": "Better"}
    ex = three()
    fake = Fake({"fixes": [{"number": 1, "figure": bad}, {"number": 2, "figure": better}, {"number": 3, "why": "misleading", "figure": None},
                           {"number": 9, "figure": better}, "x"]})
    explain.check_figures(fake, ex)
    assert "Figure 2 (diagram) could not be drawn: item 1 (blob): unknown kind 'blob'" in fake.calls[0][0] and len(fake.calls[0][1]) == 2
    assert [s.diagram for s in ex.sections] == [ARROW, better, None] and ex.dropped == ["C: misleading"]
    ex = three()
    explain.check_figures(Fake(ai.AIError("busy")), ex)
    assert [s.diagram for s in ex.sections] == [ARROW, None, ARROW] and len(ex.dropped) == 1


def test_reads_the_newest_note_and_lands_beside_it(tab, ask, monkeypatch, tmp_path, capsys):  # noqa: F811
    notebook(tmp_path / "n.pdf", ["fresh"])
    tab.add("f1", "Music"); tab.add("f2", "Chords & scales", "f1"); tab.add("n1", "Minor: chords", "f2", "x")
    plain = tab.respond
    tab.respond = lambda path: (200, (tmp_path / "n.pdf").read_bytes()) if path.endswith("/pdf") else plain(path)
    sent = []
    monkeypatch.setattr("rmhub.usb.USBTablet.upload", lambda self, pdf, folder_id=None: sent.append((pdf.name, folder_id)))
    ask(REPLY, FINE)
    cli.main(["--url", tab.url, "explain", "Minor: chords"])
    assert sent == [("Minor_ chords - explained.pdf", "f2")] and "in Music/Chords & scales" in capsys.readouterr().out


def test_without_the_tablet_it_uses_the_backup_and_saves_here(note, ask, capsys):
    ask(REPLY, FINE)
    cli.main(["--url", "http://127.0.0.1:9", "explain", "Wave Motion"])
    out = capsys.readouterr().out
    assert "not connected" in out and "Saved" in out and "Sent" not in out


@pytest.mark.parametrize("text, at, value", [("1 - t**2", 0.5, 0.75), ("-t^2", 3, -9), ("max(t, 2)*pi", 1, 2 * 3.141592653589793), ("1/t", 0, None),
                                             ("sqrt(t)", -1, None), ("t**0.5", -4, None), ("9**9**9**9", 1, None), ("0 < t < 1 or t > 5", 7, True)])
def test_formulas(text, at, value):
    got = diagrams.formula(text, "t")(at)
    assert got == (pytest.approx(value) if isinstance(value, float) else value)


@pytest.mark.parametrize("text", ["__import__('os')", "t.real", "open('x')", "[t]", "lambda: 1", "y", "t if t else 1", "'a'*9", "(" * 500, "", None, "sin(t=1)"])
def test_formulas_can_only_do_maths(text):
    with pytest.raises(diagrams.DiagramError):
        diagrams.formula(text, "t")


@pytest.mark.parametrize("spec, why", [
    ({}, "items"), ({"items": []}, "items"), ({"items": [{"kind": "line", "points": [[0, 0]]}]}, "at least 2"),
    ({"items": [{"kind": "line", "points": [[0, "a"], [1, 1]]}]}, "number"), ({"items": [{"kind": "circle", "at": [0, 0], "r": -1}]}, "above 0"),
    ({"items": [{"kind": "field", "u": "1", "v": "0"}]}, "range is missing"), ({"items": [{"kind": "text", "at": [0, 0], "text": "a", "color": "pink"}]}, "color"),
    ({"x": [0, 1], "y": [0, 1], "items": [{"kind": "field", "u": "0", "v": "0"}]}, "zero"), ({"x": [1, 0], "items": ARROW["items"]}, "min below max"),
    ({"items": [{"kind": "box", "at": [0, 0], "size": [1, 1], "text": "far too long for this box"}, {"kind": "line", "points": [[0, 0], [40, 0]]}]}, "does not fit"),
    ({"items": [{"kind": "curve", "x": "t", "y": "sqrt(-1-t)", "t": [0, 1]}]}, "no real values"),
])
def test_bad_descriptions_say_what_is_wrong(spec, why):
    with pytest.raises(diagrams.DiagramError, match=why):
        diagrams.picture(spec, WIDTH)


def test_a_flow_goes_round_a_body_and_loops_close():
    d = diagrams.Diagram({"x": [-4, 4], "y": [-2, 2], "items": [
        {"kind": "flow", "u": "1-(x**2-y**2)/(x**2+y**2)**2", "v": "-2*x*y/(x**2+y**2)**2", "where": "x**2+y**2 > 1", "starts": [[-4, 0.2]]}]}, WIDTH)
    pts = [((x - d.pad_l) / d.sx + d.x0, (y - d.pad_b) / d.sy + d.y0) for x, y in d._streamline(d.shapes[0], (-4.0, 0.2))]
    assert pts[-1][0] > 3.9 and all(x * x + y * y > 1 for x, y in pts)
    psi = [y * (1 - 1 / (x * x + y * y)) for x, y in pts]  # constant along an exact streamline
    assert max(psi) - min(psi) < 0.02
    loop = diagrams.Diagram({"x": [-2, 2], "y": [-2, 2], "items": [{"kind": "flow", "u": "-y", "v": "x", "starts": [[1, 0]]}]}, WIDTH)
    pts = loop._streamline(loop.shapes[0], (1.0, 0.0))
    assert pts[0] == pts[-1] and len(pts) > 50


def test_labels_do_not_cover_each_other():
    d = diagrams.Diagram({"items": [{"kind": "text", "at": [0, 0], "text": f"label {i}"} for i in range(5)]
                          + [{"kind": "line", "points": [[-3, -1], [3, 1]]}]}, WIDTH)
    from reportlab.pdfgen.canvas import Canvas
    d.drawOn(Canvas("", pagesize=(d.width, d.height)), 0, 0)
    b = d.taken
    assert len(b) == 5 and not any(p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3] for i, p in enumerate(b) for q in b[:i])


def test_a_long_section_with_a_diagram_still_fits():
    ex = explain.Explainer("Long", "", [], [explain.Section("S", "\n\n".join(["word " * 60] * 9), ARROW)], [])
    explain.render(ex, cli.home() / "long.pdf")


EQUATION = {"tex": r"\part{1}{m\vec{a}} = \part{2}{-\frac{\partial V}{\partial x}} + \part{3}{m g}",
            "parts": [{"name": "Motion", "meaning": "How $a$ grows."}, {"name": "Spring", "meaning": "A push.", "note": "page 2"}, {"name": "Gravity", "meaning": "A pull."}],
            "diagram": {"items": [{"kind": "line", "points": [[0, 0], [2, 0]], "arrow": "end", "label": "$V$", "part": 2},
                                  {"kind": "line", "points": [[1, 1], [1, 0.2]], "arrow": "end", "part": 3}]},
            "read": "{1:Mass times acceleration} equals {2:the spring} plus {3:the $g$ pull}.", "example": "$$a = \\frac{4}{2} = 2$$"}


def test_an_equation_is_built_up_part_by_part(tmp_path):
    blocks = explain.equation_blocks(EQUATION)
    assert len(blocks) == 5  # whole, three parts, example
    assert [f.focus for b in blocks for f in b if isinstance(f, explain.Equation)] == [None, 1, 2, 3, None]
    ex = explain.Explainer("E", "", [], [explain.Section("S", "Why.", None, EQUATION)], [])
    assert explain.check_figures(Fake(FINE), ex) == 0 and not ex.dropped
    text = words(explain.render(ex, tmp_path / "e.pdf"))
    for part in ("Motion", "Spring", "Gravity", "In your note: page 2", "the spring", "With numbers"):
        assert part in text
    assert "part{" not in text and "$" not in text


@pytest.mark.parametrize("change, why", [
    ({"tex": r"\part{1}{a} = b"}, "describes 3"), ({"tex": r"\part{1}{a} \part{2}{\nonsense} \part{3}{c}"}, "unknown LaTeX"),
    ({"tex": r"\part{1}{a \part{2}{b}} \part{3}{c}"}, "inside it"), ({"tex": None}, "as text"), ({"parts": ["x"]}, "name for each"),
    ({"diagram": {"items": [{"kind": "blob"}]}}, "unknown kind"), ({"diagram": {"items": [{"kind": "text", "at": [0, 0], "text": "a", "part": 9}]}}, "from 1 to 6"),
])
def test_a_faulty_equation_is_left_out_and_says_why(change, why):
    ex = explain.Explainer("E", "", [], [explain.Section("S", "Why.", None, {**EQUATION, **change})], [])
    explain.check_figures(Fake(FINE), ex)
    assert ex.sections[0].equation is None and why in ex.dropped[0]


def test_a_step_shows_earlier_parts_in_grey_and_hides_later_ones():
    d = diagrams.Diagram(EQUATION["diagram"], 200, upto=2)
    assert [s["part"] for s in d.shapes] == [2] and d.shapes[0]["label"] == "\u2777"
    d = diagrams.Diagram(EQUATION["diagram"], 200, upto=3)
    assert [(s["part"], s["color"]) for s in d.shapes] == [(2, "grey"), (3, "part 3")]


def _page_of(pdf, text):
    with pymupdf.open(pdf) as doc:
        return [n for n, p in enumerate(doc) if text in " ".join(p.get_text().split())]


@pytest.mark.parametrize("lines, fits", [(2, True), (3, False)])
def test_the_sentence_is_never_cut_and_stays_with_its_equation_if_it_can(tmp_path, lines, fits):
    tall = {"items": [{"kind": "line", "points": [[0, 0], [2, 0], [2, 2], [0, 2]], "close": True}, *EQUATION["diagram"]["items"]], "caption": "A caption. " * 12}
    read = "{1:Mass times acceleration " + "of the box " * 6 + "} equals {2:" + "the spring " * 12 + "} plus {3:" + "the pull " * 10 + "the very end}."
    ex = explain.Explainer("E", "", [], [explain.Section("A heading that is long enough to need two lines", "", None, {**EQUATION, "tex": [EQUATION["tex"]] * lines, "diagram": tall, "read": read})], [])
    pdf = explain.render(ex, tmp_path / "e.pdf")
    start, end, top = (_page_of(pdf, t) for t in ("Mass times acceleration", "the very end", "A heading that"))
    assert start == end != [] and (top == end) is fits


def test_parts_missing_from_the_picture_are_named(tmp_path):
    ex = explain.Explainer("E", "", [], [explain.Section("S", "", None, EQUATION)], [])
    assert "\u2776 is not in this picture" in words(explain.render(ex, tmp_path / "e.pdf"))


def test_colour_in_an_equation_picture_means_a_part():
    items = [{"kind": "circle", "at": [0, 0], "r": 1, "color": "green"}, {"kind": "line", "points": [[0, 0], [1, 0]], "color": "grey"}]
    assert [s["color"] for s in diagrams._shapes(items)] == ["green", "grey"]
    assert [s["color"] for s in diagrams._shapes(items + [{"kind": "line", "points": [[0, 0], [1, 0]], "part": 3}])] == ["black", "grey", "part 3"]


def test_a_label_does_not_cover_its_arrow_head():
    d = diagrams.Diagram({"items": [{"kind": "line", "points": [[-1.8, 1], [-0.2, 1]], "arrow": "end", "part": 3, "label": "far $x$"},
                                    {"kind": "line", "points": [[0, 0], [2, 0], [2, 2], [0, 2]], "close": True}]}, 450)
    d.drawOn(explain.Canvas("", pagesize=(d.width, d.height)), 0, 0)
    tip = d._at((-0.2, 1))
    assert all(not (x0 - 1 < tip[0] - dx < x1 + 1 and y0 - 1 < tip[1] + dy < y1 + 1) for x0, y0, x1, y1 in d.taken for dx in (0, 6, 12) for dy in (-5, 0, 5))


def test_the_closing_words_join_the_equation_page_or_move_whole(tmp_path):
    for words_, same in ((40, True), (110, False)):
        body = "Opening " + "word " * words_ + "closing."
        tall = {"items": [{"kind": "line", "points": [[0, 0], [2, 0], [2, 2], [0, 2]], "close": True}, *EQUATION["diagram"]["items"]], "caption": "A caption. " * 12}
        ex = explain.Explainer("E", "idea " * 300, [], [explain.Section("S", body, None, {**EQUATION, "tex": [EQUATION["tex"]] * 2, "diagram": tall})], [])
        pdf = explain.render(ex, tmp_path / "e.pdf")
        assert _page_of(pdf, "Opening") == _page_of(pdf, "closing.") != []
        assert (_page_of(pdf, "Opening") == _page_of(pdf, "A caption.")) is same
