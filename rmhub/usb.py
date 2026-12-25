"""Client for the reMarkable USB web interface (Settings > Storage).

Documented endpoints (https://remarkable.guide/tech/usb-web-interface.html):
  GET  /documents/            list root
  GET  /documents/{id}        list a folder
  POST /upload                upload a file into the last folder listed
                              (PDF and EPUB are documented; .rmdoc is reported by others to work)
  GET  /download/{id}/pdf     export a document as PDF, with annotations
  GET  /download/{id}/rmdoc   export the editable document (tablet software 3.9 or later)
Only these documented, built-in endpoints are used; nothing on the tablet is modified.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import requests

DEFAULT_URL = "http://10.11.99.1"
EXPORT_TIMEOUT = 300  # the tablet renders the whole document before it answers


UPLOAD_TYPES = {".pdf": "application/pdf", ".epub": "application/epub+zip", ".rmdoc": "application/octet-stream"}


class USBError(RuntimeError):
    pass


class NotConnected(USBError):
    pass


class USBTablet:
    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 30):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.s = requests.Session()
        # The web UI checks these when uploading.
        self.s.headers.update({"Origin": self.base, "Referer": self.base + "/"})

    def _get(self, path: str) -> requests.Response:
        try:
            r = self.s.get(self.base + path, timeout=self.timeout)
        except requests.ConnectionError as e:
            raise NotConnected("tablet not reachable: plug it in by USB, unlock it, and turn on "
                           "Settings > Storage > USB web interface") from e
        except requests.RequestException as e:
            raise USBError(f"GET {path} failed ({type(e).__name__})") from e
        if r.status_code != 200:
            raise USBError(f"GET {path} -> {r.status_code}")
        return r

    def list(self, folder_id: str | None = None) -> list[dict]:
        return self._get(f"/documents/{folder_id}" if folder_id else "/documents/").json()

    def find(self, name: str, folder_id: str | None = None) -> list[dict]:
        return [d for d in self.list(folder_id) if d.get("VissibleName") == name]

    def upload(self, pdf: Path, folder_id: str | None = None) -> None:
        kind = UPLOAD_TYPES.get(Path(pdf).suffix.lower())
        if not kind:
            raise USBError(f"the tablet does not take {Path(pdf).suffix or 'this kind of'} files")
        self.list(folder_id)  # upload goes to the last listed folder
        pdf = Path(pdf)
        with pdf.open("rb") as f:
            try:
                r = self.s.post(self.base + "/upload", timeout=self.timeout,
                                files={"file": (pdf.name, f, kind)})
            except requests.RequestException as e:
                raise USBError(f"upload did not finish ({type(e).__name__})") from e
        if r.status_code not in (200, 201):
            raise USBError(f"upload failed: {r.status_code} {r.text[:200]}")

    def download_pdf(self, doc_id: str, dest: Path) -> Path:
        return self.download(doc_id, dest, "pdf")

    def download(self, doc_id: str, dest: Path, fmt: str) -> Path:
        """Export a document as "pdf" or "rmdoc". dest only appears once it is complete and valid."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        path = f"/download/{doc_id}/{fmt}"
        try:
            with self.s.get(self.base + path, timeout=EXPORT_TIMEOUT, stream=True) as r:
                if r.status_code != 200:
                    raise USBError(f"GET {path} -> {r.status_code}")
                with part.open("wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
            if fmt == "pdf":
                with part.open("rb") as f:
                    ok = f.read(1024).lstrip().startswith(b"%PDF")
            else:
                ok = zipfile.is_zipfile(part)
            if not ok:
                raise USBError(f"the tablet did not send a valid {fmt}")
            os.replace(part, dest)
        except requests.RequestException as e:
            raise USBError(f"{fmt} export did not finish ({type(e).__name__})") from e
        finally:
            part.unlink(missing_ok=True)
        return dest
