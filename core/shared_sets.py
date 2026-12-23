"""
shared_sets: named collections of material a teacher (or librarian, parent or
group leader) puts together for others: their own files plus library articles.

Each set is a folder under SHARED_DIR with a set.json and a files/ folder.
Uploaded files are stored under a random name, never the name they arrived
with, so a file name can never be a path. The original name becomes the title.
"""

import json
import logging
import os
import re
import secrets
import shutil
import threading
import time

from core.paths import SHARED_DIR
from core.pdf_reader import PdfReader

logger = logging.getLogger(__name__)

# Only types a browser shows without running anything. No HTML, no SVG.
FILE_KINDS = {
    ".pdf": "pdf", ".txt": "text",
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".gif": "image", ".webp": "image",
    ".mp4": "video", ".webm": "video",
    ".mp3": "audio", ".m4a": "audio", ".ogg": "audio",
}
_ID_RE = re.compile(r"[0-9a-f]{12}")
_STORED_RE = re.compile(r"[0-9a-f]{12}\.[a-z0-9]{2,4}")
_SPACE_MARGIN = 200 * 1024 * 1024


class SharedSets:

    def __init__(self, base_dir: str = SHARED_DIR):
        self.base_dir = base_dir
        self._lock = threading.RLock()
        self._pdfs: dict[str, PdfReader | None] = {}

    # ── Reading ──────────────────────────────────────────────────────────────

    def _dir(self, set_id: str) -> str:
        if not _ID_RE.fullmatch(set_id or ""):
            raise KeyError(set_id)
        return os.path.join(self.base_dir, set_id)

    def get(self, set_id: str) -> dict | None:
        try:
            # Locked because Windows can't replace a file someone has open.
            with self._lock, open(os.path.join(self._dir(set_id), "set.json"), encoding="utf-8") as f:
                data = json.load(f)
            items = []
            for item in data.get("items", []):
                if item.get("type") == "file" and not _STORED_RE.fullmatch(item.get("file", "")):
                    continue  # never follow a name this module didn't make
                items.append(item)
            return {"id": set_id, "title": str(data["title"]),
                    "description": str(data.get("description", "")),
                    "created": data.get("created", 0), "items": items}
        except (KeyError, OSError, ValueError, TypeError, AttributeError):
            return None

    def list(self) -> list[dict]:
        if not os.path.isdir(self.base_dir):
            return []
        found = [self.get(name) for name in os.listdir(self.base_dir) if _ID_RE.fullmatch(name)]
        return sorted((s for s in found if s), key=lambda s: -s["created"])

    def file_path(self, set_id: str, stored_name: str) -> str | None:
        data = self.get(set_id)
        if not data or not any(i.get("file") == stored_name for i in data["items"]):
            return None
        path = os.path.join(self._dir(set_id), "files", stored_name)
        return path if os.path.isfile(path) else None

    def pdf_reader(self, path: str) -> PdfReader | None:
        """Text of a shared PDF, read once. None if it can't be read."""
        with self._lock:
            if path not in self._pdfs:
                try:
                    self._pdfs[path] = PdfReader(path)
                except Exception as exc:
                    logger.warning("Could not read %s: %s", path, exc)
                    self._pdfs[path] = None
            return self._pdfs[path]

    def pdf_documents(self) -> list[tuple[str, PdfReader]]:
        """[(title, reader)] for every readable shared PDF."""
        documents = []
        for data in self.list():
            for item in data["items"]:
                if item.get("kind") != "pdf":
                    continue
                path = self.file_path(data["id"], item["file"])
                reader = self.pdf_reader(path) if path else None
                if reader:
                    documents.append((item["title"], reader))
        return documents

    # ── Changing ─────────────────────────────────────────────────────────────

    def _write(self, data: dict):
        folder = self._dir(data["id"])
        os.makedirs(os.path.join(folder, "files"), exist_ok=True)
        tmp = os.path.join(folder, "set.json.new")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, os.path.join(folder, "set.json"))

    def create(self, title: str, description: str = "") -> str:
        title = (title or "").strip()[:80]
        if not title:
            raise ValueError("A set needs a name.")
        set_id = secrets.token_hex(6)
        with self._lock:
            self._write({"id": set_id, "title": title, "description": description.strip()[:300],
                         "created": time.time(), "items": []})
        return set_id

    def delete(self, set_id: str) -> bool:
        with self._lock:
            if not self.get(set_id):
                return False
            self._pdfs.clear()
            shutil.rmtree(self._dir(set_id), ignore_errors=True)
            return True

    def add_file(self, set_id: str, upload) -> dict:
        """`upload` is a Werkzeug FileStorage."""
        original = os.path.basename((upload.filename or "").replace("\\", "/"))
        title, ext = os.path.splitext(original)
        ext = ext.lower()
        if ext not in FILE_KINDS:
            raise ValueError(f"'{ext or original}' files can't be shared.")
        with self._lock:
            data = self.get(set_id)
            if not data:
                raise KeyError(set_id)
            folder = os.path.join(self._dir(set_id), "files")
            os.makedirs(folder, exist_ok=True)
            if shutil.disk_usage(folder).free < _SPACE_MARGIN:
                raise OSError("Not enough free disk space.")
            item_id = secrets.token_hex(6)
            stored = item_id + ext
            upload.save(os.path.join(folder, stored))
            item = {"id": item_id, "type": "file", "file": stored, "kind": FILE_KINDS[ext],
                    "title": (title or stored)[:120]}
            data["items"].append(item)
            self._write(data)
            return item

    def add_article(self, set_id: str, module_id: str, path: str, title: str) -> dict:
        with self._lock:
            data = self.get(set_id)
            if not data:
                raise KeyError(set_id)
            item = {"id": secrets.token_hex(6), "type": "article", "kind": "article",
                    "module": module_id, "path": path, "title": (title or path)[:120]}
            data["items"].append(item)
            self._write(data)
            return item

    def remove_item(self, set_id: str, item_id: str) -> bool:
        with self._lock:
            data = self.get(set_id)
            if not data:
                return False
            item = next((i for i in data["items"] if i.get("id") == item_id), None)
            if not item:
                return False
            data["items"].remove(item)
            self._write(data)
            if item.get("type") == "file":
                self._pdfs.clear()
                try:
                    os.remove(os.path.join(self._dir(set_id), "files", item["file"]))
                except OSError:
                    logger.warning("Could not delete shared file %s", item["file"])
            return True
