"""Copying the library to a USB stick and into another PC."""

import json
import threading
from collections import namedtuple

import pytest

import core.transfer as transfer
from conftest import make_zim

TYPES = {"zim", "mbtiles", "llm", "pdf"}


class _Manager:
    def __init__(self, modules_dir):
        self.dir, self.opened = modules_dir, []

    def get_manifest(self, name):
        return json.loads((self.dir / name / "manifest.json").read_text(encoding="utf-8"))

    def open_module(self, name, data):
        self.opened.append(name)


def _module(folder, name, kind="zim"):
    (folder / name / "content").mkdir(parents=True)
    (folder / name / "manifest.json").write_text(json.dumps({"name": name, "type": kind}), encoding="utf-8")
    make_zim(folder / name / "content" / f"{name}.zim")


@pytest.fixture
def library(tmp_path):
    source, usb, target = tmp_path / "pc1", tmp_path / "usb", tmp_path / "pc2"
    for folder in (source / "modules", source / "shared", usb, target / "modules", target / "shared"):
        folder.mkdir(parents=True)
    _module(source / "modules", "wiki")
    (source / "shared" / "0123456789ab" / "files").mkdir(parents=True)
    (source / "shared" / "0123456789ab" / "set.json").write_text('{"title": "S"}', encoding="utf-8")
    (source / "modules" / ".new-half").mkdir()
    (source / "modules" / ".new-half" / "file").write_text("x")
    return source, usb, target


def _export(source, usb, **kw):
    return transfer.export_library(str(usb), str(source / "modules"), str(source / "shared"), **kw)


def _import(usb, target, **kw):
    manager = _Manager(target / "modules")
    count = transfer.import_library(str(usb), manager, str(target / "modules"),
                                    str(target / "shared"), TYPES, **kw)
    return count, manager


def test_there_and_back(library):
    source, usb, target = library
    assert _export(source, usb) == 3
    assert not (usb / "OfflineHubLibrary" / "modules" / ".new-half").exists()
    assert _export(source, usb) == 0  # already there

    count, manager = _import(usb, target)
    assert count == 2 and manager.opened == ["wiki"]
    assert (target / "modules" / "wiki" / "content" / "wiki.zim").read_bytes() \
        == (source / "modules" / "wiki" / "content" / "wiki.zim").read_bytes()
    assert (target / "shared" / "0123456789ab" / "set.json").is_file()
    assert _import(usb, target)[0] == 0


def test_passwords_are_never_copied(library):
    source, usb, _ = library
    (source / "config.json").write_text("secret")
    _export(source, usb)
    assert not list(usb.rglob("config.json"))


def test_unknown_things_on_the_stick_are_skipped(library):
    source, usb, target = library
    _module(usb / "OfflineHubLibrary" / "modules", "strange", kind="program")
    (usb / "OfflineHubLibrary" / "shared" / "not-an-id").mkdir(parents=True)
    assert _import(usb, target)[0] == 0


def test_cancel_and_full_disk_leave_nothing_half_done(library, monkeypatch):
    source, usb, target = library
    _export(source, usb)
    stop = threading.Event()
    stop.set()
    with pytest.raises(transfer.TransferCancelled):
        _import(usb, target, cancel_event=stop)
    assert list((target / "modules").iterdir()) == []

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(transfer.shutil, "disk_usage", lambda path: usage(1, 1, 0))
    with pytest.raises(OSError, match="space"):
        _import(usb, target)


def test_a_folder_without_a_library(tmp_path):
    with pytest.raises(FileNotFoundError):
        transfer.import_library(str(tmp_path), None, "x", "y", TYPES)
    with pytest.raises(FileNotFoundError):
        transfer.export_library(str(tmp_path / "nope"), "x", "y")
