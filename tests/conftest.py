"""
Shared pytest fixtures.

core/module_manager.py and core/downloader.py hardcode C:\\OfflineHub as
their base directory (MODULES_DIR / DOWNLOAD_DIR are computed once, at
import time). Tests must never touch that real directory, so every test
that installs/downloads anything uses the `isolated_dirs` fixture below,
which monkeypatches those module-level constants to a pytest tmp_path for
the duration of the test.
"""

import atexit
import os
import shutil
import tempfile

# Must happen before any core module is imported: they read it at import time.
_HOME = tempfile.mkdtemp(prefix="offlinehub-tests-")
os.environ["OFFLINEHUB_HOME"] = _HOME
atexit.register(shutil.rmtree, _HOME, True)

import pytest


@pytest.fixture
def isolated_dirs(tmp_path, monkeypatch):
    modules_dir = tmp_path / "modules"
    downloads_dir = tmp_path / "downloads"
    modules_dir.mkdir()
    downloads_dir.mkdir()

    import core.downloader as downloader
    import core.module_manager as module_manager
    import core.tileserver as tileserver

    monkeypatch.setattr(module_manager, "MODULES_DIR", str(modules_dir))
    monkeypatch.setattr(downloader, "MODULES_DIR", str(modules_dir))
    monkeypatch.setattr(downloader, "DOWNLOAD_DIR", str(downloads_dir))
    monkeypatch.setattr(tileserver, "MODULES_DIR", str(modules_dir))

    return {"modules": modules_dir, "downloads": downloads_dir}


@pytest.fixture(autouse=True)
def _no_shared_state(tmp_path, monkeypatch):
    """Keeps one test's sets, update results, catalogue changes, cached
    lookups and failed logins from reaching the next."""
    import core.blueprints.admin as admin
    import core.blueprints.teacher as teacher
    import core.content_list as content_list
    import core.downloader as downloader
    import core.shared_sets as shared_sets
    import core.updates as updates

    monkeypatch.setattr(shared_sets, "SHARED_DIR", str(tmp_path / "shared"))
    monkeypatch.setattr(updates, "UPDATES_PATH", str(tmp_path / "updates.json"))
    monkeypatch.setattr(content_list, "CACHE_PATH", str(tmp_path / "content-list.json"))
    monkeypatch.setattr(downloader, "CATALOGUE", dict(downloader.CATALOGUE))
    monkeypatch.setattr(content_list, "_collections", {})
    downloader.invalidate_catalogue()
    admin._lockout._failures.clear()
    teacher._lockout._failures.clear()
    yield
    downloader.invalidate_catalogue()


def make_zim(path, pages=None, main=None):
    """A real, tiny ZIM with a full-text index. pages = [(path, title, text)]."""
    from libzim.writer import Creator, Hint, Item, StringProvider

    pages = pages or [
        ("Volcano", "Volcano", "A volcano is a mountain that erupts hot lava."),
        ("River", "River", "A river carries fresh water down to the sea."),
    ]

    class Page(Item):
        def __init__(self, page_path, title, text):
            super().__init__()
            self.page_path, self.title, self.text = page_path, title, text

        def get_path(self):
            return self.page_path

        def get_title(self):
            return self.title

        def get_mimetype(self):
            return "text/html"

        def get_contentprovider(self):
            return StringProvider(f"<html><body><h1>{self.title}</h1><p>{self.text}</p></body></html>")

        def get_hints(self):
            return {Hint.FRONT_ARTICLE: True}

    # The writer leaves temporary index folders next to its output, so build
    # elsewhere and keep only the finished file.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        built = os.path.join(scratch, "built.zim")
        with Creator(built).config_indexing(True, "eng") as creator:
            creator.set_mainpath(main or pages[0][0])
            for page in pages:
                creator.add_item(Page(*page))
            creator.add_metadata("Title", "Test")
        shutil.move(built, str(path))
    return str(path)


def make_mbtiles(path, fmt="png", bounds="-1,50,1,52"):
    import sqlite3

    db = sqlite3.connect(str(path))
    db.execute("create table metadata (name text, value text)")
    db.execute("create table tiles (zoom_level int, tile_column int, tile_row int, tile_data blob)")
    db.executemany("insert into metadata values (?, ?)",
                   [("format", fmt), ("bounds", bounds), ("maxzoom", "3")])
    db.execute("insert into tiles values (0, 0, 0, ?)", (b"tile-bytes",))
    db.commit()
    db.close()
    return str(path)


class Hub:
    """One isolated app plus shortcuts to put content in it."""

    def __init__(self, app, config, dirs, saved):
        self.app, self.config, self.dirs, self.saved = app, config, dirs, saved
        self.modules = app.config["MODULE_MGR"]
        self.shared = app.config["SHARED"]
        self.queue = app.config["QUEUE"]

    def visitor(self, ip="192.168.1.50"):
        client = self.app.test_client()
        client.environ_base["REMOTE_ADDR"] = ip
        return client

    def admin(self):
        """A logged-in client that sends the CSRF token by itself."""
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["admin_authed"] = True
            session["csrf_token"] = "test-token"
        client.environ_base["HTTP_X_CSRF_TOKEN"] = "test-token"
        return client

    def add_module(self, key, kind, name=None, extra=None, filename=None, content=None):
        import json

        folder = self.dirs["modules"] / key
        (folder / "content").mkdir(parents=True)
        manifest = {"name": name or key, "emoji": "X", "type": kind, "description": "", **(extra or {})}
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if kind == "zim":
            make_zim(folder / "content" / (filename or f"{key}.zim"), content)
        elif kind == "mbtiles":
            make_mbtiles(folder / "content" / (filename or f"{key}.mbtiles"))
        elif kind == "pdf":
            from test_pdf_reader import _make_pdf
            (folder / "content" / f"{key}.pdf").write_bytes(
                _make_pdf(content or ["Welcome to school", "Volcano safety drill"]))
        self.modules.open_module(key, manifest)
        return folder


@pytest.fixture
def hub(isolated_dirs, tmp_path, monkeypatch):
    import core.app_factory as app_factory
    import core.hotspot
    from core.usage_stats import UsageTracker

    usage = str(tmp_path / "usage.json")
    monkeypatch.setattr(app_factory, "UsageTracker", lambda: UsageTracker(path=usage))
    # Never ask this computer about its real network or hotspot.
    monkeypatch.setattr(core.hotspot.HotspotManager, "get_local_ip", lambda self: "192.168.1.10")
    monkeypatch.setattr(core.hotspot.HotspotManager, "is_running", lambda self: False)
    monkeypatch.setattr("core.connect.list_addresses", lambda: ["192.168.1.10"])

    config = {
        "first_run": False, "secret_key": "test-key", "language": "en", "portal_port": 8000,
        "hotspot": {"ssid": "OfflineHub", "password": "offlinehub2026", "enabled": False},
        "autostart": False, "admin_password_hash": "", "admin_password_salt": "",
    }
    saved = []
    app = app_factory.create_app(config, lambda cfg: saved.append(dict(cfg)))
    app.config["TESTING"] = True
    built = Hub(app, config, isolated_dirs, saved)
    yield built
    built.modules.registry.unload_all()
    app.config["TILE_SERVER"].close_all()
