"""Write a tablet notebook (.rmdoc) whose typed text can be edited on the tablet.

The page format is written by rmscene. The document settings copy what a Paper Pro itself saves.
The tablet has headings, bold lines, bullets on two levels and checkboxes; other Markdown is
turned into plain lines.
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import uuid
import zipfile
from pathlib import Path

from rmscene import write_blocks
from rmscene.crdt_sequence import CrdtSequence, CrdtSequenceItem
from rmscene.scene_items import Group, ParagraphStyle as Style, Text
from rmscene.scene_stream import (AuthorIdsBlock, MigrationInfoBlock, PageInfoBlock, RootTextBlock, SceneGroupItemBlock,
                                  SceneInfo, SceneTreeBlock, TreeNodeBlock)
from rmscene.tagged_block_common import CrdtId, LwwValue

from .pages import parse
from .text import plain

LINES_PER_PAGE = 34   # about one screen; a longer page still works, the tablet scrolls it
CHARS_PER_LINE = 58

Line = tuple[Style, str]


def _plain(text: str) -> str:
    """Drop Markdown emphasis the tablet's typed text cannot show inside a line."""
    text = re.sub(r"`([^`]+)`", r"\1", plain(text))
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return re.sub(r"(?<![\w*])\*(?![\s*])([^*]+?)(?<!\s)\*(?![\w*])", r"\1", text).strip()


def _lines(block: tuple) -> list[Line]:
    kind = block[0]
    if kind == "heading":
        return [(Style.HEADING if block[1] <= 2 else Style.BOLD, _plain(block[2]))]
    if kind == "para":
        whole_bold = re.fullmatch(r"\*\*[^*]+\*\*", block[1])
        return [(Style.BOLD if whole_bold else Style.PLAIN, _plain(block[1])), (Style.PLAIN, "")]
    if kind == "math":
        return [(Style.PLAIN, plain(f"$${block[1]}$$")), (Style.PLAIN, "")]
    if kind == "bullet":
        return [(Style.BULLET2 if block[1] else Style.BULLET, _plain(block[2]))]
    if kind == "task":
        return [(Style.CHECKBOX_CHECKED if block[3] else Style.CHECKBOX, _plain(block[2]))]
    if kind == "number":
        return [(Style.PLAIN, f"{'    ' * block[1]}{block[3]}. {_plain(block[2])}")]
    if kind == "code":
        return [(Style.PLAIN, x) for x in block[1].split("\n")] + [(Style.PLAIN, "")]
    if kind == "table":
        head, *rows = block[1]
        if not rows:
            return [(Style.PLAIN, "  |  ".join(map(_plain, head)))]
        return [(Style.BULLET, "; ".join(f"{_plain(h)}: {_plain(c)}" if h else _plain(c) for h, c in zip(head, r) if c))
                for r in rows] + [(Style.PLAIN, "")]
    if kind == "space":
        return [(Style.PLAIN, "")] * block[1]
    return [(Style.PLAIN, "")]


