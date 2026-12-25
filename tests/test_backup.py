"""Versioned backup over the USB web interface."""
import io
import json
import threading
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from rmhub import cli
from rmhub.backup import Backup, safe_name
from rmhub.usb import USBError, USBTablet


def rmdoc(text, when=(2026, 1, 1, 0, 0, 0)):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(zipfile.ZipInfo("page.rm", when), text)
    return b.getvalue()


class Tablet:
    """items: id -> dict(name, parent, folder?, text, mod). Counts downloads; can break formats."""
    def __init__(self):
        self.items, self.downloads, self.broken, self.zip_time = {}, [], set(), (2026, 1, 1, 0, 0, 0)

    def add(self, id, name, parent=None, text=None, mod="t1"):
        self.items[id] = dict(name=name, parent=parent, text=text, mod=mod)

    def respond(self, path):
        parts = path.strip("/").split("/")
        if parts[0] == "documents":
            parent = parts[1] if len(parts) > 1 else None
            out = []
            for i, d in self.items.items():
                if d["parent"] == parent:
                    e = {"ID": i, "VissibleName": d["name"], "Type": "CollectionType" if d["text"] is None else "DocumentType"}
                    if d["mod"]:
                        e["ModifiedClient"] = d["mod"]
                    out.append(e)
            return 200, json.dumps(out).encode()
        _, i, fmt = parts
        self.downloads.append((i, fmt))
        if (i, fmt) in self.broken:
            return 500, b""
        text = self.items[i]["text"]
        return 200, rmdoc(text, self.zip_time) if fmt == "rmdoc" else b"%PDF-1.7 " + text.encode()


@pytest.fixture
def tab():
    t = Tablet()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            code, body = t.respond(self.path)
            self.send_response(code); self.send_header("content-length", str(len(body))); self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t.url = f"http://127.0.0.1:{srv.server_port}"
    yield t
    srv.shutdown()


def run(tab, dest, hour=1, **kw):
    return Backup(dest).run(USBTablet(tab.url), now=datetime(2026, 12, 25, hour), **kw)


def pdf(dest, rel):
    return (dest / "library" / f"{rel}.pdf").read_bytes().decode()[9:]


def test_nested_folders_both_formats_then_skips_unchanged(tab, tmp_path):
    tab.add("f1", "Uni"); tab.add("f2", "Thermo", "f1")
    tab.add("d1", "Notes", "f2", "entropy"); tab.add("d2", "Ideas", None, "rover")
    rep = run(tab, tmp_path)
    assert sorted(rep.new) == ["Ideas", "Uni/Thermo/Notes"] and not rep.failed
    assert pdf(tmp_path, "Uni/Thermo/Notes") == "entropy"
    assert zipfile.ZipFile(tmp_path / "library/Uni/Thermo/Notes.rmdoc").read("page.rm") == b"entropy"
    tab.downloads.clear()
    assert run(tab, tmp_path, 2).unchanged == 2 and tab.downloads == []
    assert not (tmp_path / ".incoming").exists()


def test_change_keeps_old_version(tab, tmp_path):
    tab.add("d1", "Notes", None, "v1"); run(tab, tmp_path, 1)
    tab.add("d1", "Notes", None, "v2", "t2"); assert run(tab, tmp_path, 2).updated == ["Notes"]
    tab.add("d1", "Notes", None, "v3", "t3"); run(tab, tmp_path, 3)
    assert pdf(tmp_path, "Notes") == "v3"
    old = sorted((tmp_path / "versions/d1").glob("*.pdf"))
    assert [p.name for p in old] == ["20261225-010000.pdf", "20261225-020000.pdf"]
    assert [p.read_bytes()[9:] for p in old] == [b"v1", b"v2"]


def test_no_modified_time_compares_content(tab, tmp_path):
    tab.add("d1", "Notes", None, "v1", mod=None); run(tab, tmp_path, 1)
    tab.zip_time = (2026, 6, 6, 0, 0, 0)  # same content, re-zipped
    assert run(tab, tmp_path, 2).unchanged == 1 and not (tmp_path / "versions").exists()
    tab.add("d1", "Notes", None, "v2", mod=None)
    assert run(tab, tmp_path, 3).updated == ["Notes"]


def test_deleted_on_tablet_is_kept_and_name_reuse_does_not_overwrite(tab, tmp_path):
    tab.add("aaaaaaaa-1", "Notes", None, "old"); run(tab, tmp_path)
    del tab.items["aaaaaaaa-1"]
    tab.add("bbbbbbbb-2", "Notes", None, "new")
    assert run(tab, tmp_path, 2).deleted == ["Notes"]
    assert pdf(tmp_path, "Notes") == "old" and pdf(tmp_path, "Notes (bbbbbbbb)") == "new"
    assert run(tab, tmp_path, 3).deleted == []


