"""Changes to the tablet's own files over SSH. Needs developer mode.

The tablet keeps each document as <id>.metadata, <id>.content and a folder <id>/ in one
directory. A folder is only an <id>.metadata of type CollectionType (seen on software 20261028), and an item is in the
folder its "parent" names: "" is the top folder and "trash" is the trash. So moving, renaming
and trashing each edit one small file, and nothing here ever deletes anything.

Its app, xochitl, must not run while files change. Each change is copied over first; then one
script stops the app, checks that nothing changed meanwhile, puts the files in place and
starts the app again, also when something fails or the cable comes out.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import shlex
import subprocess
import tarfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .backup import safe_name

XOCHITL = "/home/root/.local/share/remarkable/xochitl"
STAGING = "/home/root/.local/share/remarkable/.rmhub-incoming"  # same disk, so putting files in place is instant
TOP, TRASH = "", "trash"


class TabletError(RuntimeError):
    pass


class Changed(TabletError):
    """The tablet's files changed between reading them and changing them."""


class Lost(TabletError):
    """The connection dropped. What was running on the tablet still finishes there."""


class SSH:
    """The tablet's shell, through the ssh program that comes with Windows, macOS and Linux."""

    def __init__(self, folder: Path, host: str = "10.11.99.1", port: int = 22):
        self.key, self.known = Path(folder) / "tablet_key", Path(folder) / "tablet_known_hosts"
        self.host, self.port = host, port

    def _args(self, *extra: str) -> list[str]:
        return ["ssh", "-p", str(self.port), "-o", f'UserKnownHostsFile="{self.known.as_posix()}"', "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ConnectTimeout=10", *extra, f"root@{self.host}"]

    def run(self, script: str, data: bytes = b"") -> bytes:
        if not self.key.exists():
            raise TabletError("this PC can't manage the tablet's folders yet; with developer mode on, run: rmhub tablet-setup")
        cmd = self._args("-i", str(self.key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes") + [script]
        try:
            r = subprocess.run(cmd, input=data, capture_output=True, timeout=600)
        except FileNotFoundError:
            raise TabletError("the ssh program was not found; in Windows it is the optional feature OpenSSH Client")
        except subprocess.TimeoutExpired:
            raise TabletError("the tablet did not answer in time")
        if r.returncode == 3:
            raise Changed("the tablet's files kept changing; close the open note on the tablet and try again")
        if r.returncode == 255 and b"Permission denied" not in r.stderr:  # ssh itself failed, not the script
            raise Lost(f"the connection to the tablet dropped: {r.stderr.decode(errors='replace').strip()[-300:]}")
        if r.returncode:
            raise TabletError(f"the tablet refused: {r.stderr.decode(errors='replace').strip()[-400:] or r.returncode}")
        return r.stdout

    def setup(self) -> None:
        """Let this PC in with its own key. ssh itself asks for the tablet's password; rmhub never sees it."""
        self.key.parent.mkdir(parents=True, exist_ok=True)
        self.known.unlink(missing_ok=True)  # a wipe gives the tablet a new identity
        try:
            if not self.key.exists():
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "rmhub", "-f", str(self.key)], check=True)
            pub = shlex.quote(self.key.with_name("tablet_key.pub").read_text().strip())
            subprocess.run(self._args() + [
                "umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys; "
                f"grep -qxF {pub} ~/.ssh/authorized_keys || echo {pub} >> ~/.ssh/authorized_keys"], check=True)
        except FileNotFoundError:
            raise TabletError("the ssh program was not found; in Windows it is the optional feature OpenSSH Client")
        except subprocess.CalledProcessError:
            raise TabletError("could not sign in to the tablet; check that developer mode is on and the password is right")
        self.run("true")


