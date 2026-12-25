"""A restore point: one checked file that can put every note back in its folder after a wipe.

  <time>.zip
    restore.json                 {"made", "folders": {id: {name, parent}}, "documents": {id: {path, pages}}}
    documents/<id>.rmdoc         the tablet's own export of each document
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pymupdf

from .backup import Backup
from .tablet import TOP, Tablet, TabletError

_ID = re.compile(r"^[0-9a-f-]{36}$")


def _check(doc_id: str, rmdoc: Path, pdf: Path | None = None) -> tuple[dict, int]:
    """The document's metadata and page count. Raises ValueError if any of it is missing or damaged."""
    with zipfile.ZipFile(rmdoc) as z:
        if z.testzip():
            raise ValueError("damaged file")
        names = set(z.namelist())
        if not {f"{doc_id}.metadata", f"{doc_id}.content"} <= names:
            raise ValueError("not a complete tablet document")
        if any(".." in n or not re.match(rf"^{re.escape(doc_id)}(\.\w+$|/)", n) for n in names):
            raise ValueError("unexpected file inside")
        meta, content = json.loads(z.read(f"{doc_id}.metadata")), json.loads(z.read(f"{doc_id}.content"))
        kind = content.get("fileType") or "notebook"
        if kind in ("pdf", "epub") and f"{doc_id}.{kind}" not in names:
            raise ValueError(f"the original {kind} is missing")
    pages = [p for p in content.get("cPages", {}).get("pages", []) if not p.get("deleted")] or content.get("pages") or []
    if pdf:
        with pymupdf.open(pdf) as d:
            if kind == "notebook" and pages and len(pages) != len(d):
                raise ValueError(f"{len(pages)} pages in the notebook but {len(d)} in the PDF")
            return meta, len(d)
    return meta, len(pages)


def create(backup: Backup, out: Path, now: datetime | None = None) -> dict:
    """Write a restore point from a backup that has just run. Raises TabletError unless every document is sound."""
    folders, docs, bad = backup.folders, {}, []
    for i, e in backup.index.items():
        if e.get("deleted"):
            continue
        try:
            meta, n = _check(i, backup.library / f"{e['path']}.rmdoc", backup.library / f"{e['path']}.pdf")
            if meta.get("parent", TOP) != TOP and meta["parent"] not in folders:
                raise ValueError("its folder is not in the backup")
            docs[i] = {"path": e["path"], "pages": n}
        except (ValueError, OSError, KeyError, zipfile.BadZipFile, RuntimeError) as x:
            bad.append(f"{e['path']}: {x}")
    if bad or not docs:
        raise TabletError("no restore point made, because these are not safe yet:\n  " + "\n  ".join(bad or ["no documents in the backup"]))
    info = {"made": (now or datetime.now()).isoformat(sep=" ", timespec="minutes"), "folders": folders, "documents": docs}
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:  # the documents are zips already
        z.writestr("restore.json", json.dumps(info, indent=2, ensure_ascii=False))
        for i, d in docs.items():
            z.write(backup.library / f"{d['path']}.rmdoc", f"documents/{i}.rmdoc")
    load(part)
    part.replace(out)
    return info


def _metadata(z: zipfile.ZipFile, doc_id: str) -> dict:
    with z.open(f"documents/{doc_id}.rmdoc") as f, zipfile.ZipFile(f) as d:
        return json.loads(d.read(f"{doc_id}.metadata"))


