"""Maths in text: typeset on every page, and as plain characters where that isn't possible."""
import json

import pymupdf
import pytest

from rmhub import ai, equations, pages, text
from rmhub.deck import Card, Deck
from rmhub.notebook import layout
from rmhub.render import render_review

from conftest import TODAY


def test_parts_keep_their_place_and_number():
    line = equations.typeset(r"\part{1}{\frac{a}{b}} + \frac{\part{2}{c}}{d}")
    whole = equations.typeset(r"{\frac{a}{b}} + \frac{{c}}{d}")
    assert [n for n, _ in line.pieces] == [1, 2] and line.box == pytest.approx(whole.box, abs=0.5)
    assert line.pieces[0][1][2] < line.pieces[1][1][0] and {s.part for s in line.shapes} == {0, 1, 2}


@pytest.mark.parametrize("tex", ["", r"\frac{a", r"\nonsense{x}", "a & b", "x" * 2000])
def test_bad_latex_is_an_error_and_never_crashes(tex):
    with pytest.raises(equations.EquationError):
        equations.typeset(tex)


@pytest.mark.parametrize("tex", [r"\vec{a}\cdot\nabla\mathbf{b}", r"\begin{pmatrix} 1 & 0 \\ 0 & 1 \end{pmatrix}", r"\sum_{n=1}^{\infty}\frac{1}{n^s}",
                                 r"\int_0^\infty e^{-x^2}\,dx", r"\begin{vmatrix} a & b \\ c & d \end{vmatrix}", r"\sqrt[3]{x}", r"\left[\frac{a}{b}\right]_0^1",
                                 r"\hat{n} \le \theta \Rightarrow 5\,\text{m/s}", r"\underbrace{a+b}_{c}", r"\begin{cases} 1 & x>0 \\ 0 & x<0 \end{cases}"])
def test_common_maths_can_be_typeset(tex):
    assert equations.typeset(tex).shapes and equations.as_characters(tex)


def test_money_and_unknown_maths_stay_as_text(tmp_path):
    pdf = pages.write_pdf("T", r"It costs $5 and then $10. A $\nonsense{x}$ stays, $\frac{a}{b}$ does not.", tmp_path / "a.pdf")
    with pymupdf.open(pdf) as doc:
        got = " ".join(doc[0].get_text().split())
    assert "costs $5 and then $10." in got and r"$\nonsense{x}$ stays" in got and "frac" not in got


def test_lines_make_room_for_tall_maths():
    st = pages._styles()["p"]
    short, tall = text.Para(text.with_maths("a $x$ b"), st), text.Para(text.with_maths(r"a $\frac{x}{y}$ b"), st)
    assert short.wrap(400, 900)[1] == pytest.approx(st.leading, abs=1.5) and tall.wrap(400, 900)[1] > 1.4 * st.leading
    wide = text.Para(text.with_maths("$" + "x" * 90 + "$"), st)
    wide.wrap(200, 900)
    assert wide._formulas()[0].width <= 200
    long = text.Para(text.with_maths(r"$aaaaaaaa = bbbbbbbbbbbb + \left(cccccc - dddddddd\right) - eeeeeeeeee$"), st)
    assert len(long._formulas()) == 4  # may break before = + and -, but not inside brackets


def test_latex_with_single_backslashes_survives_json():
    broken = '{"tex": "\\frac{\\partial f}{\\partial t} \\nabla \\theta \\rho", "body": "see $\\nu \\times \\beta$\\nnew line", "n": 1}'
    got = ai.extract_json(broken)
    assert got == {"tex": r"\frac{\partial f}{\partial t} \nabla \theta \rho", "body": "see $\\nu \\times \\beta$\nnew line", "n": 1}
    good = {"tex": r"\frac{a}{b} \\ \sigma", "body": "a\tb\n$\\nu$"}
    assert ai.extract_json(json.dumps(good)) == good


@pytest.mark.parametrize("tex, plain", [(r"\frac{\partial f}{\partial t}", "∂f/∂t"), ("x^2", "x²"), (r"\lambda_{xx} = -p", "λₓₓ = −p"), (r"\frac{a+b}{2}", "(a + b)/2"),
                                        (r"\part{1}{a} + b", "a + b"), (r"\vec{v}", "v\u20d7")])
def test_plain_characters(tex, plain):
    assert equations.as_characters(tex) == plain


def test_flashcards_and_notebooks(tmp_path):
    d = Deck("M", [Card(front=r"What is $\frac{dy}{dx}$?", back=r"$$\frac{\partial y}{\partial x} + \vec{a}\cdot\vec{b}$$")])
    rv = render_review(d, d.cards, tmp_path / "r.pdf", today=TODAY)
    with pymupdf.open(rv.pdf) as doc:
        assert "What is dy/dx?" in doc[0].get_text() and not any("$" in p.get_text() for p in doc)
    lines = [t for page in layout("T", "a $x^2$\n\n$$\\frac{a}{b}$$") for _, t in page]
    assert "a x²" in lines and "a/b" in lines


def test_a_split_paragraph_keeps_its_line_spacing():
    st = pages._styles()["p"]
    p = text.Para(text.with_maths("word " * 300 + r"$\frac{x}{y}$"), st)
    p.wrap(400, 300)
    first, second = p.split(400, 300)
    lines = len(first.blPara.lines)
    assert first.wrap(400, 300)[1] == pytest.approx(lines * st.leading, abs=1) and second._formulas()
    assert text.Para("word " * 60, st).split(400, 40) == []
