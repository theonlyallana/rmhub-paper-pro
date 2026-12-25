"""Versioned local backup of every document on the tablet.

  <dest>/library/<tablet folders>/<name>.pdf     latest copy, readable anywhere
  <dest>/library/<tablet folders>/<name>.rmdoc   latest copy, editable, can go back on a tablet
  <dest>/versions/<document id>/<time>.*         older copies
  <dest>/Library.html                            every note on one page, to browse and filter
  <dest>/index.json                              what was saved, and when
  <dest>/folders.json                            the tablet's folders, empty ones too

Backups only ever add: a document deleted on the tablet stays in the library, and a
changed one is copied to versions/ before it is replaced. The tablet is only read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .deck import write_atomic
from .library import write_library
from .usb import USBError, USBTablet

FORMATS = ("rmdoc", "pdf")
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


@dataclass
class Report:
    new: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    deleted: list[str] = field(default_factory=list)      # newly gone from the tablet; copies kept
    failed: dict[str, str] = field(default_factory=dict)  # path on tablet -> reason


def safe_name(name: str) -> str:
    """A tablet name as a file or folder name that Windows, macOS and Linux all accept."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:100].strip().rstrip(". ")
    return f"_{s}" if not s or _RESERVED.match(s) else s


def walk(tablet: USBTablet, folders: dict | None = None) -> list[tuple[dict, str]]:
    """Every document with its folder path, e.g. (item, "Uni/Thermo"). Also fills folders, {id: {name, parent}}."""
    found, todo, seen = [], [(None, "")], set()
    while todo:
        folder_id, path = todo.pop()
        for item in tablet.list(folder_id):
            if item["ID"] in seen:
                continue
            seen.add(item["ID"])
            if item.get("Type") == "CollectionType":
                name = safe_name(item.get("VissibleName", ""))
                if folders is not None:
                    folders[item["ID"]] = {"name": item.get("VissibleName", ""), "parent": folder_id or ""}
                todo.append((item["ID"], f"{path}/{name}" if path else name))
            else:
                found.append((item, path))
    return found


def _fingerprint(files: dict[str, Path]) -> str:
    """Identity of the content. A .rmdoc is a zip, so ignore the times stored in it."""
    h = hashlib.sha256()
    if "rmdoc" in files:
        with zipfile.ZipFile(files["rmdoc"]) as z:
            for i in sorted(z.infolist(), key=lambda i: i.filename):
                h.update(f"{i.filename}:{i.CRC}:{i.file_size}\n".encode())
        return "rmdoc:" + h.hexdigest()
    h.update(files["pdf"].read_bytes())
    return "pdf:" + h.hexdigest()


def _content(rmdoc: Path) -> dict[str, int]:
    """What is written in a document, without the .metadata that changes each time it is opened."""
    try:
        with zipfile.ZipFile(rmdoc) as z:
            return {i.filename: i.CRC for i in z.infolist() if not i.filename.endswith(".metadata")}
    except (OSError, zipfile.BadZipFile):
        return {}


