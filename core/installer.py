"""
installer: turns "get this item" into a queued job that downloads, checks and
installs it. The admin routes stay thin, and every kind of content goes
through the same queue.
"""

import logging
import os
import shutil

from core import downloader as dl
from core.map_extract import ExtractionCancelled, extract_country, find_daily_build_url, load_countries, extract_region

logger = logging.getLogger(__name__)


class Installer:

    def __init__(self, downloader, module_mgr, queue, tile_server, updates=None):
        self.downloader = downloader
        self.module_mgr = module_mgr
        self.queue = queue
        self.tracker = queue.tracker
        self.tile_server = tile_server
        self.updates = updates

    # ── Public: each returns a job id straight away ──────────────────────────

    def zim(self, key: str, item: dict, replace: bool = False) -> str:
        """`item` needs "opds_name" (address is looked up) or "url"."""
        item = dict(item)

        def run(job_id):
            if item.get("opds_name") and not item.get("url"):
                live = dl.resolve_catalogue_entry(
                    item["opds_name"], item.get("opds_flavour"), lang=item.get("lang", "eng"))
                item["url"] = live["url"]
            item.setdefault("shelf", dl.shelf_for(key, item.get("opds_name"), item.get("url")))
            self._fetch(job_id, item["url"], f"{key}.zim",
                        dl.fetch_kiwix_checksum(item["url"]), 0,
                        lambda path: self.module_mgr.install_from_download(
                            key, item, path, replace=replace))

        return self._submit(key, item.get("name", key), run)

    def map_pack(self, key: str, replace: bool = False) -> str:
        item = dict(dl.MAPS_CATALOGUE[key])

        def run(job_id):
            self._extract(job_id, key,
                          lambda dest, **kw: extract_region(
                              dest, item["name"], item["bbox"], item["maxzoom"], **kw),
                          lambda path, build: self.module_mgr.install_map_from_download(
                              key, item, path, replace=replace,
                              before_swap=self.tile_server.close, build_date=build))

        return self._submit(key, item["name"], run)

    def country(self, iso: str, replace: bool = False) -> str:
        name, _bbox = load_countries()[iso]
        key = f"country_{iso.lower()}"

        def run(job_id):
            self._extract(job_id, key,
                          lambda dest, **kw: extract_country(iso, dest, **kw),
                          lambda path, build: self.module_mgr.install_extracted_map(
                              iso, name, path, replace=replace,
                              before_swap=self.tile_server.close, build_date=build))

        return self._submit(key, f"Map: {name}", run)

    def llm(self, key: str, replace: bool = False) -> str:
        item = dict(dl.LLM_CATALOGUE[key])

        def run(job_id):
            files, dest_dir = dl.llm_download_plan(key)
            dl.add_llm_checksums(files, key)
            self.downloader.download_set(
                files, dest_dir, self.tracker.progress_cb(job_id),
                self.tracker.done_cb(job_id, lambda path: self.module_mgr.install_llm_from_download(
                    key, item, path, replace=replace)),
                cancel_event=self.tracker.cancel_event(job_id))

        return self._submit(key, item["name"], run)

    def remove(self, key: str):
        """Deletes a module and anything left over from downloading it."""
        # TileServer holds its own connection to a map, which would block the delete.
        self.tile_server.close(key)
        self.module_mgr.remove(key)
        for name in (f"{key}.zim", f"{key}.mbtiles"):
            for suffix in ("", ".part", ".part.url"):
                path = os.path.join(dl.DOWNLOAD_DIR, name + suffix)
                if os.path.isfile(path):
                    os.remove(path)
        if key in dl.LLM_CATALOGUE:
            shutil.rmtree(os.path.join(dl.DOWNLOAD_DIR, key), ignore_errors=True)
        if self.updates:
            self.updates.forget(key)

    def update(self, key: str) -> str | None:
        """Re-fetches an installed module from its source. None if it has none."""
        data = self.module_mgr.get_manifest(key)
        if not data:
            return None
        kind = data.get("type")
        if kind == "zim":
            known = dl.CATALOGUE.get(key, {})
            opds_name = data.get("opds_name") or known.get("opds_name")
            if not opds_name:
                return None
            item = {
                "name": data.get("name", key), "emoji": data.get("emoji", "📘"),
                "description": data.get("description", ""), "opds_name": opds_name,
                "opds_flavour": data.get("opds_flavour", known.get("opds_flavour")),
                "lang": data.get("lang") or known.get("lang", "eng"), "shelf": data.get("shelf"),
            }
            return self.zim(key, item, replace=True)
        if kind == "mbtiles":
            iso = (data.get("iso") or "").upper()
            if data.get("source") == "protomaps_daily_build" and iso in load_countries():
                return self.country(iso, replace=True)
            return self.map_pack(key, replace=True) if key in dl.MAPS_CATALOGUE else None
        if kind == "llm" and key in dl.LLM_CATALOGUE:
            return self.llm(key, replace=True)
        return None

    # ── Internal ─────────────────────────────────────────────────────────────

    def _extract(self, job_id, key, extract, install):
        """Builds a map from today's data, then installs it."""
        dest = os.path.join(dl.DOWNLOAD_DIR, f"{key}.mbtiles")
        os.makedirs(dl.DOWNLOAD_DIR, exist_ok=True)
        try:
            build = find_daily_build_url().rsplit("/", 1)[-1].split(".")[0]
            extract(dest, progress_cb=self.tracker.progress_cb(job_id),
                    cancel_event=self.tracker.cancel_event(job_id))
        except ExtractionCancelled:
            self.tracker.done_cb(job_id)(False, "", "Cancelled")
            return
        self.tracker.done_cb(job_id, lambda path: install(path, build))(True, dest)

    def _submit(self, key, label, run) -> str:
        def wrapped(job_id):
            run(job_id)
            job = self.tracker.get(job_id)
            if job["success"] and self.updates:
                self.updates.forget(key)

        return self.queue.submit(key, label, wrapped)

    def _fetch(self, job_id, url, filename, checksum, size, install):
        dest = os.path.join(dl.DOWNLOAD_DIR, filename)
        done = self.tracker.done_cb(job_id, install)
        # A finished download whose install failed is not fetched twice.
        if checksum and os.path.isfile(dest) and dl.verify_checksum(dest, checksum):
            done(True, dest)
            return
        self.downloader.download(
            url, dest, self.tracker.progress_cb(job_id), done, checksum=checksum,
            cancel_event=self.tracker.cancel_event(job_id), expected_size=size)
