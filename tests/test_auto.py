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
    seen = {"calls": []}

    def schtasks(*args):
        seen["calls"].append(args[0])
        if "/XML" in args:
            seen["raw"] = Path(args[args.index("/XML") + 1]).read_bytes()
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(auto, "_schtasks", schtasks)
    monkeypatch.setattr(sys, "executable", r"C:/R & D/.venv/Scripts/python.exe")
    monkeypatch.setenv("USERDOMAIN", "PC"); monkeypatch.setenv("USERNAME", "Sam")
    cli.main(["auto", "on", "--dest", "/my backups"])
    assert seen["calls"] == ["/End", "/Create", "/Run"]  # replaces the old task, and starts for a tablet that is already there
    assert seen["raw"][:2] in (b"\xff\xfe", b"\xfe\xff")
    t = ET.fromstring(seen["raw"])
    text = lambda path: t.find(path, NS).text
    assert text(".//t:Command").replace("\\", "/") == "C:/R & D/.venv/Scripts/pythonw.exe"
    assert text(".//t:Arguments") == '-m rmhub.cli backup --on-connect --dest "/my backups"'
    assert text(".//t:DisallowStartIfOnBatteries") == "false" and t.find(".//t:TimeTrigger", NS) is None
    assert text(".//t:ExecutionTimeLimit") == "PT0S" and text(".//t:MultipleInstancesPolicy") == "IgnoreNew"
    query = ET.fromstring(text(".//t:EventTrigger/t:Subscription"))
    assert "EventID=10000" in query.find(".//Select").text and query.find("Query").get("Path") == "Microsoft-Windows-NetworkProfile/Operational"
    assert text(".//t:LogonTrigger/t:UserId") == "PC\\Sam"  # without a user, Windows asks for administrator rights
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
    monkeypatch.setattr(auto, "kind", lambda: "connection")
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


@pytest.mark.parametrize("xml, code, kind, says", [
    ("<Task><EventTrigger>", 0, "connection", "each time the tablet connects"), ("<Task><TimeTrigger>", 0, "timer", "rmhub auto on"), ("", 1, None, "is off")])
def test_auto_tells_which_kind_is_active(monkeypatch, capsys, xml, code, kind, says):
    monkeypatch.setattr(auto, "_schtasks", lambda *a: subprocess.CompletedProcess(a, code, xml, ""))
    assert auto.kind() == kind and auto.is_on() == (code == 0)
    cli.main(["auto"])
    assert says in capsys.readouterr().out


class World:
    """A clock, and a tablet that is plugged in from one second to another and answers after a while."""

    def __init__(self, monkeypatch, plugged=(0, 0), answers=0):
        self.now, self.plugged, self.answers, self.tries, self.gave_up = 0, plugged, answers, [], 0
        monkeypatch.setattr(auto, "connected", lambda host: self.plugged[0] <= self.now < self.plugged[1])

    def sleep(self, s):
        self.now += s

    def backup(self):
        self.tries.append(self.now)
        return self.now >= self.answers

    def run(self):
        auto.on_connect("10.11.99.1", self.backup, lambda: setattr(self, "gave_up", self.gave_up + 1), self.sleep, lambda: self.now)
        return self


def test_one_backup_for_each_connection(monkeypatch):
    w = World(monkeypatch, plugged=(5, 5000)).run()
    assert len(w.tries) == 1 and w.tries[0] >= 5 and w.now >= 5000 and not w.gave_up  # stays until it is unplugged


def test_other_networks_cause_nothing(monkeypatch):
    w = World(monkeypatch).run()
    assert not w.tries and not w.gave_up and w.now <= 65


def test_a_sleeping_tablet_is_tried_for_a_while(monkeypatch):
    w = World(monkeypatch, plugged=(0, 9000), answers=130).run()
    assert 3 < len(w.tries) < 10 and not w.gave_up
    w = World(monkeypatch, plugged=(0, 9000), answers=99999).run()
    assert w.gave_up == 1 and 600 <= w.tries[-1] <= 640
    w = World(monkeypatch, plugged=(0, 100), answers=99999).run()
    assert not w.gave_up and w.tries[-1] < 100  # unplugged again


def test_connected_means_the_same_small_network():
    assert auto.connected("127.0.0.1") and not auto.connected("198.51.100.1")


def test_on_connect_backs_up_and_waits_for_other_commands(isolated_home, tablet, monkeypatch, capsys):
    url, server = tablet
    server.docs["a"] = {"name": "Note", "bytes": b"%PDF-1.4 x"}
    got = []
    monkeypatch.setattr(auto, "on_connect", lambda host, backup, give_up: got.extend((host, backup(), give_up())))
    with auto.tablet_lock(cli.home() / "tablet.lock", 0):
        cli.main(["--url", url, "backup", "--on-connect"])
    assert got[:2] == ["127.0.0.1", False] and "did not answer for 10 minutes" in cli.history().lines()[0]
    got.clear()
    cli.main(["--url", "http://127.0.0.1:9", "backup", "--on-connect"])
    assert got[1] is False
    got.clear()
    cli.main(["--url", url, "backup", "--on-connect"])
    assert got[1] is True and (cli.home() / "backup/index.json").exists()