def test_rename_swap_and_duplicate_names(tab, tmp_path):
    tab.add("aaaaaaaa-1", "A", None, "one"); tab.add("bbbbbbbb-2", "B", None, "two"); run(tab, tmp_path)
    tab.items["aaaaaaaa-1"]["name"], tab.items["bbbbbbbb-2"]["name"] = "B", "A"
    for h in (2, 3):
        run(tab, tmp_path, h)
    assert pdf(tmp_path, "B") == "one" and pdf(tmp_path, "A") == "two"
    assert len(list((tmp_path / "library").glob("*.pdf"))) == 2
    tab.add("cccccccc-3", "A", None, "three"); run(tab, tmp_path, 4)
    assert pdf(tmp_path, "A") == "two" and pdf(tmp_path, "A (cccccccc)") == "three"


def test_one_failure_does_not_stop_the_rest_and_is_retried(tab, tmp_path):
    tab.add("d1", "Huge", None, "big"); tab.add("d2", "Small", None, "s")
    tab.broken = {("d1", "pdf")}
    rep = run(tab, tmp_path)
    assert list(rep.failed) == ["Huge"] and rep.new == ["Small"]
    assert (tmp_path / "library/Huge.rmdoc").exists()  # the editable copy was still saved
    tab.broken = set()
    assert not run(tab, tmp_path, 2).failed and pdf(tmp_path, "Huge") == "big"
    assert not (tmp_path / "versions").exists()


def test_failed_update_keeps_previous_copy(tab, tmp_path):
    tab.add("d1", "Notes", None, "v1"); run(tab, tmp_path)
    tab.add("d1", "Notes", None, "v2", "t2"); tab.broken = {("d1", "pdf"), ("d1", "rmdoc")}
    assert run(tab, tmp_path, 2).failed and pdf(tmp_path, "Notes") == "v1"
    tab.broken = set()
    assert run(tab, tmp_path, 3).updated == ["Notes"]


def test_lost_backup_file_is_fetched_again(tab, tmp_path):
    tab.add("d1", "Notes", None, "v1"); run(tab, tmp_path)
    (tmp_path / "library/Notes.pdf").unlink()
    run(tab, tmp_path, 2)
    assert pdf(tmp_path, "Notes") == "v1"


@pytest.mark.parametrize("raw,safe", [("a/b: c?", "a_b_ c_"), ("CON", "_CON"), ("..", "_"), ("", "_"), ("Week 1.", "Week 1"), ("Δ notes", "Δ notes")])
def test_safe_names(raw, safe):
    assert safe_name(raw) == safe


def test_names_cannot_escape_the_backup_folder(tab, tmp_path):
    tab.add("f1", ".."); tab.add("d1", "../../evil", "f1", "x"); run(tab, tmp_path / "b")
    assert all((tmp_path / "b") in p.parents for p in tmp_path.rglob("*.pdf"))


def test_cli(tab, tmp_path, capsys):
    tab.add("d1", "Notes", None, "v1")
    cli.main(["--url", tab.url, "backup", "--dest", str(tmp_path / "out")])
    assert "1 new, 0 updated" in capsys.readouterr().out
    off = ["--url", "http://127.0.0.1:9", "backup", "--dest", str(tmp_path / "off")]
    cli.main(off + ["--if-connected"])
    with pytest.raises(SystemExit, match="USB web interface"):
        cli.main(off)
    assert not (tmp_path / "off").exists()


def test_folder_emptied_by_a_move_is_removed(tmp_path):
    from rmhub.backup import Backup
    b = Backup(tmp_path)
    (b.library / "Old/Inner").mkdir(parents=True)
    (b.library / "Kept").mkdir()
    (b.library / "Kept/n.pdf").write_bytes(b"x")
    b._remove_empty_folders()
    assert [p.name for p in b.library.iterdir()] == ["Kept"]


def test_folders_are_recorded_even_when_empty(tab, tmp_path):
    tab.add("f1", "Uni / 1"); tab.add("f2", "Inner", "f1")
    tab.add("d", "Note", text="x")
    run(tab, tmp_path)
    assert json.loads((tmp_path / "folders.json").read_text()) == {
        "f1": {"name": "Uni / 1", "parent": ""}, "f2": {"name": "Inner", "parent": "f1"}}


def test_full_backup_keeps_the_good_copy_when_the_tablet_returns_other_content(tab, tmp_path):
    tab.add("d", "Note", text="good")
    run(tab, tmp_path)
    good = (tmp_path / "library/Note.rmdoc").read_bytes()
    tab.add("d", "Note", text="")  # the same time on the tablet
    run(tab, tmp_path, hour=2, full=True)
    assert [p.read_bytes() for p in (tmp_path / "versions/d").glob("*.rmdoc")] == [good]
