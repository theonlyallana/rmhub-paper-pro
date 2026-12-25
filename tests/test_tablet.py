"""Folder management and restore points, against a simulated tablet: its real shell scripts on a real folder."""
import json
import os
import shutil
import subprocess
import uuid
import zipfile
from datetime import datetime

import pymupdf
import pytest

from rmhub import cli, restorepoint, tablet
from rmhub.backup import Backup

pytestmark = pytest.mark.skipif(os.name == "nt", reason="runs the tablet's shell scripts")
SH = [shutil.which("busybox"), "sh"] if shutil.which("busybox") else ["sh"]  # the tablet's shell is BusyBox


class Shell:
    """Runs what would go over SSH here. systemctl only writes down what it was asked."""

    def __init__(self, root):
        self.root, self.dir, self.log = root, root / "xochitl", root / "log"
        self.dir.mkdir(parents=True)
        (root / "bin").mkdir()
        ctl = root / "bin/systemctl"
        ctl.write_text(f'#!/bin/sh\necho "$1" >> {self.log}\n[ "$1" = stop ] && [ -x {root}/on-stop ] && {root}/on-stop\nexit 0\n')
        ctl.chmod(0o755)

    def run(self, script, data=b""):
        env = {**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}"}
        r = subprocess.run([*SH, "-c", script], input=data, capture_output=True, env=env)
        if r.returncode == 3:
            raise tablet.Changed("changed")
        if r.returncode:
            raise tablet.TabletError(r.stderr.decode())
        return r.stdout

    def tablet(self):
        return tablet.Tablet(self, str(self.dir), str(self.root / "incoming"))

    def add(self, name, parent="", folder=False, pages=1):
        i = str(uuid.uuid4())
        kind = "CollectionType" if folder else "DocumentType"
        (self.dir / f"{i}.metadata").write_text(json.dumps({"visibleName": name, "parent": parent, "type": kind, "lastModified": "5"}))
        ids = [str(uuid.uuid4()) for _ in range(pages)]
        if not folder:  # the real tablet keeps only .metadata for a folder
            (self.dir / f"{i}.content").write_text(json.dumps({"fileType": "notebook", "cPages": {"pages": [{"id": p} for p in ids]}}))
            (self.dir / i).mkdir()
            for p in ids:
                (self.dir / i / f"{p}.rm").write_bytes(os.urandom(50))
        return i

    def paths(self):
        return [p for _, p, _ in self.tablet().read().walk()]

    def snapshot(self):
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}


@pytest.fixture
def sim(tmp_path, monkeypatch):
    s = Shell(tmp_path / "tablet")
    monkeypatch.setattr(cli, "open_tablet", s.tablet)
    return s


@pytest.fixture
def full(sim):
    uni = sim.add("Uni", folder=True)
    maths = sim.add("R&D 'maths'", uni, folder=True)
    sim.add("Empty", folder=True)
    sim.add("Ideas/Drafts")
    sim.add("Notes $(x) é", maths, pages=3)
    sim.add("Optics", uni)
    return sim


def test_move_rename_make_and_trash(full, capsys):
    before = full.snapshot()
    cli.main(["move", "Ideas_Drafts", "Uni/Optics", "--to", "Filed/2026"])
    assert full.paths() == ["Empty", "Filed", "Filed/2026", "Filed/2026/Ideas_Drafts", "Filed/2026/Optics",
                            "Uni", "Uni/R&D 'maths'", "Uni/R&D 'maths'/Notes $(x) é"]
    cli.main(["rename", "Uni/R&D 'maths'", "Maths"])
    cli.main(["trash", "Empty"])
    assert "Uni/Maths/Notes $(x) é" in full.paths() and "Empty" not in full.paths()
    after = full.snapshot()
    assert set(before) <= set(after)  # nothing is ever deleted
    assert all(after[k] == v for k, v in before.items() if not k.endswith(".metadata"))
    assert full.log.read_text().split() == ["stop", "start"] * 3  # once per command
    cli.main(["tree"])
    assert "    Ideas/Drafts" in capsys.readouterr().out


def test_undo_steps_back(full):
    before = full.paths()
    cli.main(["move", "Uni/Optics", "--to", "New"])
    cli.main(["rename", "Uni", "University"])
    cli.main(["undo"])
    cli.main(["undo"])
    assert full.paths() == before
    with pytest.raises(SystemExit, match="nothing to undo"):
        cli.main(["undo"])


@pytest.mark.parametrize("args, why", [
    (["move", "Uni", "--to", "Uni/R&D 'maths'"], "into itself"),
    (["move", "Nope", "--to", "Uni"], "nothing called"),
    (["rename", "Uni/Optics", "R&D 'maths'"], "already has"),
    (["rename", "Uni/Optics", " "], "can't be empty"),
])
def test_bad_requests_change_nothing(full, args, why):
    before = full.snapshot()
    with pytest.raises(SystemExit, match=why):
        cli.main(args)
    assert full.snapshot() == before and not full.log.exists()