@dataclass
class Tree:
    """Every document and folder, as {id: metadata}."""
    items: dict[str, dict]

    def name(self, i: str) -> str:
        return self.items[i].get("visibleName", "")

    def is_folder(self, i: str) -> bool:
        return self.items[i].get("type") == "CollectionType"

    def children(self, parent: str) -> list[str]:
        ids = [i for i, m in self.items.items() if m.get("parent", "") == parent and not m.get("deleted")]
        return sorted(ids, key=lambda i: (not self.is_folder(i), self.name(i).lower()))

    def walk(self, parent: str = TOP, path: str = "", depth: int = 0):
        for i in self.children(parent):
            p = path + safe_name(self.name(i))
            yield i, p, depth
            if self.is_folder(i):
                yield from self.walk(i, p + "/", depth + 1)

    def find(self, path: str, folder: bool | None = None) -> str:
        """The id at a path as the backup writes it ("Ideas_Drafts") or as the tablet shows it ("Ideas/Drafts")."""
        hits = self._match(TOP, path.strip("/"), folder)
        if not hits:
            raise TabletError(f"nothing called {path!r} on the tablet; run: rmhub tree")
        if len(hits) > 1:
            raise TabletError(f"{len(hits)} things are called {path!r}; rename one on the tablet first")
        return hits[0]

    def _match(self, parent: str, path: str, folder: bool | None) -> list[str]:
        hits = []
        for i in self.children(parent):
            for n in {self.name(i), safe_name(self.name(i))}:
                if path == n and folder in (None, self.is_folder(i)):
                    hits.append(i)
                elif path.startswith(n + "/") and self.is_folder(i):
                    hits += self._match(i, path[len(n) + 1:], folder)
        return list(dict.fromkeys(hits))

    def folder(self, path: str) -> str:
        """The folder at a path, made if it isn't there."""
        path = path.strip("/")
        if not path:
            return TOP
        hits = self._match(TOP, path, True)
        if hits:
            return self.find(path, True)
        parent_path, _, name = path.rpartition("/")
        parent = self.folder(parent_path)
        now = str(int(time.time() * 1000))
        new = str(uuid.uuid4())
        self.items[new] = {"createdTime": now, "lastModified": now, "new": False, "parent": parent, "pinned": False,
                           "source": "", "type": "CollectionType", "visibleName": name}
        return new

    def move(self, i: str, parent: str) -> None:
        up = parent
        while up in self.items:
            if up == i:
                raise TabletError(f"can't move {self.name(i)!r} into itself")
            up = self.items[up].get("parent", "")
        if parent != TRASH and any(self.name(c) == self.name(i) and c != i for c in self.children(parent)):
            raise TabletError(f"that folder already has something called {self.name(i)!r}")
        self.items[i]["parent"] = parent

    def rename(self, i: str, name: str) -> None:
        if not name.strip():
            raise TabletError("a name can't be empty")
        if any(self.name(c) == name and c != i for c in self.children(self.items[i].get("parent", ""))):
            raise TabletError(f"that folder already has something called {name!r}")
        self.items[i]["visibleName"] = name


def _dump(meta: dict) -> bytes:
    return json.dumps(meta, indent=4, ensure_ascii=False).encode()


