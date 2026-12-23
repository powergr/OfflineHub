"""
The queue and the installer, from "get this" to an installed, readable module.
Downloads are served by copying a local file, so no network is used.
"""

import json
import os
import shutil
import threading

import pytest

import core.downloader as dl
import core.installer as installer_module
from conftest import make_mbtiles, make_zim
from core.jobs import DownloadQueue, JobTracker

WIKI = "https://download.kiwix.org/zim/wp_2026-01.zim"
WIKI_NEW = "https://download.kiwix.org/zim/wp_2026-06.zim"


@pytest.fixture
def web(hub, tmp_path, monkeypatch):
    """url -> local file. A missing url fails like a dead server."""
    published = {
        WIKI: make_zim(tmp_path / "old.zim"),
        WIKI_NEW: make_zim(tmp_path / "new.zim", [("Sun", "Sun", "The sun is a star.")]),
    }
    current = {"url": WIKI}

    def download(url, dest, progress_cb=None, done_cb=None, checksum=None,
                 cancel_event=None, expected_size=0):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if url not in published:
            return done_cb(False, dest, "The server did not answer.")
        shutil.copy(published[url], dest)
        done_cb(True, dest)

    monkeypatch.setattr(hub.app.config["DOWNLOADER"], "download", download)
    monkeypatch.setattr(dl, "resolve_catalogue_entry",
                        lambda *a, **k: {"url": current["url"], "size": 1})
    monkeypatch.setattr(dl, "fetch_kiwix_checksum", lambda url: None)
    return {"files": published, "current": current}


ITEM = {"name": "Wiki", "emoji": "W", "description": "", "opds_name": "wp", "opds_flavour": None}


def _run(hub, job_id):
    hub.queue.join()
    return hub.app.config["JOBS"].describe(job_id)


def _manifest(hub, key):
    return json.loads((hub.dirs["modules"] / key / "manifest.json").read_text(encoding="utf-8"))


def _installer(hub):
    return hub.app.config["INSTALLER"]


def test_install_keeps_one_copy_and_records_where_it_came_from(hub, web):
    job = _run(hub, _installer(hub).zim("wiki", ITEM))
    assert job["success"], job["error"]
    assert os.listdir(hub.dirs["downloads"]) == []
    manifest = _manifest(hub, "wiki")
    assert manifest["source_url"] == WIKI and manifest["opds_name"] == "wp"
    assert hub.modules.get_zim_reader("wiki").search("volcano")


def test_update_swaps_in_the_new_version_while_the_old_one_is_open(hub, web):
    _run(hub, _installer(hub).zim("wiki", ITEM))
    hub.modules.get_zim_reader("wiki").search("volcano")  # someone is reading it

    web["current"]["url"] = WIKI_NEW
    job = _run(hub, _installer(hub).update("wiki"))
    assert job["success"], job["error"]
    assert _manifest(hub, "wiki")["source_url"] == WIKI_NEW
    assert hub.modules.get_zim_reader("wiki").search("star")
    assert [n for n in os.listdir(hub.dirs["modules"])] == ["wiki"]


def test_failed_update_leaves_the_old_version_working(hub, web):
    _run(hub, _installer(hub).zim("wiki", ITEM))
    web["current"]["url"] = "https://download.kiwix.org/zim/gone.zim"

    job = _run(hub, _installer(hub).update("wiki"))
    assert job["success"] is False and "server" in job["error"]
    assert _manifest(hub, "wiki")["source_url"] == WIKI
    assert hub.modules.get_zim_reader("wiki").search("volcano")


def test_failed_install_step_keeps_old_content_and_the_download(hub, web, monkeypatch):
    _run(hub, _installer(hub).zim("wiki", ITEM))
    web["current"]["url"] = WIKI_NEW

    def broken(*args, **kwargs):
        raise OSError("disk trouble")

    monkeypatch.setattr(json, "dump", broken)
    job = _run(hub, _installer(hub).update("wiki"))
    assert job["success"] is False
    assert _manifest(hub, "wiki")["source_url"] == WIKI
    assert os.listdir(hub.dirs["downloads"]) == ["wiki.zim"]
    assert os.listdir(hub.dirs["modules"]) == ["wiki"]


def test_a_failed_download_can_be_retried(hub, web):
    files = web["files"]
    saved = files.pop(WIKI)
    assert _run(hub, _installer(hub).zim("wiki", ITEM))["success"] is False
    files[WIKI] = saved
    assert _run(hub, _installer(hub).zim("wiki", ITEM))["success"] is True


def test_remove_deletes_the_module_and_leftovers(hub, web):
    _run(hub, _installer(hub).zim("wiki", ITEM))
    (hub.dirs["downloads"] / "wiki.zim.part").write_bytes(b"half")
    _installer(hub).remove("wiki")
    assert os.listdir(hub.dirs["modules"]) == [] and os.listdir(hub.dirs["downloads"]) == []


