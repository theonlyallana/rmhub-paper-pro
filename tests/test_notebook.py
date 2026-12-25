"""Editable notebooks and Word import."""
import io
import json
import zipfile

import pytest
from rmscene import read_blocks
from rmscene.scene_items import ParagraphStyle as S
from rmscene.scene_stream import RootTextBlock
from rmscene.text import TextDocument

from rmhub import ai, cli
from rmhub.notebook import _index, write_notebook
from rmhub.pages import parse
from rmhub.word import read_docx

from test_inbox import ANSWER, MD, Fake


def read(path):
    """[(style, text), ...] per page, in the tablet's page order."""
    z = zipfile.ZipFile(path)
    meta = json.loads(z.read(next(n for n in z.namelist() if n.endswith(".metadata"))))
    name = next(n for n in z.namelist() if n.endswith(".content"))
    content = json.loads(z.read(name))
    out = []
    for p in sorted(content["cPages"]["pages"], key=lambda p: p["idx"]["value"]):
        blocks = list(read_blocks(io.BytesIO(z.read(f"{name[:-8]}/{p['id']}.rm"))))
        text = next(b.value for b in blocks if isinstance(b, RootTextBlock))
        out.append([(x.style.value, str(x)) for x in TextDocument.from_scene_item(text).contents])
    assert content["pageCount"] == len(out) == len(z.namelist()) - 2
    return meta, out


def test_styles_land_on_the_right_lines(tmp_path):
    meta, pages = read(write_notebook("My notes", MD, tmp_path / "n.rmdoc"))
    assert meta["visibleName"] == "My notes" and meta["parent"] == ""
    first = [x for x in pages[0] if x[1]]
    assert first == [
        (S.HEADING, "My notes"), (S.PLAIN, "Intro with bold, soft and code & <tags>."), (S.HEADING, "Steps"),
        (S.PLAIN, "1. First"), (S.PLAIN, "2. Second"), (S.BULLET2, "nested"), (S.CHECKBOX, "tick me"),
        (S.CHECKBOX_CHECKED, "done"), (S.BULLET, "Quantity: Speed; Symbol: v₀"), (S.PLAIN, "v = u + at")]
    assert [x for x in pages[1] if x[1]] == [(S.BOLD, "Answers"), (S.PLAIN, "All of them ∝ x.")]


def test_long_text_is_split_and_complete(tmp_path):
    md = "\n\n".join(f"Paragraph {i} " + "word " * 40 for i in range(300))
    _, pages = read(write_notebook("Long", md, tmp_path / "l.rmdoc"))
    text = [t for p in pages for _, t in p if t.startswith("Paragraph")]
    assert len(pages) > 26 and [int(t.split()[1]) for t in text] == list(range(300))


def test_page_keys_sort_and_empty_text_works(tmp_path):
    keys = [_index(k) for k in range(702)]
    assert keys == sorted(set(keys))
    _, pages = read(write_notebook("Empty", "", tmp_path / "e.rmdoc"))
    assert pages == [[(S.HEADING, "Empty")]]


def docx(path):
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p = lambda t, pr="": f"<w:p>{'<w:pPr>' + pr + '</w:pPr>' if pr else ''}<w:r><w:t>{t}</w:t></w:r></w:p>"
    li = lambda n: f'<w:numPr><w:ilvl w:val="{n}"/><w:numId w:val="1"/></w:numPr>'
    cell = lambda t: f"<w:tc>{p(t)}</w:tc>"
    body = (p("Report", '<w:pStyle w:val="Heading1"/>') + p("Hello &amp; welcome") + p("one", li(0)) + p("two", li(1)) + "<w:p/>"
            + f"<w:tbl><w:tr>{cell('A')}{cell('B')}</w:tr><w:tr>{cell('1')}{cell('2')}</w:tr></w:tbl>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{body}</w:body></w:document>")
    return path


def test_word_document(tmp_path):
    assert parse(read_docx(docx(tmp_path / "r.docx"))) == [
        ("heading", 1, "Report"), ("para", "Hello & welcome"), ("bullet", 0, "one"), ("bullet", 1, "two"),
        ("table", [["A", "B"], ["1", "2"]])]
    (tmp_path / "bad.docx").write_bytes(b"nope")
    with pytest.raises(ValueError, match="not a Word document"):
        read_docx(tmp_path / "bad.docx")