def test_two_notes_with_one_name_are_not_guessed_at(full):
    full.add("Optics", next(i for i, p, _ in full.tablet().read().walk() if p == "Uni"))
    with pytest.raises(SystemExit, match="2 things"):
        cli.main(["trash", "Uni/Optics"])


def test_edit_made_on_the_tablet_meanwhile_is_kept(full):
    i = full.tablet().read().find("Uni/Optics")
    hook = full.root / "on-stop"  # the app saves an open note as it stops, the first time only
    hook.write_text(f'#!/bin/sh\nrm {hook}\nsed -i \'s/"lastModified": "5"/"lastModified": "9"/\' {full.dir}/{i}.metadata\n')
    hook.chmod(0o755)
    cli.main(["move", "Uni/Optics", "--to", "/"])
    m = json.loads((full.dir / f"{i}.metadata").read_text())
    assert m["parent"] == "" and m["lastModified"] == "9"
    assert full.log.read_text().split() == ["stop", "start"] * 2


def test_app_starts_again_after_a_failure(full):
    i = full.tablet().read().find("Uni")
    with pytest.raises(tablet.TabletError, match="already on the tablet"):
        full.tablet().put({f"{i}.metadata": b"{}"})
    assert full.log.read_text().split() == ["stop", "start"] and "Uni" in full.paths()


def back_up(sim, dest):
    """What a finished backup of the simulated tablet leaves on the PC."""
    b, tree = Backup(dest), sim.tablet().read()
    for i, path, _ in tree.walk():
        if tree.is_folder(i):
            b.folders[i] = {"name": tree.name(i), "parent": tree.items[i]["parent"]}
            continue
        f = b.library / f"{path}.rmdoc"
        f.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(f, "w") as z:
            for p in [sim.dir / f"{i}.metadata", sim.dir / f"{i}.content", *(sim.dir / i).iterdir()]:
                z.write(p, p.relative_to(sim.dir))
        with pymupdf.open() as d:
            for _ in (sim.dir / i).iterdir():
                d.new_page()
            d.save(f.with_suffix(".pdf"))
        b.index[i] = {"path": path}
    return b


def test_wipe_and_restore_everything(full, tmp_path, capsys):
    paths, files = full.paths(), full.snapshot()
    point = tmp_path / "p.zip"
    info = restorepoint.create(back_up(full, tmp_path / "b"), point, datetime(2026, 12, 25))
    assert len(info["documents"]) == 3 and len(info["folders"]) == 3
    shutil.rmtree(full.dir); full.dir.mkdir()
    cli.main(["restore-all", str(point)])
    assert "Put back 3 notes and 3 folders" in capsys.readouterr().out
    assert full.paths() == paths
    folder_files = {f"{i}.metadata" for i in info["folders"]}
    now = full.snapshot()
    assert set(now) == set(files) and all(now[k] == files[k] for k in files if k not in folder_files)
    log = full.log.read_text()
    cli.main(["restore-all", str(point)])  # safe to run again
    assert full.log.read_text() == log and "3 notes were already there" in capsys.readouterr().out


def test_restore_leaves_what_is_on_the_tablet_alone(full, tmp_path):
    point = tmp_path / "p.zip"
    restorepoint.create(back_up(full, tmp_path / "b"), point)
    cli.main(["rename", "Uni/Optics", "Newer"])
    before = full.snapshot()
    cli.main(["restore-all", str(point)])
    assert full.snapshot() == before


@pytest.mark.parametrize("harm, why", [("page", "2 pages in the notebook but 3"), ("cut", "damaged|zip"), ("folder", "folder is not in")])
def test_no_restore_point_from_an_unsound_backup(full, tmp_path, harm, why):
    b = back_up(full, tmp_path / "b")
    i, e = next((i, e) for i, e in b.index.items() if "Notes" in e["path"])
    f = b.library / f"{e['path']}.rmdoc"
    if harm == "page":
        with zipfile.ZipFile(f) as z:
            inside = {n: z.read(n) for n in z.namelist()}
        c = json.loads(inside[f"{i}.content"]); c["cPages"]["pages"].pop(); inside[f"{i}.content"] = json.dumps(c)
        with zipfile.ZipFile(f, "w") as z:
            for n, d in inside.items():
                z.writestr(n, d)
    elif harm == "cut":
        f.write_bytes(f.read_bytes()[:200])
    else:
        b.folders.clear()
    with pytest.raises(tablet.TabletError, match=why):
        restorepoint.create(b, tmp_path / "p.zip")
    assert not (tmp_path / "p.zip").exists()


def test_damaged_restore_point_is_refused(full, tmp_path):
    (tmp_path / "p.zip").write_bytes(b"PK nope")
    with pytest.raises(SystemExit, match="not a usable"):
        cli.main(["restore-all", str(tmp_path / "p.zip")])


def test_without_setup_it_says_what_to_do():
    with pytest.raises(SystemExit, match="rmhub tablet-setup"):
        cli.main(["tree"])