class Tablet:
    def __init__(self, shell, directory: str = XOCHITL, staging: str = STAGING):
        self.shell, self.dir, self.staging = shell, directory, staging
        self._raw: dict[str, bytes] = {}

    def read(self) -> Tree:
        out = self.shell.run(f'cd {shlex.quote(self.dir)} && set -- *.metadata && if [ -e "$1" ]; then tar cf - "$@"; fi')
        self._raw = {}
        if not out:
            return Tree({})
        with tarfile.open(fileobj=io.BytesIO(out)) as t:
            for m in t.getmembers():
                self._raw[m.name[: -len(".metadata")]] = t.extractfile(m).read()
        return Tree({i: json.loads(b) for i, b in self._raw.items()})

    def check(self) -> str:
        """What rmhub relies on, as this tablet really does it: tools, file names and how it stores a folder."""
        out = [self.shell.run(f"""cat /etc/version 2>/dev/null; uname -m
for t in tar md5sum systemctl; do command -v $t || echo "MISSING $t"; done
systemctl is-active xochitl || true
cd {shlex.quote(self.dir)} || exit 1
df -h . | tail -n 1
ls | sed 's/.*[.]/./; s/^[0-9a-f-]*$/(folder)/' | sort | uniq -c""").decode(errors="replace").strip()]
        tree = self.read()
        for i in (next((i for i in tree.items if tree.is_folder(i)), None), next((i for i in tree.items if not tree.is_folder(i)), None)):
            if i:
                kind = "Folder" if tree.is_folder(i) else "Note"
                keys = {k: (v if isinstance(v, bool) else type(v).__name__) for k, v in tree.items[i].items()}
                ls = self.shell.run(f"cd {shlex.quote(self.dir)} && ls -ld {i}*").decode(errors="replace").replace(i, "<id>").strip()
                content = self.shell.run(f"cd {shlex.quote(self.dir)} && cat {i}.content 2>/dev/null | head -c 200 || true").decode(errors="replace")
                out.append(f"{kind}: {keys}\n{ls}" + (f"\ncontent: {content}" if kind == "Folder" else ""))
        if not any(tree.is_folder(i) for i in tree.items):
            out.append("No folder on the tablet yet: make one called Test, then run this again")
        return "\n\n".join(out)

    def change(self, edit, history: Path | None = None, tries: int = 3) -> Tree:
        """edit(tree) changes the tree; what it changed is then written to the tablet in one go."""
        for left in reversed(range(tries)):
            tree = self.read()
            before = copy.deepcopy(tree.items)
            edit(tree)
            changed = {i: m for i, m in tree.items.items() if m != before.get(i)}
            if not changed:
                return tree
            files = {f"{i}.metadata": _dump(m) for i, m in changed.items()}
            if history:
                history.parent.mkdir(parents=True, exist_ok=True)
                history.write_text(json.dumps({"before": {i: before.get(i) for i in changed}, "after": changed},
                                              indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                self.put(files, expect={i: self._raw[i] for i in changed if i in before})
                return tree
            except Changed:
                if not left:
                    raise
        raise AssertionError

    def put(self, files: dict[str, bytes], expect: dict[str, bytes] | None = None) -> None:
        """Add new files, and replace the .metadata files in expect if they are still as they were read."""
        buf = io.BytesIO()
        sums = "".join(f"{hashlib.md5(b).hexdigest()}  {i}.metadata\n" for i, b in (expect or {}).items())
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
            for name, data in {**{f"new/{n}": d for n, d in files.items()}, "sums": sums.encode()}.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
                t.addfile(info, io.BytesIO(data))
        d, s = shlex.quote(self.dir), shlex.quote(self.staging)
        self.shell.run(f"set -e; rm -rf {s}; mkdir -p {s}/new; tar xf - -C {s}; sync", buf.getvalue())
        try:
            self._put_in_place(d, s)
        except Lost:
            self._wait_until_done(files, s)

    def _wait_until_done(self, files: dict[str, bytes], s: str, patience: float = 120) -> None:
        """After a dropped connection: once the tablet answers again, see whether every file got there."""
        end = time.monotonic() + patience
        while True:
            try:
                if self.shell.run(f"if [ -e {s} ] && [ -n \"$(ls {s}/new 2>/dev/null)\" ]; then echo busy; fi").strip():
                    raise Lost("the tablet did not finish the change; run the same command again")
                there = self.sums()
                break
            except Lost:
                if time.monotonic() > end:
                    raise
                time.sleep(3)
        wrong = [n for n, data in files.items() if n not in there or
                 not n.endswith(".metadata") and there[n] != hashlib.md5(data).hexdigest()]  # the app may have updated .metadata
        if wrong:
            raise TabletError(f"the connection dropped and {len(wrong)} files are not in place; run: rmhub verify")

    def sums(self) -> dict[str, str]:
        """MD5 of every document file on the tablet, by name."""
        out = self.shell.run(f"cd {shlex.quote(self.dir)} && find . -type f ! -path '*.thumbnails/*' -exec md5sum {{}} \\;")
        return {name.removeprefix("./"): md5 for md5, name in (line.split(None, 1) for line in out.decode().splitlines())}

    def file(self, name: str) -> bytes:
        return self.shell.run(f"cat {shlex.quote(self.dir + '/' + name)}")

    def _put_in_place(self, d: str, s: str) -> None:
        self.shell.run(f"""set -e
trap '' HUP PIPE
cd {s}
trap 'systemctl start xochitl; rm -rf {s}' EXIT
systemctl stop xochitl
cd {d}
[ ! -s {s}/sums ] || md5sum -c {s}/sums >/dev/null 2>&1 || exit 3
for f in {s}/new/*; do
  n=${{f##*/}}
  if [ -e "$n" ] && ! grep -qF "  $n" {s}/sums; then echo "$n is already on the tablet" >&2; exit 4; fi
done
for f in {s}/new/*; do case "$f" in *.metadata) ;; *) mv "$f" . ;; esac; done
for f in {s}/new/*.metadata; do [ ! -e "$f" ] || mv -f "$f" .; done
sync
""")


def undo(tree: Tree, record: dict) -> None:
    """Put back the names and places a change replaced. A folder it made goes to the trash."""
    for i, old in record["before"].items():
        if i not in tree.items:
            continue
        if old is None:
            tree.items[i]["parent"] = TRASH
        else:
            tree.items[i].update(parent=old.get("parent", ""), visibleName=old.get("visibleName", ""))