def test_cli_notebook_options(tmp_path, tablet, monkeypatch):
    url, server = tablet
    cli.main(["--url", url, "send", str(docx(tmp_path / "r.docx")), "--notebook"])
    cli.main(["--url", url, "send", str(tmp_path / "r.docx")])
    monkeypatch.setattr(ai, "get_provider", lambda n: Fake(ANSWER))
    cli.main(["--url", url, "make", "x", "--notebook"])
    assert server.uploads == ["r.rmdoc", "r.pdf", "Entropy summary.rmdoc"]
    (tmp_path / "p.pdf").write_bytes(b"%PDF")
    with pytest.raises(SystemExit, match="not p.pdf"):
        cli.main(["--url", url, "send", str(tmp_path / "p.pdf"), "--notebook"])


def picture_docx(path):
    """A document with a picture, an equation, and a drawing that Word also stores in its old form."""
    import io
    from PIL import Image
    png = io.BytesIO(); Image.new("RGB", (300, 200), (255, 0, 0)).save(png, "PNG")
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
          'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
          'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"')
    draw = ('<w:drawing><wp:inline><wp:extent cx="2857500" cy="1905000"/><wp:docPr id="1" name="p"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="p"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rId1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="2857500" cy="1905000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>')
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{rel}"><Relationship Id="rId1" Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", f'<Relationships xmlns="{rel}"><Relationship Id="rId1" Type="{office}/image" Target="media/a.png"/></Relationships>')
        z.writestr("word/media/a.png", png.getvalue())
        z.writestr("word/document.xml", f'<w:document {ns}><w:body><w:p><w:r><w:t>Before</w:t></w:r></w:p><w:p><w:r>{draw}</w:r></w:p>'
                   '<w:p><m:oMath><m:r><m:t>x=1</m:t></m:r></m:oMath></w:p>'
                   f'<w:p><w:r><mc:AlternateContent><mc:Choice Requires="wps">{draw}</mc:Choice><mc:Fallback><w:pict/></mc:Fallback></mc:AlternateContent></w:r></w:p></w:body></w:document>')
    return path


def test_text_only_copy_says_what_it_left_out(tablet, tmp_path, monkeypatch, capsys):
    from rmhub import word
    url, server = tablet
    f = picture_docx(tmp_path / "r.docx")
    assert word.left_out(f) == ["2 pictures or diagrams", "1 equation"]
    monkeypatch.setattr(word, "to_pdf", lambda *a: False)
    cli.main(["--url", url, "send", str(f)])
    assert "Left out of r.docx: 2 pictures or diagrams, 1 equation. Word could not" in capsys.readouterr().out
    cli.main(["--url", url, "send", str(f), "--notebook"])
    assert "A notebook holds only text" in capsys.readouterr().out


def test_word_is_asked_first_and_never_sees_the_original(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from rmhub import word
    seen = {}

    def run(cmd, env, **k):
        seen.update(cmd=cmd, src=env["RMHUB_DOCX"])
        open(env["RMHUB_PDF"], "wb").write(b"%PDF-1.7")
    monkeypatch.setattr(word, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(word.subprocess, "run", run)
    f = picture_docx(tmp_path / "My report.docx")
    assert word.to_pdf(f, tmp_path / "o.pdf") and (tmp_path / "o.pdf").read_bytes() == b"%PDF-1.7"
    assert seen["cmd"][0] == "powershell" and seen["src"] != str(f)


@pytest.mark.skipif(not __import__("shutil").which("soffice"), reason="needs LibreOffice")
def test_pictures_survive_in_the_pdf(tmp_path, monkeypatch):
    import shutil
    import pymupdf
    from rmhub import word
    monkeypatch.undo()
    assert word.to_pdf(picture_docx(tmp_path / "r.docx"), tmp_path / "o.pdf")
    with pymupdf.open(tmp_path / "o.pdf") as d:
        assert "Before" in d[0].get_text() and sum(len(p.get_images()) for p in d) >= 1