class Backup:
    def __init__(self, dest: Path):
        self.dest = Path(dest)
        self.library = self.dest / "library"
        self.index_path = self.dest / "index.json"
        self.index: dict[str, dict] = {}
        self.folders: dict[str, dict] = {}  # as of the last run() of this object
        if self.index_path.exists():
            self.index = json.loads(self.index_path.read_text(encoding="utf-8"))

    def _save_index(self) -> None:
        write_atomic(self.index_path, json.dumps(self.index, indent=2, ensure_ascii=False))

    def _file(self, rel: str, fmt: str) -> Path:
        return self.library / f"{rel}.{fmt}"

    def _choose_path(self, doc_id: str, folder: str, name: str) -> str:
        """The library path for a document, never one that another file already uses."""
        base = f"{folder}/{safe_name(name)}" if folder else safe_name(name)
        own = self.index.get(doc_id, {}).get("path")
        for rel in (base, f"{base} ({doc_id[:8]})"):
            if rel == own or not any(self._file(rel, f).exists() for f in FORMATS):
                return rel
        return f"{base} ({doc_id})"

    def _relocate(self, entry: dict, rel: str) -> None:
        """Follow a rename or move made on the tablet."""
        if entry["path"] == rel:
            return
        for f in FORMATS:
            src = self._file(entry["path"], f)
            if src.exists():
                dst = self._file(rel, f)
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
        entry["path"] = rel

    def _remove_empty_folders(self) -> None:
        """Folders left behind when their notes were moved on the tablet."""
        for d in sorted((p for p in self.library.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            try:
                d.rmdir()  # only ever succeeds on an empty folder
            except OSError:
                pass

    def run(self, tablet: USBTablet, now: datetime | None = None, full: bool = False,
            progress=lambda done, total, label: None) -> Report:
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        folders: dict[str, dict] = {}
        docs = walk(tablet, folders)  # fails before anything is touched if the tablet is unplugged
        rep = Report()
        self.folders = folders
        write_atomic(self.dest / "folders.json", json.dumps(folders, indent=2, ensure_ascii=False))
        try:
            for n, (item, folder) in enumerate(docs, 1):
                name = item.get("VissibleName", "")
                label = f"{folder}/{name}" if folder else name
                progress(n, len(docs), label)
                try:
                    self._one(tablet, item, folder, label, stamp, full, rep)
                except (USBError, OSError, zipfile.BadZipFile) as e:
                    rep.failed[label] = str(e)
                self._save_index()
            present = {item["ID"] for item, _ in docs}
            for doc_id, entry in self.index.items():
                if doc_id not in present and not entry.get("deleted"):
                    entry["deleted"] = stamp
                    rep.deleted.append(entry["path"])
            self._save_index()
            self._remove_empty_folders()
            write_library(self.dest, self.index, now or datetime.now())
        finally:
            shutil.rmtree(self.dest / ".incoming", ignore_errors=True)
        return rep

    def _one(self, tablet, item, folder, label, stamp, full, rep) -> None:
        doc_id, modified = item["ID"], item.get("ModifiedClient") or ""
        old = self.index.get(doc_id)
        rel = self._choose_path(doc_id, folder, item.get("VissibleName", ""))
        if old:
            self._relocate(old, rel)
            old.pop("deleted", None)
            have_all = all(self._file(rel, f).exists() for f in FORMATS)
            if not full and old["complete"] and have_all and modified and modified == old["modified"]:
                rep.unchanged += 1
                return

        files, errors = {}, []
        for f in FORMATS:
            try:
                files[f] = tablet.download(doc_id, self.dest / ".incoming" / f"{safe_name(doc_id)}.{f}", f)
            except USBError as e:
                errors.append(f"{f}: {e}")
        if not files:
            raise USBError("; ".join(errors))

        fingerprint = _fingerprint(files)
        same_time = bool(old and modified and modified == old["modified"])
        changed = bool(old and fingerprint != old["fingerprint"] and not same_time)
        # The same time but other content means a damaged copy on one side, so never replace without keeping the old one.
        keep_old = changed or bool(same_time and "rmdoc" in files and _content(files["rmdoc"]) != _content(self._file(rel, "rmdoc")))
        if keep_old:
            keep = self.dest / "versions" / safe_name(doc_id)
            keep.mkdir(parents=True, exist_ok=True)
            for f in FORMATS:
                if self._file(rel, f).exists():
                    shutil.copy2(self._file(rel, f), keep / f"{old['saved']}.{f}")
        for f, tmp in files.items():
            dst = self._file(rel, f)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dst)

        saved = stamp if keep_old or not old else old["saved"]
        self.index[doc_id] = {"path": rel, "modified": modified, "fingerprint": fingerprint,
                              "saved": saved, "complete": not errors}
        if errors:
            rep.failed[label] = "; ".join(errors)
        elif not old:
            rep.new.append(label)
        elif changed:
            rep.updated.append(label)
        else:
            rep.unchanged += 1