def test_restore_one_note_brings_only_its_folders(full, tmp_path, capsys):
    b = back_up(full, tmp_path / "b")
    restorepoint.create(b, tmp_path / "p.zip")
    shutil.rmtree(full.dir); full.dir.mkdir()
    cli.main(["restore-all", str(tmp_path / "p.zip"), "--only", "Uni/Optics"])
    assert full.paths() == ["Uni", "Uni/Optics"]
    with pytest.raises(SystemExit, match="no note called"):
        cli.main(["restore-all", str(tmp_path / "p.zip"), "--only", "Nope"])
    cli.main(["restore-all", str(tmp_path / "p.zip")])
    assert len(full.paths()) == 6 and "STOP" not in capsys.readouterr().out


def test_older_copy_on_the_tablet_is_named(full, tmp_path, capsys):
    restorepoint.create(back_up(full, tmp_path / "b"), tmp_path / "p.zip")
    i = full.tablet().read().find("Uni/Optics")
    m = full.dir / f"{i}.metadata"
    m.write_text(m.read_text().replace('"5"', '"4"'))
    cli.main(["restore-all", str(tmp_path / "p.zip")])
    assert "STOP: the tablet holds an older copy of these, which was left alone: Uni/Optics" in capsys.readouterr().out


def test_check_changes_nothing(full, capsys):
    before = full.snapshot()
    cli.main(["tablet-check"])
    out = capsys.readouterr().out
    assert "Folder: {" in out and "Note: {" in out and ".metadata" in out and "Ideas" not in out
    assert full.snapshot() == before and "stop" not in full.log.read_text()


def test_verify_tells_edited_damaged_and_missing_apart(full, tmp_path, capsys):
    point = tmp_path / "p.zip"
    restorepoint.create(back_up(full, tmp_path / "b"), point)
    before = full.snapshot()
    cli.main(["verify", str(point)])
    assert "3 notes are identical" in capsys.readouterr().out and full.snapshot() == before
    ids = {p: i for i, p, _ in full.tablet().read().walk()}
    page = next((full.dir / ids["Uni/Optics"]).iterdir())
    page.write_bytes(b"")  # what a crash before the disk was written leaves
    with pytest.raises(SystemExit, match="not complete"):
        cli.main(["verify", str(point)])
    assert "DAMAGED: Uni/Optics" in capsys.readouterr().out
    m = full.dir / f"{ids['Uni/Optics']}.metadata"
    m.write_text(m.read_text().replace('"5"', '"6"'))
    c = full.dir / f"{ids['Ideas_Drafts']}.content"
    c.write_text(json.dumps({**json.loads(c.read_text()), "zoom": 2}))  # rewritten on opening
    cli.main(["verify", str(point)])
    out = capsys.readouterr().out
    assert "2 notes are identical" in out and "changed on the tablet since then: Uni/Optics" in out
    (full.dir / f"{ids['Ideas_Drafts']}.metadata").unlink()
    with pytest.raises(SystemExit):
        cli.main(["verify", str(point)])
    assert "MISSING: Ideas_Drafts" in capsys.readouterr().out


@pytest.mark.parametrize("finished", [True, False])
def test_connection_that_drops_while_files_are_put_in_place(full, tmp_path, monkeypatch, finished):
    point = tmp_path / "p.zip"
    restorepoint.create(back_up(full, tmp_path / "b"), point)
    paths = full.paths()
    shutil.rmtree(full.dir); full.dir.mkdir()
    monkeypatch.setattr(tablet.time, "sleep", lambda s: None)
    monkeypatch.setattr(tablet.Tablet._wait_until_done, "__defaults__", (0.2,))
    real, drops = full.run, []

    def run(script, data=b""):
        if "systemctl stop" in script and len(drops) < 1 + (not finished):
            drops.append(1)
            if finished:
                real(script, data)
            raise tablet.Lost("dropped")
        return real(script, data)
    monkeypatch.setattr(full, "run", run)
    if finished:
        cli.main(["restore-all", str(point)])
        assert full.paths() == paths
    else:
        with pytest.raises(SystemExit, match="run the same command again"):
            cli.main(["restore-all", str(point)])
        monkeypatch.setattr(full, "run", real)
        cli.main(["restore-all", str(point)])
        assert full.paths() == paths


def test_reorganised_notes_are_neither_missing_nor_put_back_twice(full, tmp_path, capsys):
    point = tmp_path / "p.zip"
    restorepoint.create(back_up(full, tmp_path / "b"), point)
    cli.main(["move", "Uni/Optics", "Ideas_Drafts", "--to", "New/Inner"])
    cli.main(["rename", "New/Inner/Optics", "Optics basics"])
    cli.main(["rename", "Uni", "University"])
    cli.main(["trash", "Empty"])
    before = full.snapshot()
    cli.main(["verify", str(point)])
    cli.main(["restore-all", str(point)])
    out = capsys.readouterr().out
    assert "3 notes are identical" in out and "Nothing is missing" in out and "Put back 0 notes and 0 folders" in out
    assert full.snapshot() == before
