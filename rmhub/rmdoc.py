"""Make a separate copy of a backed-up .rmdoc, so putting it on the tablet never touches the original."""

from __future__ import annotations

import json
import uuid
import zipfile
from pathlib import Path


def make_copy(src: Path, dest: Path, name: str) -> Path:
    new_id = str(uuid.uuid4())
    with zipfile.ZipFile(src) as zin:
        meta = [n for n in zin.namelist() if n.endswith(".metadata") and "/" not in n]
        if len(meta) != 1:
            raise ValueError(f"{src.name} is not a tablet document")
        old_id = meta[0][: -len(".metadata")]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.namelist():
                data = zin.read(item)
                if item == meta[0]:
                    data = json.dumps({**json.loads(data), "visibleName": name, "parent": ""}, indent=4).encode()
                zout.writestr(new_id + item[len(old_id):] if item.startswith(old_id) else item, data)
    return dest
