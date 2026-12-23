"""
updates: finds installed content that has a newer version.

It only ever LOOKS. Nothing is downloaded until the admin presses Update,
because these files are large and some people pay for their data.

A check runs quietly once a day. The result is kept on disk so the admin page
can show it at once, even when the PC has since gone offline.
"""

import json
import logging
import os
import threading
import time
from datetime import date, datetime

from core import content_list
from core.downloader import (
    CATALOGUE, LLM_CATALOGUE, MAPS_CATALOGUE, resolve_catalogue_entry,
)
from core.paths import BASE_DIR

logger = logging.getLogger(__name__)

UPDATES_PATH = os.path.join(BASE_DIR, "updates.json")
MAP_MAX_AGE_DAYS = 90
CHECK_EVERY = 24 * 3600


def _filename(url: str) -> str:
    """Kiwix serves the same file from several mirrors, so compare names."""
    return (url or "").split("?", 1)[0].rsplit("/", 1)[-1] or (url or "")


def _map_age_days(folder: str, data: dict, modules_dir: str) -> int:
    try:
        built = datetime.strptime(data.get("build_date") or "", "%Y%m%d").date()
    except ValueError:
        path = os.path.join(modules_dir, folder, "content", f"{folder}.mbtiles")
        try:
            built = date.fromtimestamp(os.path.getmtime(path))
        except OSError:
            return 0
    return (date.today() - built).days


def find_updates(module_mgr, modules_dir: str) -> dict:
    """
    Returns {"items": [...], "total_size": bytes, "online": bool,
    "checked_at": epoch}. "online" is False when lookups were needed and none
    of them could be made.
    """
    from core.map_extract import estimate_size_mb, load_countries, pick_maxzoom

    items, looked_up, failed = [], 0, 0
    for folder, data in module_mgr.list_modules():
        kind = data.get("type")
        size = None

        if kind == "zim":
            known = CATALOGUE.get(folder, {})
            opds_name = data.get("opds_name") or known.get("opds_name")
            source_url = data.get("source_url")
            if not opds_name or not source_url:
                continue
            looked_up += 1
            try:
                live = resolve_catalogue_entry(
                    opds_name, data.get("opds_flavour", known.get("opds_flavour")),
                    lang=data.get("lang") or known.get("lang", "eng"),
                )
            except Exception as exc:
                logger.info("Could not check %s: %s", folder, exc)
                failed += 1
                continue
            if _filename(live["url"]) != _filename(source_url):
                size = live["size"]

        elif kind == "mbtiles":
            world = MAPS_CATALOGUE.get(folder)
            if ((world or data.get("source") == "protomaps_daily_build")
                    and _map_age_days(folder, data, modules_dir) >= MAP_MAX_AGE_DAYS):
                countries = load_countries()
                iso = (data.get("iso") or "").upper()
                if world:
                    size = world["size"]
                elif iso in countries:
                    _zoom, tiles = pick_maxzoom(countries[iso][1])
                    size = int(estimate_size_mb(tiles) * 1024 * 1024)

        elif kind == "llm":
            entry = LLM_CATALOGUE.get(folder)
            if entry and data.get("revision") and data["revision"] != entry["revision"]:
                size = entry["size"]

        if size is not None:
            items.append({"key": folder, "name": data.get("name", folder), "size": size})

    return {
        "items": items,
        "total_size": sum(i["size"] for i in items),
        "online": not (looked_up and failed == looked_up),
        "checked_at": int(time.time()),
    }


class UpdateChecker:

    def __init__(self, module_mgr, modules_dir: str, path: str = UPDATES_PATH,
                 list_url: str = content_list.DEFAULT_URL):
        self.module_mgr = module_mgr
        self.modules_dir = modules_dir
        self.path = path
        self.list_url = list_url
        self._lock = threading.Lock()
        self._result = self._load()

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("items"), list):
                return data
        except (OSError, ValueError, AttributeError):
            pass
        return {"items": [], "total_size": 0, "online": True, "checked_at": 0}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self._result, f)
        except OSError:
            logger.exception("Could not save updates.json")

    def last(self) -> dict:
        """The most recent result, without any network access. Anything since
        removed or already updated is left out."""
        installed = {folder for folder, _ in self.module_mgr.list_modules()}
        items = [i for i in self._result["items"] if i["key"] in installed]
        return {**self._result, "items": items, "total_size": sum(i["size"] for i in items)}

    def check(self) -> dict:
        with self._lock:
            content_list.refresh(self.list_url)
            result = find_updates(self.module_mgr, self.modules_dir)
            if result["online"]:
                self._result = result
                self._save()
                return result
            return {**self.last(), "online": False}

    def forget(self, key: str):
        self._result["items"] = [i for i in self._result["items"] if i["key"] != key]
        self._save()

    def start(self, first_delay: int = 30):
        """Checks shortly after start-up and then daily, in the background."""
        def loop():
            time.sleep(first_delay)
            while True:
                try:
                    if time.time() - self._result.get("checked_at", 0) >= CHECK_EVERY:
                        self.check()
                    self.module_mgr.unload_idle_llm()
                except Exception:
                    logger.exception("Background check failed")
                time.sleep(300)

        threading.Thread(target=loop, daemon=True).start()
