"""Word documents: a faithful PDF through Word or LibreOffice, or only the text as Markdown.

read_docx keeps headings, paragraphs, lists and tables. left_out says what it could not keep.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _text(p: ET.Element) -> str:
    out = []
    for e in p.iter():
        if e.tag == W + "t":
            out.append(e.text or "")
        elif e.tag in (W + "tab", W + "br"):
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _paragraph(p: ET.Element) -> str:
    text, props = _text(p), p.find(W + "pPr")
    if not text or props is None:
        return text
    style = props.find(W + "pStyle")
    name = (style.get(W + "val") if style is not None else "") or ""
    if m := re.fullmatch(r"(?i)heading ?(\d)", name):
        return "#" * min(int(m[1]), 6) + " " + text
    if name.lower() == "title":
        return "# " + text
    num = props.find(W + "numPr")
    if num is not None or name.lower().startswith("list"):
        level = num.find(W + "ilvl") if num is not None else None
        return "  " * int(level.get(W + "val", 0) if level is not None else 0) + "- " + text
    return text


def read_docx(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise ValueError(f"{Path(path).name} is not a Word document that can be read") from e
    out = []
    for e in body if body is not None else []:
        if e.tag == W + "p":
            out.append(_paragraph(e))
        elif e.tag == W + "tbl":
            rows = [[" ".join(filter(None, map(_text, c.iter(W + "p")))).replace("|", "/") for c in r.findall(W + "tc")]
                    for r in e.findall(W + "tr")]
            out.append("\n".join("| " + " | ".join(r) + " |" for r in rows if r))
    return "\n\n".join(filter(None, out))


def left_out(path: Path) -> list[str]:
    """What read_docx drops, e.g. ["12 pictures or diagrams", "3 equations"]."""
    with zipfile.ZipFile(path) as z:
        doc = ET.fromstring(z.read("word/document.xml"))
    tags = [e.tag.rpartition("}")[2] for e in doc.iter()]
    # Word writes a newer drawing a second time, as a "pict", inside a Fallback for old versions
    old = sum(e.tag.rpartition("}")[2] in ("pict", "object") for f in doc.iter() if f.tag.endswith("}Fallback") for e in f.iter())
    pictures = tags.count("drawing") + tags.count("pict") + tags.count("object") - old
    return [f"{n} {one if n == 1 else many}" for n, one, many in (
        (pictures, "picture or diagram", "pictures or diagrams"), (tags.count("oMath"), "equation", "equations")) if n]


# A separate, hidden Word, which opens a copy read-only with macros off. The password only
# makes a protected document fail at once instead of asking in a window nobody can see.
_WORD = """$ErrorActionPreference = 'Stop'
$w = New-Object -ComObject Word.Application
try {
  $w.Visible = $false; $w.DisplayAlerts = 0; $w.AutomationSecurity = 3
  $d = $w.Documents.Open($env:RMHUB_DOCX, $false, $true, $false, 'none')
  $d.ExportAsFixedFormat($env:RMHUB_PDF, 17)
  $d.Close(0)
} finally { $w.Quit(0) }"""


def to_pdf(src: Path, out: Path) -> bool:
    """Have Word, or else LibreOffice, make the PDF, so it looks as it does there. False if neither can."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        doc, pdf = Path(d) / "document.docx", Path(d) / "document.pdf"
        shutil.copyfile(src, doc)
        ways = []
        if os.name == "nt":
            ways.append((["powershell", "-NoProfile", "-NonInteractive", "-Command", _WORD],
                         {**os.environ, "RMHUB_DOCX": str(doc), "RMHUB_PDF": str(pdf)}))
        if office := shutil.which("soffice"):
            ways.append(([office, "--headless", f"-env:UserInstallation={(Path(d) / 'profile').as_uri()}",
                          "--convert-to", "pdf", "--outdir", d, str(doc)], None))
        for cmd, env in ways:
            try:
                subprocess.run(cmd, env=env, capture_output=True, timeout=300)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if pdf.exists() and pdf.read_bytes()[:5] == b"%PDF-":
                shutil.copyfile(pdf, out)
                return True
    return False
