import pymupdf
import pytest

from rmhub import cli
from rmhub.planner import write_planner


@pytest.mark.parametrize("year,days,weeks", [(2027, 365, 53), (2028, 366, 53)])
def test_every_page_and_link(tmp_path, year, days, weeks):
    out = write_planner(year, tmp_path / "p.pdf")
    assert out.stat().st_size < 5_000_000
    with pymupdf.open(out) as doc:
        assert doc.page_count == 1 + 12 + weeks + days
        first_day = 1 + 12 + weeks
        titles = [p.get_text().split("\n")[0] for p in doc]
        assert titles[0] == str(year) and titles[1] == f"January {year}" and titles[first_day].endswith("1 January")
        assert titles[-1].endswith("31 December")
        reached = set()
        for p in doc:
            for l in p.get_links():
                assert 0 <= l["page"] < doc.page_count
                r = l["from"]
                assert r.x0 >= 0 and r.y0 >= 0 and r.x1 <= p.rect.x1 and r.y1 <= p.rect.y1
                reached.add(l["page"])
        assert reached == set(range(doc.page_count))
        # each day number in a month opens that very day
        for l in doc[3].get_links():
            if l["page"] >= first_day:
                n = doc[3].get_textbox(l["from"]).split()[0]
                assert titles[l["page"]].split()[1:] == [n, "March"]
        # no two tap targets overlap on the denser pages
        for n in (0, 1, 14, first_day + 40):
            rs = [l["from"] for l in doc[n].get_links()]
            assert not [1 for i, a in enumerate(rs) for b in rs[i + 1:] if (a & b).is_valid and (a & b).get_area() > 6]


def test_cli_uploads(tablet, isolated_home):
    url, server = tablet
    cli.main(["--url", url, "planner", "2027", "--upload"])
    assert server.uploads == ["Planner 2027.pdf"] and (isolated_home / "Planner 2027.pdf").exists()


def test_titles_never_touch_the_links(tmp_path):
    with pymupdf.open(write_planner(2027, tmp_path / "p.pdf")) as doc:
        for p in doc:
            top = [s for b in p.get_text("dict")["blocks"] for l in b.get("lines", []) for s in l["spans"] if s["bbox"][1] < 45]
            title = next(s for s in top if round(s["size"]) == 19)
            others = [s["bbox"][0] for s in top if round(s["size"]) != 19]
            assert min(others) - title["bbox"][2] >= 8, title["text"]
