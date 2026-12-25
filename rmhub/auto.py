"""Automatic backup on Windows: a scheduled task that runs each time the tablet connects.

By USB the tablet is a small network of its own, and Windows notes every network that connects in an event log.
The task starts on that note. It ends at once, without a trace, if the network is not the tablet's.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .deck import write_atomic

TASK = "rmhub backup"
CONNECTED = """<QueryList><Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"><Select Path="Microsoft-Windows-NetworkProfile/Operational">\
*[System[Provider[@Name='Microsoft-Windows-NetworkProfile'] and EventID=10000]]</Select></Query></QueryList>"""
ADDRESS_WAIT = 60    # seconds for the PC to get its address on the tablet's network
ANSWER_WAIT = 600    # seconds to keep trying a tablet that is asleep or locked


class Busy(RuntimeError):
    pass


@contextmanager
def tablet_lock(path: Path, wait: float):
    """Let one rmhub command use the tablet at a time.

    The tablet puts an upload in whichever folder was listed last, so a backup running in the
    background could otherwise send another command's file to the wrong place.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        end, told = time.monotonic() + wait, False
        while not _try_lock(f):
            if time.monotonic() >= end:
                raise Busy("another rmhub command is using the tablet; try again when it has finished")
            if not told:
                print("Waiting for another rmhub command to finish with the tablet...", flush=True)
                told = True
            time.sleep(0.5)
        try:
            yield
        finally:
            _unlock(f)


if os.name == "nt":
    import msvcrt

    def _try_lock(f) -> bool:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(f) -> bool:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(f) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)


class History:
    """When the backup last looked for the tablet, and what it last did. Shown by `rmhub auto`."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def record(self, report=None, error: str = "") -> None:
        """report is a backup.Report; with neither argument, the tablet was not connected."""
        now = datetime.now().isoformat(sep=" ", timespec="minutes")
        self.data["checked"] = now
        if error:
            self.data["last"] = {"when": now, "error": error}
        elif report:
            names = report.new + report.updated
            self.data["last"] = {"when": now, "documents": len(names) + report.unchanged + len(report.failed), "failed": report.failed}
            if names:
                self.data["changed"] = {"when": now, "names": names}
        write_atomic(self.path, json.dumps(self.data, indent=2, ensure_ascii=False))

    def lines(self) -> list[str]:
        last, out = self.data.get("last"), []
        if not last:
            return ["No backup has finished yet"]
        if last.get("error"):
            return [f"Last backup, {last['when']}, stopped: {last['error']}"]
        out.append(f"Last backup: {last['when']}, {last['documents']} documents on the tablet")
        if self.data["checked"] != last["when"]:
            out.append(f"Last looked for the tablet: {self.data['checked']}, not connected")
        for x, why in last["failed"].items():
            out.append(f"  NOT SAVED: {x} ({why})")
        if self.data.get("changed"):
            out.append(f"Last change saved: {self.data['changed']['when']}")
            out += [f"  {x}" for x in self.data["changed"]["names"][:10]]
        return out


def connected(host: str) -> bool:
    """Is this PC on the tablet's own network? Sends nothing: it only asks which address the PC would use."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((host, 80))
            return s.getsockname()[0].rpartition(".")[0] == host.rpartition(".")[0]
        except OSError:
            return False


def on_connect(host: str, backup, give_up, sleep=time.sleep, clock=time.monotonic) -> None:
    """Back up once for this connection. backup() is False if the tablet did not answer yet.

    Then stay, doing nothing, until the tablet is unplugged. Windows starts no second copy of the task
    meanwhile, so another network that connects does not cause another backup.
    """
    end = clock() + ADDRESS_WAIT
    while not connected(host):
        if clock() >= end:
            return  # some other network
        sleep(3)
    end = clock() + ANSWER_WAIT
    while not backup():
        if clock() >= end:
            give_up()
            break
        sleep(20)
        if not connected(host):
            return
    while connected(host):
        sleep(2)


def task_xml(python: Path, args: str, user: str) -> str:
    """When a network connects or the user signs in, on battery too, with no window. No administrator rights needed."""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Copies changed notes from the reMarkable tablet to this PC when it is plugged in. Turn off with: rmhub auto off</Description>
  </RegistrationInfo>
  <Triggers>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>{escape(CONNECTED)}</Subscription>
    </EventTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(python))}</Command>
      <Arguments>{escape(args)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    if os.name != "nt":
        raise SystemExit("rmhub auto works on Windows. On macOS or Linux, run this from cron: rmhub backup --if-connected")
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace")


def turn_on(dest: str | None) -> None:
    pythonw = Path(sys.executable).with_name("pythonw.exe")  # the Python without a window
    args = "-m rmhub.cli backup --on-connect"
    if dest:
        args += f' --dest "{Path(dest).resolve()}"'
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    with tempfile.TemporaryDirectory() as d:
        xml = Path(d) / "task.xml"
        xml.write_text(task_xml(pythonw, args, user), encoding="utf-16")
        _schtasks("/End", "/TN", TASK)  # one that is waiting for the tablet to be unplugged
        r = _schtasks("/Create", "/F", "/TN", TASK, "/XML", str(xml))
    if r.returncode:
        raise SystemExit(f"error: Windows did not accept the task: {(r.stderr or r.stdout).strip()}")
    _schtasks("/Run", "/TN", TASK)  # the tablet may be plugged in already


def turn_off() -> None:
    _schtasks("/End", "/TN", TASK)
    r = _schtasks("/Delete", "/F", "/TN", TASK)
    if r.returncode and is_on():
        raise SystemExit(f"error: {(r.stderr or r.stdout).strip()}")


def kind() -> str | None:
    """"connection", "timer" for the task of an rmhub before 0.14, or None if automatic backup is off."""
    r = _schtasks("/Query", "/TN", TASK, "/XML")
    return None if r.returncode else "connection" if "<EventTrigger" in r.stdout.replace("\0", "") else "timer"


def is_on() -> bool:
    return kind() is not None
