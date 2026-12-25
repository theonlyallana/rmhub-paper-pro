import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pymupdf
import pytest

from rmhub.deck import Card, Deck

TODAY = date(2026, 12, 2)


@pytest.fixture
def deck():
    return Deck(name="Thermodynamics", cards=[
        Card(front="State the first law of thermodynamics.", back="ΔU = Q − W: internal energy change equals heat added minus work done by the system.", id="c1"),
        Card(front="What is the SI unit of entropy?", back="Joules per kelvin (J/K).", id="c2"),
        Card(front="Define an adiabatic process.", back="A process with no heat transfer (Q = 0).", id="c3"),
        Card(front="What does the Carnot efficiency depend on?", back="Only the hot and cold reservoir temperatures: η = 1 − Tc/Th.", id="c4"),
    ])


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("RMHUB_HOME", str(tmp_path / "home"))
    for k in ("ANTHROPIC_API_KEY", "XAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path / "home"


def pen_mark(pdf_in: Path, pdf_out: Path, marks: dict[int, list[int]], manifest: dict,
             color=(0.1, 0.1, 0.1), width=2.0, style="cross") -> None:
    """Simulate the tablet's export: draw vector pen strokes into grade boxes.
    marks = {card_index: [box_index, ...]}"""
    doc = pymupdf.open(pdf_in)
    for k, boxes in marks.items():
        entry = manifest["cards"][k]
        page = doc[entry["a_page"]]
        r = page.rect
        for b in boxes:
            f = entry["boxes"][b]
            x0, y0 = f[0] * r.width, f[1] * r.height
            x1, y1 = f[2] * r.width, f[3] * r.height
            if style == "cross":
                page.draw_line((x0 + 6, y0 + 6), (x1 - 6, y1 - 6), color=color, width=width)
                page.draw_line((x0 + 6, y1 - 6), (x1 - 6, y0 + 6), color=color, width=width)
            elif style == "stroke":  # the short vertical line that a real review missed
                x = (x0 + x1) / 2
                page.draw_line((x, y0 + 13), (x, y1 - 13), color=color, width=width)
            elif style == "dot":
                page.draw_circle(((x0 + x1) / 2, (y0 + y1) / 2), 1.2, color=color, fill=color)
            elif style == "tick":
                page.draw_polyline([(x0 + 8, (y0 + y1) / 2), ((x0 + x1) / 2, y1 - 8), (x1 - 6, y0 + 6)], color=color, width=width)
            elif style == "highlight":
                page.draw_rect(pymupdf.Rect(x0 + 4, y0 + 10, x1 - 4, y1 - 10), color=None, fill=color, fill_opacity=0.5)
    doc.save(pdf_out)


class FakeTablet(BaseHTTPRequestHandler):
    docs: dict = {}
    uploads: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        import json
        if self.path.rstrip("/") == "/documents":
            body = json.dumps([{"ID": i, "VissibleName": d["name"], "Type": "DocumentType"} for i, d in self.docs.items()]).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(body)
        elif self.path.startswith("/download/") and self.path.endswith("/pdf"):
            doc_id = self.path.split("/")[2]
            if doc_id not in self.docs:
                self.send_response(404); self.end_headers(); return
            self.send_response(200); self.send_header("content-type", "application/pdf"); self.end_headers()
            self.wfile.write(self.docs[doc_id]["bytes"])
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        import email.parser, email.policy
        if self.path != "/upload" or self.headers.get("Origin") is None:
            self.send_response(403); self.end_headers(); return
        n = int(self.headers["content-length"])
        raw = b"content-type: " + self.headers["content-type"].encode() + b"\r\n\r\n" + self.rfile.read(n)
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw)
        for part in msg.iter_parts():
            if part.get_param("name", header="content-disposition") == "file":
                fname = part.get_filename()
                data = part.get_payload(decode=True)
                doc_id = f"id{len(self.docs) + 1}"
                self.docs[doc_id] = {"name": Path(fname).stem, "bytes": data}
                self.uploads.append(fname)
        self.send_response(201); self.end_headers()


@pytest.fixture
def tablet():
    FakeTablet.docs, FakeTablet.uploads = {}, []
    srv = HTTPServer(("127.0.0.1", 0), FakeTablet)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}", FakeTablet
    srv.shutdown()
