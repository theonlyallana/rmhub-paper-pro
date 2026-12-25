"""Automatic backup: the Windows task, one command at a time, and the library page."""
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from rmhub import auto, cli
from rmhub.backup import Report
from rmhub.library import write_library

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def test_task_runs_on_battery_without_a_window(monkeypatch):
    seen = {}

    def schtasks(*args):
        if "/XML" in args:
            seen["raw"] = Path(args[args.index("/XML") + 1]).read_bytes()
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(auto, "_schtasks", schtasks)
    monkeypatch.setattr(sys, "executable", r"C:/R & D/.venv/Scripts/python.exe")
    monkeypatch.setenv("USERDOMAIN", "PC"); monkeypatch.setenv("USERNAME", "Sam")
    cli.main(["auto", "on", "--dest", "/my backups"])
    assert seen["raw"][:2] in (b"\xff\xfe", b"\xfe\xff")
    t = ET.fromstring(seen["raw"])
    text = lambda path: t.find(path, NS).text
    assert text(".//t:Command").replace("\\", "/") == "C:/R & D/.venv/Scripts/pythonw.exe"
    assert text(".//t:Arguments") == '-m rmhub.cli backup --if-connected --dest "/my backups"'
    assert text(".//t:DisallowStartIfOnBatteries") == "false" and text(".//t:Interval") == "PT10M"
    assert text(".//t:UserId") == "PC\\Sam" and text(".//t:RunLevel") == "LeastPrivilege"


def test_refused_task_is_reported(monkeypatch):
    monkeypatch.setattr(auto, "_schtasks", lambda *a: subprocess.CompletedProcess(a, 1, "", "ERROR: Access is denied."))
    with pytest.raises(SystemExit, match="Access is denied"):
        cli.main(["auto", "on"])


def test_commands_take_turns(tmp_path, capsys):
    lock = tmp_path / "x.lock"
    with auto.tablet_lock(lock, 0):
        with pytest.raises(auto.Busy):
            with auto.tablet_lock(lock, 0):
                pass
    held = threading.Event()

    def hold():
        with auto.tablet_lock(lock, 0):
            held.set()
            time.sleep(0.7)
    t = threading.Thread(target=hold); t.start(); held.wait()
    with auto.tablet_lock(lock, 5):
        pass
    t.join()
    assert "Waiting for another" in capsys.readouterr().out


def test_scheduled_backup_gives_way_quietly(isolated_home, tablet):
    url, server = tablet
    with auto.tablet_lock(cli.home() / "tablet.lock", 0):
        cli.main(["--url", url, "backup", "--if-connected"])
    assert not (cli.home() / "backup").exists()


def test_status_tells_what_happened(isolated_home, monkeypatch, capsys):
    monkeypatch.setattr(auto, "is_on", lambda: True)
    cli.main(["--url", "http://127.0.0.1:9", "backup", "--if-connected"])
    cli.main(["auto"])
    assert "No backup has finished yet" in capsys.readouterr().out
    cli.history().record(Report(new=["Uni/A"], unchanged=4, failed={"Big": "too large"}))
    cli.main(["auto"])
    out = capsys.readouterr().out
    assert "is on" in out and "6 documents" in out and "Uni/A" in out and "NOT SAVED: Big (too large)" in out
    cli.history().record(error="disk full")
    cli.main(["auto"])
    assert "stopped: disk full" in capsys.readouterr().out


def test_library_page_is_newest_first_and_safe(tmp_path):
    pdf = tmp_path / "library/R&D #1/50% <b>.pdf"
    pdf.parent.mkdir(parents=True); pdf.write_bytes(b"%PDF")
    page = write_library(tmp_path, {
        "1": {"path": "Old", "modified": "2025-01-02T10:00:00.000Z", "deleted": "x"},
        "2": {"path": "R&D #1/50% <b>", "modified": "2026-01-02T10:00:00.000Z"},
        "3": {"path": "No date", "modified": ""}}, datetime(2026, 12, 25, 9, 5)).read_text(encoding="utf-8")
    assert 'href="library/R%26D%20%231/50%25%20%3Cb%3E.pdf"' in page and "50% &lt;b&gt;" in page
    assert page.index("50% &lt;b&gt;") < page.index("Old") < page.index("No date")
    assert "3 notes. Backed up 25 Dec 2026, 09:05." in page and "deleted on the tablet" in page
