"""
transfer: copy the whole library to a USB stick, and from it into another PC,
so a second PC needs no internet. Passwords and settings are never copied.
"""

import json
import logging
import os
import re
import shutil

logger = logging.getLogger(__name__)

FOLDER_NAME = "OfflineHubLibrary"
_SAFE_NAME = re.compile(r"[^\\/:*?\"<>|.][^\\/:*?\"<>|]{0,119}")
_SPACE_MARGIN = 100 * 1024 * 1024


class TransferCancelled(Exception):
    pass


def _files_under(root: str) -> list[tuple[str, int]]:
    """[(relative path, size)] of the regular files below root."""
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(folder, d))]
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                found.append((os.path.relpath(path, root), os.path.getsize(path)))
    return found


class _Progress:
    def __init__(self, total, progress_cb, cancel_event):
        self.total, self.done = max(total, 1), 0
        self.progress_cb, self.cancel_event = progress_cb, cancel_event

    def copy(self, source: str, target: str):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(source, "rb") as src, open(target, "wb") as dst:
            while True:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    raise TransferCancelled()
                block = src.read(1024 * 1024)
                if not block:
                    break
                dst.write(block)
                self.done += len(block)
                if self.progress_cb:
                    self.progress_cb(min(self.done / self.total * 100, 100), 0)


def _require_space(folder: str, needed: int):
    free = shutil.disk_usage(folder).free
    if needed + _SPACE_MARGIN > free:
        raise OSError(f"Not enough space: this needs {needed / 2**30:.1f} GB "
                      f"and only {free / 2**30:.1f} GB is free.")


def export_library(destination: str, modules_dir: str, shared_dir: str,
                   progress_cb=None, cancel_event=None) -> int:
    """Copies modules and shared sets to <destination>/OfflineHubLibrary.
    Files already there with the same size are skipped. Returns files copied."""
    if not os.path.isdir(destination):
        raise FileNotFoundError(f"Folder not found: {destination}")
    root = os.path.join(destination, FOLDER_NAME)

    plan = []
    for kind, source in (("modules", modules_dir), ("shared", shared_dir)):
        if not os.path.isdir(source):
            continue
        for relative, size in _files_under(source):
            if relative.startswith("."):
                continue
            target = os.path.join(root, kind, relative)
            if not (os.path.isfile(target) and os.path.getsize(target) == size):
                plan.append((os.path.join(source, relative), target, size))

    needed = sum(size for _s, _t, size in plan)
    _require_space(destination, needed)
    progress = _Progress(needed, progress_cb, cancel_event)
    for source, target, _size in plan:
        progress.copy(source, target)
    return len(plan)


def _library_root(source: str) -> str:
    for candidate in (os.path.join(source, FOLDER_NAME), source):
        if os.path.isdir(os.path.join(candidate, "modules")) \
                or os.path.isdir(os.path.join(candidate, "shared")):
            return candidate
    raise FileNotFoundError(f"No OfflineHub library found in: {source}")


def _importable(root: str, modules_dir: str, shared_dir: str, valid_types) -> list[tuple[str, str]]:
    """[(source folder, target folder)] for everything not already here."""
    found = []
    modules = os.path.join(root, "modules")
    for name in sorted(os.listdir(modules)) if os.path.isdir(modules) else []:
        source, target = os.path.join(modules, name), os.path.join(modules_dir, name)
        if not _SAFE_NAME.fullmatch(name) or not os.path.isdir(source) or os.path.exists(target):
            continue
        try:
            with open(os.path.join(source, "manifest.json"), encoding="utf-8") as f:
                if json.load(f).get("type") not in valid_types:
                    continue
        except (OSError, ValueError, AttributeError):
            continue
        found.append((source, target))

    shared = os.path.join(root, "shared")
    for name in sorted(os.listdir(shared)) if os.path.isdir(shared) else []:
        source, target = os.path.join(shared, name), os.path.join(shared_dir, name)
        if re.fullmatch(r"[0-9a-f]{12}", name) and os.path.isfile(os.path.join(source, "set.json")) \
                and not os.path.exists(target):
            found.append((source, target))
    return found


def import_library(source: str, module_mgr, modules_dir: str, shared_dir: str, valid_types,
                   progress_cb=None, cancel_event=None) -> int:
    """Copies in every module and set this PC doesn't have yet. Returns how many."""
    items = _importable(_library_root(source), modules_dir, shared_dir, valid_types)
    total = sum(size for folder, _t in items for _r, size in _files_under(folder))
    os.makedirs(modules_dir, exist_ok=True)
    os.makedirs(shared_dir, exist_ok=True)
    _require_space(modules_dir, total)
    progress = _Progress(total, progress_cb, cancel_event)

    for folder, target in items:
        # Built under a dot-name, which listings skip, then renamed into place.
        staging = os.path.join(os.path.dirname(target), ".new-" + os.path.basename(target))
        shutil.rmtree(staging, ignore_errors=True)
        try:
            for relative, _size in _files_under(folder):
                progress.copy(os.path.join(folder, relative), os.path.join(staging, relative))
            os.rename(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        if os.path.dirname(target) == modules_dir:
            name = os.path.basename(target)
            data = module_mgr.get_manifest(name)
            try:
                module_mgr.open_module(name, data)
            except Exception:
                logger.exception("Imported module '%s' could not be opened", name)
    return len(items)