def layout(title: str, markdown: str) -> list[list[Line]]:
    """The notebook's pages as styled lines, broken between blocks."""
    pages: list[list[Line]] = [[(Style.HEADING, title)]]
    used = 2
    for block in parse(markdown):
        if block[0] == "page":
            pages.append([])
            used = 0
            continue
        lines = _lines(block)
        need = sum(1 + len(t) // CHARS_PER_LINE for _, t in lines)
        if used and used + need > LINES_PER_PAGE:
            pages.append([])
            used = 0
        pages[-1] += lines
        used += need
    return [p for p in pages if p] or [[(Style.PLAIN, "")]]


def _page_bytes(lines: list[Line], author: uuid.UUID) -> bytes:
    text = "\n".join(t for _, t in lines)
    first, zero = 16, CrdtId(0, 0)
    # a line's style hangs on the newline before it, and the first line's on the start marker
    styles, pos = {}, 0
    for k, (style, t) in enumerate(lines):
        styles[zero if k == 0 else CrdtId(1, first + pos - 1)] = LwwValue(CrdtId(1, 15), style)
        pos += len(t) + 1
    on = LwwValue(zero, True)
    blocks = [
        AuthorIdsBlock(author_uuids={1: author}),
        MigrationInfoBlock(migration_id=CrdtId(1, 1), is_device=True),
        PageInfoBlock(loads_count=1, merges_count=0, text_chars_count=len(text) + 1, text_lines_count=len(lines)),
        SceneInfo(current_layer=LwwValue(zero, zero), background_visible=on, root_document_visible=on, paper_size=(1620, 2160)),
        SceneTreeBlock(tree_id=CrdtId(0, 11), node_id=zero, is_update=True, parent_id=CrdtId(0, 1)),
        RootTextBlock(block_id=zero, value=Text(
            items=CrdtSequence([CrdtSequenceItem(CrdtId(1, first), zero, zero, 0, text)] if text else []),
            styles=styles, pos_x=-576.0, pos_y=234.0, width=1152.0)),
        TreeNodeBlock(Group(node_id=CrdtId(0, 1))),
        TreeNodeBlock(Group(node_id=CrdtId(0, 11), label=LwwValue(CrdtId(0, 12), "Layer 1"))),
        SceneGroupItemBlock(parent_id=CrdtId(0, 1), item=CrdtSequenceItem(CrdtId(0, 13), zero, zero, 0, CrdtId(0, 11))),
    ]
    buf = io.BytesIO()
    write_blocks(buf, blocks)
    return buf.getvalue()


def _index(k: int) -> str:
    """Page order keys that sort as text: ba, bb ... bz, caa, cab ..."""
    a = "abcdefghijklmnopqrstuvwxyz"
    return f"b{a[k]}" if k < 26 else f"c{a[(k - 26) // 26]}{a[(k - 26) % 26]}"


def write_notebook(title: str, markdown: str, out: Path) -> Path:
    pages = layout(title, markdown)
    if len(pages) > 26 + 26 * 26:
        raise ValueError("too long for one notebook")
    doc, author, now = str(uuid.uuid4()), uuid.uuid4(), str(int(time.time() * 1000))
    ids = [str(uuid.uuid4()) for _ in pages]
    stamp = lambda v: {"timestamp": "1:1", "value": v}
    data = [_page_bytes(p, author) for p in pages]
    content = {
        "cPages": {
            "lastOpened": stamp(ids[0]), "original": {"timestamp": "0:0", "value": -1},
            "pages": [{"id": i, "idx": {"timestamp": "1:2", "value": _index(k)}, "modifed": now, "template": stamp("Blank")}
                      for k, i in enumerate(ids)],
            "uuids": [{"first": str(author), "second": 1}]},
        "coverPageNumber": -1, "customZoomCenterX": 0, "customZoomCenterY": 936, "customZoomOrientation": "portrait",
        "customZoomPageHeight": 1872, "customZoomPageWidth": 1404, "customZoomScale": 1, "documentMetadata": {},
        "extraMetadata": {}, "fileType": "notebook", "fontName": "", "formatVersion": 2, "lineHeight": -1,
        "orientation": "portrait", "pageCount": len(ids), "pageTags": [], "sizeInBytes": str(sum(map(len, data))),
        "tags": [], "textAlignment": "justify", "textScale": 1, "zoomMode": "bestFit"}
    meta = {"createdTime": now, "lastModified": now, "lastOpened": "0", "lastOpenedPage": 0, "new": False, "parent": "",
            "pinned": False, "source": "", "type": "DocumentType", "visibleName": title}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"{doc}.metadata", json.dumps(meta, indent=4))
            z.writestr(f"{doc}.content", json.dumps(content, indent=4))
            for i, d in zip(ids, data):
                z.writestr(f"{doc}/{i}.rm", d)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