def test_world_map_is_cut_from_the_daily_build_like_the_others(hub, monkeypatch):
    asked = []
    monkeypatch.setattr(installer_module, "find_daily_build_url",
                        lambda: "https://build.protomaps.com/20260301.pmtiles")

    def extract(dest, name, bbox, maxzoom, progress_cb, cancel_event=None):
        asked.append((tuple(bbox), maxzoom))
        make_mbtiles(dest, "pbf")

    monkeypatch.setattr(installer_module, "extract_region", extract)
    job = _run(hub, _installer(hub).map_pack("map_world_overview"))
    assert job["success"], job["error"]
    assert asked == [((-180, -85, 180, 85), 6)]
    manifest = _manifest(hub, "map_world_overview")
    assert manifest["format"] == "vector" or manifest["format"] == "pbf"
    assert manifest["build_date"] == "20260301"
    assert os.listdir(hub.dirs["downloads"]) == []

    assert _run(hub, _installer(hub).update("map_world_overview"))["success"]


def test_country_map_records_its_build_date_and_can_be_refreshed(hub, monkeypatch):
    builds = iter(["20260101", "20260601"])
    monkeypatch.setattr(installer_module, "find_daily_build_url",
                        lambda: f"https://build.protomaps.com/{next(builds)}.pmtiles")
    monkeypatch.setattr(installer_module, "extract_country",
                        lambda iso, dest, progress_cb, cancel_event=None: make_mbtiles(dest, "pbf"))

    assert _run(hub, _installer(hub).country("CY"))["success"]
    assert _manifest(hub, "country_cy")["build_date"] == "20260101"

    hub.app.config["TILE_SERVER"].get_tile("country_cy", 0, 0, 0)  # map is open
    job = _run(hub, _installer(hub).update("country_cy"))
    assert job["success"], job["error"]
    assert _manifest(hub, "country_cy")["build_date"] == "20260601"


def test_helper_model_install_records_the_revision(hub, monkeypatch):
    key = "assistant_phi4_mini"
    monkeypatch.setattr(dl, "add_llm_checksums", lambda files, k: files)

    def download_set(files, dest_dir, progress_cb=None, done_cb=None, cancel_event=None):
        os.makedirs(dest_dir, exist_ok=True)
        for f in files:
            with open(f["dest"], "w") as handle:
                handle.write("x")
        done_cb(True, dest_dir)

    monkeypatch.setattr(hub.app.config["DOWNLOADER"], "download_set", download_set)
    job = _run(hub, _installer(hub).llm(key))
    assert job["success"], job["error"]
    assert _manifest(hub, key)["revision"] == dl.LLM_CATALOGUE[key]["revision"]

    _installer(hub).remove(key)
    assert os.listdir(hub.dirs["downloads"]) == []


def test_update_of_something_without_a_source_is_refused(hub):
    hub.add_module("mine", "pdf")
    assert _installer(hub).update("mine") is None
    assert _installer(hub).update("missing") is None


# ── The queue ────────────────────────────────────────────────────────────────

def test_jobs_run_one_at_a_time_in_order():
    queue = DownloadQueue(JobTracker())
    gate, order = threading.Event(), []

    def first(job_id):
        gate.wait(5)
        order.append("first")
        queue.tracker.done_cb(job_id)(True, "")

    a = queue.submit("a", "A", first)
    b = queue.submit("b", "B", lambda j: (order.append("second"), queue.tracker.done_cb(j)(True, "")))
    assert queue.tracker.describe(b)["state"] == "queued"
    assert [j["label"] for j in queue.tracker.active()] == ["A", "B"]
    gate.set()
    queue.join()
    assert order == ["first", "second"]
    assert queue.tracker.active() == [] and queue.tracker.describe(a)["state"] == "done"


def test_the_same_item_is_never_queued_twice_and_cancel_skips_it():
    queue = DownloadQueue(JobTracker())
    gate, ran = threading.Event(), []
    queue.submit("block", "Block", lambda j: (gate.wait(5), queue.tracker.done_cb(j)(True, "")))
    first = queue.submit("x", "X", ran.append)
    assert queue.submit("x", "X", ran.append) == first
    assert queue.tracker.cancel(first)
    gate.set()
    queue.join()
    assert ran == []


def test_a_crashing_job_does_not_stop_the_queue():
    queue = DownloadQueue(JobTracker())

    def crash(job_id):
        raise ValueError("boom")

    bad = queue.submit("a", "A", crash)
    good = queue.submit("b", "B", lambda j: queue.tracker.done_cb(j)(True, ""))
    queue.join()
    assert queue.tracker.get(bad)["error"] == "boom"
    assert queue.tracker.get(good)["success"] is True
