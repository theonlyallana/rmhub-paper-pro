"""Library.html: every backed-up note on one page, to browse and filter in a web browser."""

from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

from .deck import write_atomic

PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>reMarkable library</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 860px; margin: 2rem auto; padding: 0 1rem; color: #222; background: #fff }}
input {{ font: inherit; width: 100%; padding: .5rem .7rem; box-sizing: border-box; border: 1px solid #888; border-radius: 6px }}
table {{ width: 100%; border-collapse: collapse; margin-top: 1rem }}
th, td {{ text-align: left; padding: .4rem .5rem; border-bottom: 1px solid #ddd; vertical-align: top }}
td:last-child {{ white-space: nowrap }} .f {{ color: #666 }}
@media (prefers-color-scheme: dark) {{ body {{ color: #ddd; background: #1b1b1b }} a {{ color: #8ab4f8 }} .f {{ color: #999 }}
  input {{ color: inherit; background: #222 }} th, td {{ border-color: #444 }} }}
</style>
<h1>reMarkable library</h1>
<p>{count} notes. Backed up {when}.</p>
<input id="q" type="search" placeholder="Filter by name or folder" aria-label="Filter by name or folder" autofocus>
<table><thead><tr><th>Note</th><th>Changed</th></tr></thead><tbody>
{rows}
</tbody></table>
<script>
const rows = [...document.querySelectorAll("tbody tr")];
document.getElementById("q").addEventListener("input", e => {{
  const words = e.target.value.toLowerCase().split(/\\s+/);
  for (const r of rows) r.hidden = !words.every(w => r.textContent.toLowerCase().includes(w));
}});
</script>
"""


def _changed(modified: str) -> tuple[str, str]:
    try:
        when = datetime.fromisoformat(modified.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "", ""
    return when.isoformat(), f"{when.day} {when:%b %Y, %H:%M}"


def write_library(dest: Path, index: dict[str, dict], now: datetime) -> Path:
    rows = []
    for e in sorted(index.values(), key=lambda e: _changed(e["modified"])[0], reverse=True):
        folder, _, name = e["path"].rpartition("/")
        pdf = dest / "library" / f"{e['path']}.pdf"
        title = f'<a href="{quote("library/" + e["path"] + ".pdf")}">{escape(name)}</a>' if pdf.exists() else escape(name)
        note = " (deleted on the tablet)" if e.get("deleted") else ""
        rows.append(f'<tr><td>{title}{note} <span class="f">{escape(folder)}</span></td><td>{_changed(e["modified"])[1]}</td></tr>')
    out = dest / "Library.html"
    write_atomic(out, PAGE.format(count=len(rows), when=f"{now.day} {now:%b %Y, %H:%M}", rows="\n".join(rows)))
    return out
