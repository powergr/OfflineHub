"""
content_list: the small file that says which content goes in each collection.

A copy ships with the app (content-list.json). When there is internet, the app
also fetches the maintainer's current copy, so collections can change without
a new release. The list only NAMES Kiwix items: the app asks Kiwix itself for
the newest file, and nothing in the list can point a Kiwix item elsewhere.

Whoever can edit the hosted file controls what every PC is offered, so it is
validated field by field and any address must be HTTPS on an approved site.
"""

import json
import logging
import os
import re
import sys
from urllib.parse import urlsplit

import requests

from core import downloader
from core.paths import BASE_DIR

logger = logging.getLogger(__name__)

if getattr(sys, "frozen", False):
    _APP_ROOT = os.path.dirname(sys.executable)
else:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BUNDLED_PATH = os.path.join(_APP_ROOT, "content-list.json")
CACHE_PATH = os.path.join(BASE_DIR, "content-list.json")
DEFAULT_URL = "https://raw.githubusercontent.com/powergr/OfflineHub/master/content-list.json"

ALLOWED_HOSTS = {"huggingface.co", "files.laoutaris.org"}
SHELVES = ("lookup", "books", "health", "science", "travel", "videos", "code")
TIERS = ("essentials", "full")
_MAX_BYTES = 200_000

_KEY_RE = re.compile(r"[a-z0-9_]{1,60}")
_OPDS_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")

_collections: dict[str, dict[str, list[str]]] = {}


def is_allowed_url(url: str) -> bool:
    """HTTPS, and on a site this app is willing to download from."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    host = parts.hostname or ""
    return parts.scheme == "https" and (host in ALLOWED_HOSTS or host == "kiwix.org"
                                        or host.endswith(".kiwix.org"))


def _clean_item(item: dict) -> dict | None:
    """Returns a safe catalogue entry, or None if any required field is wrong."""
    if not isinstance(item, dict):
        return None
    opds = item.get("opds_name")
    name = item.get("name")
    if not isinstance(opds, str) or not _OPDS_RE.fullmatch(opds) or not isinstance(name, str) or not name:
        return None
    clean = {
        "name": name[:80],
        "emoji": str(item.get("emoji") or "📘")[:8],
        "description": str(item.get("description") or "")[:200],
        "opds_name": opds,
        "opds_flavour": None,
        "category": "more",
        "server": "zim",
    }
    flavour = item.get("opds_flavour")
    if isinstance(flavour, str) and _OPDS_RE.fullmatch(flavour):
        clean["opds_flavour"] = flavour
    lang = item.get("lang")
    if isinstance(lang, str) and re.fullmatch(r"[a-z]{3}", lang):
        clean["lang"] = lang
    if item.get("shelf") in SHELVES:
        clean["shelf"] = item["shelf"]
    if item.get("category") in dict(downloader.CATEGORIES):
        clean["category"] = item["category"]
    return clean


def apply(data: dict) -> bool:
    """Merges a parsed list into the catalogue. Returns False if unusable."""
    if not isinstance(data, dict) or data.get("version") != 1:
        return False

    items = data.get("items")
    if isinstance(items, dict):
        for key, item in items.items():
            clean = _clean_item(item)
            if clean and _KEY_RE.fullmatch(str(key)):
                downloader.CATALOGUE[key] = clean
                downloader.invalidate_catalogue()

    collections = data.get("collections")
    if isinstance(collections, dict):
        for lang, tiers in collections.items():
            if not isinstance(tiers, dict):
                continue
            for tier in TIERS:
                keys = tiers.get(tier)
                if isinstance(keys, list):
                    known = [k for k in keys if isinstance(k, str) and k in downloader.CATALOGUE]
                    if known:
                        _collections.setdefault(str(lang), {})[tier] = known

    models = data.get("models")
    if isinstance(models, dict):
        # A newer tested revision of a model already known to the app.
        for key, model in models.items():
            revision = model.get("revision") if isinstance(model, dict) else None
            if key in downloader.LLM_CATALOGUE and isinstance(revision, str) \
                    and re.fullmatch(r"[0-9a-f]{40}", revision):
                downloader.LLM_CATALOGUE[key]["revision"] = revision
    return True


def _read(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load():
    """Applies the bundled list, then the last copy fetched from the internet."""
    for path in (BUNDLED_PATH, CACHE_PATH):
        data = _read(path)
        if data is not None:
            apply(data)


def refresh(url: str = DEFAULT_URL, timeout: int = 10) -> bool:
    """Fetches the hosted list. Quietly does nothing when offline or invalid."""
    if not is_allowed_url(url) and urlsplit(url).hostname != "raw.githubusercontent.com":
        logger.warning("Ignoring content list on an unapproved site: %s", url)
        return False
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        if len(resp.content) > _MAX_BYTES:
            return False
        data = json.loads(resp.content.decode("utf-8"))
        if not apply(data):
            return False
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as exc:
        logger.info("Content list not refreshed (normal without internet, the built-in list stays): %s", exc)
        return False
    return True


def collections_for(lang: str) -> dict[str, list[str]]:
    return _collections.get(lang) or _collections.get("en", {})