def load(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as z:
            damaged = z.testzip()
            info = json.loads(z.read("restore.json"))
            missing = {f"documents/{i}.rmdoc" for i in info["documents"]} - set(z.namelist())
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise TabletError(f"{path} is not a usable restore point ({e})")
    if damaged or missing:
        raise TabletError(f"{path} is damaged")
    return info


def _modified(meta: dict) -> int:
    try:
        return int(meta.get("lastModified") or 0)
    except (TypeError, ValueError):
        return 0


def restore(path: Path, tablet: Tablet, progress=lambda n, total, label: None, only: str | None = None) -> dict:
    """Put back every folder and document, or only one, that isn't on the tablet. What is there stays as it is."""
    info, tree = load(path), tablet.read()
    if only is not None:
        info["documents"] = {i: d for i, d in info["documents"].items() if d["path"] == only}
        if not info["documents"]:
            raise TabletError(f"no note called {only!r} in this restore point")
        with zipfile.ZipFile(path) as z:
            up, needed = _metadata(z, next(iter(info["documents"]))).get("parent", TOP), {}
        while up in info["folders"] and up not in needed:
            needed[up] = info["folders"][up]
            up = needed[up]["parent"]
        info["folders"] = needed
    with zipfile.ZipFile(path) as z:
        older = [d["path"] for i, d in info["documents"].items()
                 if i in tree.items and _modified(tree.items[i]) < _modified(_metadata(z, i))]
    folders = {i: f for i, f in info["folders"].items() if i not in tree.items}
    docs = [i for i in info["documents"] if i not in tree.items]
    if any(not _ID.match(i) for i in [*folders, *docs]):
        raise TabletError(f"{path} is damaged")
    files, now = {}, str(int(time.time() * 1000))
    for i, f in folders.items():
        meta = {"createdTime": now, "lastModified": now, "new": False, "parent": f["parent"], "pinned": False,
                "source": "", "type": "CollectionType", "visibleName": f["name"]}
        files[f"{i}.metadata"] = json.dumps(meta, indent=4, ensure_ascii=False).encode()
    if files:
        tablet.put(files)
    batch, size = {}, 0
    with zipfile.ZipFile(path) as z:
        for n, i in enumerate(docs, 1):
            progress(n, len(docs), info["documents"][i]["path"])
            with z.open(f"documents/{i}.rmdoc") as f, zipfile.ZipFile(f) as d:
                new = {name: d.read(name) for name in d.namelist() if not name.endswith("/")}
            batch.update(new)
            size += sum(map(len, new.values()))
            if size > 100_000_000 or n == len(docs):  # few batches, as each one restarts the tablet's app
                tablet.put(batch)
                batch, size = {}, 0
    after = tablet.read()
    lost = [d["path"] for i, d in info["documents"].items() if i not in after.items]
    if lost:
        raise TabletError("these did not arrive: " + ", ".join(lost))
    return {"folders": len(folders), "documents": len(docs), "already there": len(info["documents"]) - len(docs),
            "older": older}


def _pages(content: bytes) -> list[str]:
    c = json.loads(content)
    return [p["id"] for p in c.get("cPages", {}).get("pages", []) if not p.get("deleted")] or c.get("pages") or []


def verify(path: Path, tablet: Tablet) -> dict[str, list[str]]:
    """Compare every file of every note with the tablet. Reads only.

    "same", "edited" (changed on the tablet since), "damaged" and "missing" list notes; "folders" lists folders that are gone.
    """
    info, tree, there = load(path), tablet.read(), tablet.sums()
    out: dict[str, list[str]] = {"same": [], "edited": [], "damaged": [], "missing": [],
                                 "folders": [f["name"] for i, f in info["folders"].items() if i not in tree.items]}
    with zipfile.ZipFile(path) as z:
        for i, doc in info["documents"].items():
            if i not in tree.items:
                out["missing"].append(doc["path"])
                continue
            with z.open(f"documents/{i}.rmdoc") as f, zipfile.ZipFile(f) as d:
                files = {n: d.read(n) for n in d.namelist() if not n.endswith("/")}
            meta = json.loads(files.pop(f"{i}.metadata"))
            differ = [n for n, data in files.items() if there.get(n) != hashlib.md5(data).hexdigest()]
            if differ == [f"{i}.content"] and differ[0] in there:  # rewritten when a note is opened; only its pages matter
                try:
                    if _pages(tablet.file(differ[0])) == _pages(files[differ[0]]):
                        differ = []
                except (ValueError, KeyError, AttributeError):
                    pass
            newer = _modified(tree.items[i]) > _modified(meta)
            out["same" if not differ else "edited" if newer else "damaged"].append(doc["path"])
    return out
