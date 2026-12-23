"""
The parts that talk to Windows, the network or the tray. Every one of those is
faked here, so running the tests changes nothing on this computer.
"""

import json
import logging
import os
import sys
import threading
import time
import types

import pytest

import core.hotspot as hotspot


# ── Start with Windows ──────────────────────────────────────────────────────

class FakeRegistry:
    def __init__(self, monkeypatch):
        import contextlib
        import winreg

        self.values = {}
        monkeypatch.setattr(winreg, "OpenKey", lambda *a, **k: contextlib.nullcontext("run-key"))
        monkeypatch.setattr(winreg, "SetValueEx",
                            lambda key, name, _r, _t, value: self.values.__setitem__(name, value))
        monkeypatch.setattr(winreg, "DeleteValue", self.delete)

    def delete(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


def test_autostart_writes_the_quoted_program_path(monkeypatch):
    import core.blueprints.admin as admin

    registry = FakeRegistry(monkeypatch)
    program = r"C:\Program Files\Offline Hub\OfflineHub.exe"
    monkeypatch.setattr(admin, "installed_program", lambda: program)
    # What the compiled program really reports: a python.exe beside it.
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Offline Hub\python.exe")
    admin._set_autostart(True)
    assert registry.values == {"OfflineHub": f'"{program}"'}
    admin._set_autostart(False)
    assert registry.values == {}
    admin._set_autostart(False)  # switching off twice is fine


def test_autostart_from_source_starts_the_app_not_a_bare_python(monkeypatch):
    import core.blueprints.admin as admin

    monkeypatch.setattr(admin, "installed_program", lambda: None)
    monkeypatch.setattr(sys, "executable", r"C:\Python\python.exe")
    command = admin._autostart_command()
    assert command.startswith(r'"C:\Python\pythonw.exe" "')
    script = command.split('"')[3]
    assert script.endswith("main.py") and os.path.isfile(script)


@pytest.mark.parametrize("running, expected", [
    (r"C:\Apps\OfflineHub.exe", r"C:\Apps\OfflineHub.exe"),
    (r"C:\Python\python.exe", None), (r"C:\Python\pythonw.exe", None), ("", None),
])
def test_finding_the_installed_program(monkeypatch, running, expected):
    from core import paths

    def fake_name(_module, buffer, _size):
        buffer.value = running

    kernel = types.SimpleNamespace(GetModuleFileNameW=fake_name)
    monkeypatch.setattr(paths.ctypes, "windll", types.SimpleNamespace(kernel32=kernel))
    assert paths.installed_program() == expected


# ── Addresses ───────────────────────────────────────────────────────────────

def test_addresses_leave_out_ones_phones_cannot_use(monkeypatch):
    from core import connect

    found = ["127.0.0.1", "169.254.3.4", "192.168.1.7", "192.168.137.1"]
    monkeypatch.setattr(connect.socket, "gethostbyname_ex", lambda name: (name, [], found))
    assert connect.list_addresses() == ["192.168.1.7", "192.168.137.1"]

    def broken(name):
        raise OSError("no network")

    monkeypatch.setattr(connect.socket, "gethostbyname_ex", broken)
    assert connect.list_addresses() == []


@pytest.mark.parametrize("own, expected", [
    ("192.168.1.7", "192.168.1.7"), ("127.0.0.1", None), ("0.0.0.0", None),
    ("169.254.1.1", None), (OSError("unreachable"), None),
])
def test_default_route_address(monkeypatch, own, expected):
    from core import connect

    class FakeSocket:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def connect(self, where):
            if isinstance(own, OSError):
                raise own

        def getsockname(self):
            return (own, 5000)

    monkeypatch.setattr(connect.socket, "socket", FakeSocket)
    assert connect.default_route_address() == expected


# ── Hotspot ─────────────────────────────────────────────────────────────────

def _manager():
    return hotspot.HotspotManager({"hotspot": {"ssid": "Room 4", "password": "secret-pass"}})


def test_starting_without_administrator_rights_explains_itself(monkeypatch):
    monkeypatch.setattr(hotspot, "is_admin", lambda: False)
    ok, message = _manager().start()
    assert ok is False and "Administrator" in message


@pytest.mark.parametrize("winrt, netsh, ok", [
    ((True, "on"), (False, "no"), True),
    ((False, "no winrt"), (True, "netsh on"), True),
    ((False, "no winrt"), (False, "no netsh"), False),
])
def test_start_tries_the_modern_way_then_the_old_way(monkeypatch, winrt, netsh, ok):
    monkeypatch.setattr(hotspot, "is_admin", lambda: True)
    manager = _manager()
    used = []
    manager._try_winrt = lambda ssid, pw: used.append(("winrt", ssid, pw)) or winrt
    manager._try_netsh = lambda ssid, pw: used.append(("netsh", ssid, pw)) or netsh
    result, message = manager.start()
    assert result is ok and manager.is_running() is ok
    assert used[0] == ("winrt", "Room 4", "secret-pass")
    assert len(used) == (1 if winrt[0] else 2)
    if not ok:
        assert "no winrt" in message and "no netsh" in message


@pytest.mark.parametrize("fails_at, ok", [(None, True), ("start", False)])
def test_the_old_netsh_way(monkeypatch, fails_at, ok):
    ran = []

    def fake_run(command, **kwargs):
        ran.append(command)
        failed = fails_at == "start" and command[2:4] == ["start", "hostednetwork"]
        return types.SimpleNamespace(returncode=1 if failed else 0, stdout="driver says no", stderr="")

    monkeypatch.setattr(hotspot.subprocess, "run", fake_run)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    result, message = _manager()._try_netsh("Room 4", "secret-pass")
    assert result is ok
    assert any("ssid=Room 4" in command for command in ran)
    if not ok:
        assert "driver says no" in message


def test_connected_devices_are_read_from_the_arp_table(monkeypatch):
    table = (
        "Interface: 192.168.137.1\n"
        "  192.168.137.20        aa-bb-cc-dd-ee-01     static\n"
        "  192.168.137.31        aa-bb-cc-dd-ee-02     dynamic\n"
        "  192.168.137.255       ff-ff-ff-ff-ff-ff     static\n"
        "  192.168.1.5           aa-bb-cc-dd-ee-03     dynamic\n"
    )
    monkeypatch.setattr(hotspot.subprocess, "check_output", lambda *a, **k: table)
    devices = _manager().list_connected_devices()
    assert len(devices) == 2
    assert "192.168.137.20" in devices[0] and "192.168.137.31" in devices[1]

    def no_arp(*args, **kwargs):
        raise OSError("arp is missing")

    monkeypatch.setattr(hotspot.subprocess, "check_output", no_arp)
    assert _manager().list_connected_devices() == []


def test_local_ip_prefers_the_hotspot_only_when_it_is_in_use(monkeypatch):
    seen = []
    monkeypatch.setattr(hotspot.connect, "primary_address", lambda using: seen.append(using) or "10.0.0.2")
    manager = _manager()
    assert manager.get_local_ip() == "10.0.0.2"
    manager.config["connect_mode"] = "hotspot"
    manager.get_local_ip()
    assert seen == [False, True]


def test_opening_the_windows_hotspot_page(monkeypatch):
    opened = []
    monkeypatch.setattr(hotspot.subprocess, "Popen", lambda command, **k: opened.append(command))
    _manager().open_windows_hotspot_settings()
    assert opened == [["ms-settings:network-mobilehotspot"]]


# ── Downloads and maps ──────────────────────────────────────────────────────

def test_searching_the_online_library(monkeypatch):
    import core.downloader as downloader

    feed = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><name>klexikon</name><flavour>nopic</flavour><title>Klexikon</title>
        <summary>For children</summary><language>deu</language><articleCount>3200</articleCount>
        <link rel="http://opds-spec.org/acquisition/open-access" type="application/x-zim"
              href="https://example.org/klexikon.zim.meta4" length="11000000"/></entry>
      <entry><name>no-download</name><title>Nothing to fetch</title></entry>
    </feed>"""
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append(params)
        return types.SimpleNamespace(content=feed, raise_for_status=lambda: None)

    monkeypatch.setattr(downloader.requests, "get", fake_get)
    results = downloader.search_catalogue("klex", lang="deu")
    assert [r["name"] for r in results] == ["klexikon"]
    assert results[0]["url"] == "https://example.org/klexikon.zim"
    assert results[0]["size"] == 11000000 and results[0]["article_count"] == 3200
    downloader.search_catalogue("klex", lang="")
    assert asked[0]["lang"] == "deu" and "lang" not in asked[1]


@pytest.mark.parametrize("text, number", [("12", 12), ("", 0), (None, 0), ("many", 0)])
def test_article_counts_that_are_not_numbers(text, number):
    from core.downloader import _int

    assert _int(text) == number


def test_the_newest_map_build_is_found_and_remembered(monkeypatch):
    import core.map_extract as map_extract

    asked = []

    def fake_head(url, timeout=None):
        asked.append(url)
        if len(asked) == 1:
            raise map_extract.requests.ConnectionError("flaky")
        return types.SimpleNamespace(status_code=200 if len(asked) == 3 else 404)

    monkeypatch.setattr(map_extract, "_build_url_cache", None)
    monkeypatch.setattr(map_extract.requests, "head", fake_head)
    url = map_extract.find_daily_build_url()
    assert url == asked[2] and url.endswith(".pmtiles")
    assert map_extract.find_daily_build_url() == url and len(asked) == 3

    monkeypatch.setattr(map_extract.requests, "head",
                        lambda url, timeout=None: types.SimpleNamespace(status_code=404))
    with pytest.raises(RuntimeError):
        map_extract.find_daily_build_url(force=True)


@pytest.mark.parametrize("stored", [b"plain tile", "gzip"])
def test_vector_tiles_are_served(hub, stored):
    import gzip
    import sqlite3

    folder = hub.add_module("map_x", "mbtiles")
    data = gzip.compress(b"vector tile") if stored == "gzip" else stored
    hub.app.config["TILE_SERVER"].close_all()
    db = sqlite3.connect(folder / "content" / "map_x.mbtiles")
    db.execute("update tiles set tile_data = ?", (data,))
    db.commit()
    db.close()

    response = hub.visitor().get("/tiles/map_x/0/0/0.pbf")
    assert response.status_code == 200 and response.mimetype == "application/x-protobuf"
    body = response.data
    if response.headers.get("Content-Encoding") == "gzip":
        body = gzip.decompress(body)
    assert body == (b"vector tile" if stored == "gzip" else stored)
    assert hub.visitor().get("/tiles/map_x/5/1/1.pbf").status_code == 404
    assert hub.visitor().get("/tiles/missing/0/0/0.pbf").status_code == 404


# ── The helper ──────────────────────────────────────────────────────────────

def test_the_helper_knows_when_it_is_busy_and_can_be_freed():
    from core.llm_engine import LLMEngine

    engine = LLMEngine("no-such-folder")
    assert engine.busy is False
    ticket = engine._queue.take_ticket()
    assert engine.busy is True and engine._queue.pending() is True
    assert engine._queue.position(ticket) == 0
    engine._queue.done()
    assert engine.busy is False

    engine._model = engine._tokenizer = object()
    engine.unload()
    assert engine._model is None and engine._tokenizer is None
    engine._model = object()
    engine.close()
    assert engine._model is None


def test_an_unused_helper_gives_its_memory_back():
    from core.module_manager import ModuleManager

    class Registry:
        def __init__(self):
            self.engine = types.SimpleNamespace(busy=False)
            self.unloaded = []

        def get_handle(self, folder):
            return self.engine

        def unload(self, folder):
            self.unloaded.append(folder)

    registry = Registry()
    manager = ModuleManager(registry)
    assert manager.unload_idle_llm() is False  # nothing loaded

    manager._llm_loaded_module = "helper"
    manager._llm_last_used = time.monotonic()
    assert manager.unload_idle_llm(idle_seconds=900) is False  # just used

    manager._llm_last_used = time.monotonic() - 1000
    registry.engine.busy = True
    assert manager.unload_idle_llm(idle_seconds=900) is False  # still answering

    registry.engine.busy = False
    assert manager.unload_idle_llm(idle_seconds=900) is True
    assert registry.unloaded == ["helper"] and manager._llm_loaded_module is None


# ── Background checks and logging ───────────────────────────────────────────

class _Stop(BaseException):
    pass


@pytest.mark.parametrize("age, checks", [(48 * 3600, 1), (60, 0)])
def test_the_daily_update_check(monkeypatch, tmp_path, age, checks):
    import core.updates as updates

    freed, checked, waits = [], [], []
    manager = types.SimpleNamespace(unload_idle_llm=lambda: freed.append(True))
    checker = updates.UpdateChecker(manager, str(tmp_path), path=str(tmp_path / "u.json"))
    checker._result = {"checked_at": time.time() - age}
    checker.check = lambda: checked.append(True)

    def fake_sleep(seconds):
        waits.append(seconds)
        if len(waits) > 1:
            raise _Stop

    class RunNow:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            with pytest.raises(_Stop):
                self.target()

    monkeypatch.setattr(updates.time, "sleep", fake_sleep)
    monkeypatch.setattr(updates.threading, "Thread", RunNow)
    checker.start(first_delay=5)
    assert waits == [5, 300] and len(checked) == checks and freed == [True]


def test_logging_goes_to_a_file_once(monkeypatch, tmp_path):
    import core.logging_setup as logging_setup

    log = tmp_path / "logs" / "offlinehub.log"
    monkeypatch.setattr(logging_setup, "LOG_DIR", str(log.parent))
    monkeypatch.setattr(logging_setup, "LOG_FILE", str(log))
    monkeypatch.setattr(logging_setup, "_configured", False)
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        logging_setup.setup_logging()
        logging_setup.setup_logging()  # a second call adds nothing
        added = [h for h in root.handlers if h not in before]
        assert len(added) == 2
        logging.getLogger("test").warning("written down")
        for handler in added:
            handler.flush()
        assert "written down" in log.read_text(encoding="utf-8")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(level)


# ── The program itself (main.py) ────────────────────────────────────────────

@pytest.fixture
def main_module(monkeypatch, tmp_path):
    import main

    monkeypatch.setattr(main, "CONFIG_PATH", str(tmp_path / "config.json"))
    return main


def test_settings_are_saved_and_old_files_get_new_defaults(main_module):
    fresh = main_module.load_config()
    assert fresh["first_run"] is True and fresh["portal_port"] == 8000

    with open(main_module.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"first_run": False, "version": "0.0.1"}, f)
    old = main_module.load_config()
    assert old["first_run"] is False and old["connect_mode"] == "hotspot"
    assert old["version"] != "0.0.1"

    old["portal_port"] = 9001
    main_module.save_config(old)
    assert main_module.load_config()["portal_port"] == 9001


class FakeTray:
    """Stands in for pystray: keeps the menu so the test can click it."""

    class Menu:
        def __init__(self, *items):
            self.items = items

    class MenuItem:
        def __init__(self, text, action, default=False):
            self.text, self.action = text, action

    class Icon:
        def __init__(self, name, image, title, menu):
            self.menu, self.stopped = menu, False

        def stop(self):
            self.stopped = True

        def click(self, text):
            next(i for i in self.menu.items if i.text == text).action(self, None)


def test_the_tray_menu_opens_pages_and_quits_cleanly(main_module, monkeypatch):
    monkeypatch.setitem(sys.modules, "pystray", FakeTray)
    opened, done, watchdogs = [], [], []
    monkeypatch.setattr(main_module.webbrowser, "open", opened.append)

    class NeverRun:
        def __init__(self, target, daemon=None):
            watchdogs.append(target)

        def start(self):
            pass

    monkeypatch.setattr(main_module, "threading", types.SimpleNamespace(Thread=NeverRun))

    def part(name, method):
        def call():
            done.append(name)
            if name == "registry":
                raise RuntimeError("one part failing must not stop the rest")
        return types.SimpleNamespace(**{method: call})

    icon, _quit = main_module._build_tray(
        {"portal_port": 8123}, part("server", "shutdown"), part("hotspot", "stop"),
        part("registry", "unload_all"), part("tiles", "close_all"))
    icon.click("Open Library")
    icon.click("Open Admin")
    assert opened == ["http://127.0.0.1:8123/", "http://127.0.0.1:8123/admin"]

    icon.click("Quit")
    assert icon.stopped and done == ["registry", "tiles", "hotspot", "server"]

    exits = []
    monkeypatch.setattr(main_module, "time", types.SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(main_module.os, "_exit", exits.append)
    watchdogs[0]()  # what happens if quitting hangs
    assert exits == [1]


def _fake_start(main_module, monkeypatch, hub, first_instance, config):
    import core.app_factory as app_factory
    import core.downloader as downloader
    import core.single_instance as single_instance
    import werkzeug.serving

    seen = {"opened": [], "served": threading.Event(), "quit": threading.Event()}
    monkeypatch.setattr(main_module, "setup_logging", lambda: None)
    monkeypatch.setattr(main_module, "load_config", lambda: config)
    monkeypatch.setattr(main_module.webbrowser, "open", seen["opened"].append)
    monkeypatch.setattr(single_instance, "acquire", lambda: first_instance)
    monkeypatch.setattr(downloader, "remove_duplicate_downloads", lambda folder: 3 * 1024 ** 3)
    monkeypatch.setattr(app_factory, "create_app", lambda cfg, save: hub.app)
    monkeypatch.setattr(werkzeug.serving, "make_server", lambda *a, **k: types.SimpleNamespace(
        serve_forever=seen["served"].set))
    hub.app.config["UPDATES"] = types.SimpleNamespace(start=lambda: seen.update(updates=True))
    hub.app.config["HOTSPOT_MGR"] = types.SimpleNamespace(start=lambda: seen.update(hotspot=True))
    monkeypatch.setattr(main_module, "_build_tray", lambda *a: (
        types.SimpleNamespace(run=lambda: None), lambda tray: seen["quit"].set()))
    return seen


def test_starting_the_program(main_module, monkeypatch, hub):
    config = {"first_run": True, "portal_port": 8123, "hotspot": {"enabled": True}}
    seen = _fake_start(main_module, monkeypatch, hub, True, config)
    main_module.main()
    assert seen["served"].wait(5) and seen["updates"]
    assert seen["opened"] == ["http://127.0.0.1:8123/admin/setup"]

    assert hub.visitor("192.168.1.50").post("/_internal/quit").status_code == 403
    assert not seen["quit"].is_set()
    assert hub.visitor("127.0.0.1").post("/_internal/quit").status_code == 204
    assert seen["quit"].wait(5)


def test_a_second_copy_only_opens_the_first_one(main_module, monkeypatch, hub):
    seen = _fake_start(main_module, monkeypatch, hub, False, {"portal_port": 8123, "hotspot": {}})
    main_module.main()
    assert seen["opened"] == ["http://127.0.0.1:8123/"] and not seen["served"].is_set()
