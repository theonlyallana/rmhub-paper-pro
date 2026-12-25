"""Worked-problem practice, marking and the mistake log."""
import json
from pathlib import Path

import pymupdf
import pytest

from rmhub import ai, cli, practice

from test_inbox import Fake
from test_learn import notes  # noqa: F401  (a backup with "Maths/Wave Motion")

LONG = "A plate moves at U = 2 m/s over a film of thickness h = 1 mm with viscosity μ = 0.1 Pa·s. " * 5


def problems(*retries):
    return {"title": "Shear flow", "problems": [
        {"question": f"Q{k}: {LONG if k == 1 else 'find the stress τ.'}", "skill": f"skill {k}", "steps": ["τ = μU/h", "τ = 200 Pa"],
         "answer": "200 Pa", "retries": r} for k, r in enumerate(retries, 1)]}


def result(k, verdict, **kw):
    wrong = verdict in ("partly", "wrong")
    return {"problem": k, "verdict": verdict, "steps": [{"wrote": "τ = μh/U", "mark": "wrong" if wrong else "right", "note": ""},
            {"wrote": "τ = 5", "mark": "follows" if wrong else "right", "note": ""}],
            "first_error": "Line 1: the ratio is upside down" if wrong else "", "lesson": "Shear rate is U/h" if wrong else "", "feedback": "OK.", **kw}


@pytest.fixture
def lab(tablet, notes, tmp_path):  # noqa: F811
    url, server = tablet

    def write(*page_numbers, extra=None):
        i, d = next((i, d) for i, d in reversed(server.docs.items()) if d["name"].startswith("Practice") and "marked" not in d["name"])
        doc = pymupdf.open(stream=d["bytes"])
        if extra is not None:
            p = doc.new_page(extra, width=509, height=679)
            p.insert_text((50, 200), "extra working on a page I added", fontsize=20)
        for n in page_numbers:
            doc[n].draw_polyline([(60, 500), (75, 530), (90, 500), (105, 530), (160, 500)], width=2)
        d["bytes"] = doc.tobytes()

    def run(*args):
        cli.main(["--url", url, *args])
    return run, notes, write, server


def text(server, part):
    d = next(d for d in reversed(server.docs.values()) if part in d["name"])
    return " ".join(" ".join(p.get_text() for p in pymupdf.open(stream=d["bytes"])).split())


def test_practise_mark_retry_and_close(lab, capsys):
    run, use, write, server = lab
    fake = use(problems(None, None, None))
    run("practice", "viscous flow", "-n", "3")
    sheet = text(server, "Practice Shear flow")
    assert "Problem 3 of 3, more working" in sheet and "200 Pa" not in sheet and "μU/h" not in sheet  # no solutions on it
    assert fake.calls[0][1] is None

    write(0, 1, 2)  # both pages of problem 1, first page of problem 2
    fake = use({"problems": [result(1, "wrong"), result(2, "correct")]})
    capsys.readouterr()
    run("mark")
    prompt, images = fake.calls[0]
    assert len(images) == 3 and "Problem 1, pictures 1 to 2" in prompt and "Problem 2, picture 3" in prompt
    out = capsys.readouterr().out
    assert "1. Not right yet: Line 1: the ratio" in out and "1 problems still to do" in out and "Open mistakes: 1" in out
    page = text(server, "marked")
    assert "Where it went wrong: Line 1" in page and "✗ τ = μh/U" in page and "→ τ = 5" in page and "1. τ = μU/h" in page

    fake = use()
    run("mark")  # marked problems are not sent again
    assert not fake.calls and "nothing new written yet" in capsys.readouterr().out

    run("mistakes", "--upload")
    assert "Remember: Shear rate is U/h" in text(server, "Mistake log")

    mid = cli.practice_log().open()[0]["id"]
    fake = use(problems(mid))
    import time; time.sleep(1.1)
    run("practice", "--mistakes")
    assert f"id {mid}" in fake.calls[0][0] and "Write 1 problems" in fake.calls[0][0] and "find the stress" in fake.calls[0][0]
    write(0)
    use({"problems": [result(1, "partly")]})
    run("mark")
    [m] = cli.practice_log().open()
    assert m["id"] == mid and m["times"] == 2
    use(problems(mid)); time.sleep(1.1)
    run("practice", "--mistakes")
    write(0)
    use({"problems": [result(1, "correct")]})
    run("mark")
    capsys.readouterr()
    run("mistakes"); run("practice", "--mistakes")
    assert capsys.readouterr().out.count("No open mistakes") == 2


def test_your_own_note_is_used_unless_told_not_to(lab, capsys):
    run, use, _, _ = lab
    fake = use(problems(None))
    run("practice", "Wave Motion", "-n", "1")
    assert len(fake.calls[0][1]) == 2 and "Using 2 pages of your note 'Maths/Wave Motion'" in capsys.readouterr().out
    fake = use(problems(None))
    run("practice", "Wave Motion", "-n", "1", "--no-note", "--no-upload")
    assert fake.calls[0][1] is None


def test_page_added_on_the_tablet_counts_for_the_problem_before_it(lab):
    run, use, write, _ = lab
    use(problems(None, None))
    run("practice", "flow", "-n", "2")
    write(0, extra=2)
    fake = use({"problems": [result(1, "correct")]})
    run("mark")
    assert len(fake.calls[0][1]) == 2 and "Problem 2" not in fake.calls[0][0]


def test_failed_or_unreadable_marking_changes_nothing(lab, capsys):
    run, use, write, server = lab
    use(problems(None))
    run("practice", "flow", "-n", "1")
    write(0)
    use({"problems": []})
    with pytest.raises(SystemExit, match="did not mark every problem"):
        run("mark")
    use({"problems": [result(1, "unreadable")]})
    run("mark")
    assert "could not be read" in capsys.readouterr().out and not cli.practice_log().entries
    assert practice.sheets(cli.practice_dir())[0].waiting == [0]


def test_a_wrong_prepared_solution_is_owned_up_to(lab):
    run, use, write, server = lab
    use(problems(None))
    run("practice", "flow", "-n", "1")
    write(0)
    use({"problems": [result(1, "correct", solution_error="The film is 2 mm, so 100 Pa.")]})
    run("mark")
    assert "The prepared solution had a mistake: The film is 2 mm" in text(server, "marked") and not cli.practice_log().open()


def test_flashcard_mistakes_are_in_the_same_log(lab, deck, capsys):
    from conftest import TODAY
    from rmhub import grading
    run, _, _, _ = lab
    deck.save(cli.deck_path("Thermo"))
    log = grading.MistakeLog(cli.mistakes_path("Thermo"))
    log.add([grading.Verdict("c2", "wrong", "J", ["per kelvin"], "")], TODAY)
    assert "## Flashcards: Thermodynamics" in cli.all_mistakes() and "per kelvin" in cli.all_mistakes()


def test_bad_replies_and_arguments(lab):
    run, use, _, server = lab
    use({"problems": [{"question": "no solution"}]})
    with pytest.raises(SystemExit, match="no usable problems"):
        run("practice", "flow")
    with pytest.raises(SystemExit, match="say what to practise"):
        run("practice")
    assert not server.uploads and not practice.sheets(cli.practice_dir())
