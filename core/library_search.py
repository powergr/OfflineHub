"""
library_search: one search box over everything a visitor can open. Shared
sets first, then every encyclopedia and book, then documents and maps.
"""

import logging
from urllib.parse import quote

from core.downloader import CATALOGUE, shelf_for
from core.retrieval import search_any

logger = logging.getLogger(__name__)

_SHELF_ORDER = ("lookup", "health", "books", "travel", "science", "videos", "code")


def module_shelf(folder: str, data: dict) -> str:
    """Which home-page tile a module belongs under."""
    kind = data.get("type")
    if kind == "mbtiles":
        return "maps"
    if kind == "llm":
        return "helper"
    if kind == "pdf":
        return "files"
    return (data.get("shelf") or CATALOGUE.get(folder, {}).get("shelf")
            or shelf_for(folder, data.get("opds_name"), data.get("source_url"), data.get("name")))


def article_url(module_id: str, path: str) -> str:
    return f"/content/{quote(module_id)}/{quote(path)}"


def _zim_hits(reader, query: str, limit: int) -> list[tuple[str, str]]:
    """Title matches first (what people usually mean), then full-text matches."""
    hits, seen = [], set()
    for source, count in ((lambda: reader.suggest(query, count=3), 3),
                          (lambda: search_any(reader, query, limit), limit)):
        try:
            found = source()
        except Exception:
            logger.exception("Search failed")
            continue
        for title, path in found:
            if path not in seen:
                seen.add(path)
                hits.append((title, path))
    return hits[:limit]


def _shared_results(query: str, shared, limit: int) -> list[dict]:
    words = [w for w in query.lower().split() if w]
    results = []
    for data in shared.list():
        text = f"{data['title']} {data['description']}".lower()
        if all(w in text for w in words):
            results.append({"title": data["title"], "url": f"/set/{data['id']}", "snippet": ""})
        for item in data["items"]:
            if item["type"] == "article":
                if all(w in item["title"].lower() for w in words):
                    results.append({"title": item["title"], "snippet": data["title"],
                                    "url": article_url(item["module"], item["path"])})
                continue
            url = f"/set/{data['id']}/file/{item['file']}"
            if all(w in item["title"].lower() for w in words):
                results.append({"title": item["title"], "url": url, "snippet": data["title"]})
            elif item["kind"] == "pdf":
                path = shared.file_path(data["id"], item["file"])
                reader = shared.pdf_reader(path) if path else None
                for page, snippet in (reader.search(query, max_results=1) if reader else []):
                    results.append({"title": item["title"], "url": f"{url}#page={page}",
                                    "snippet": snippet})
    return results[:limit]


def search_library(query: str, module_mgr, shared, per_source: int = 5) -> list[dict]:
    """[{"source", "shelf", "results": [{"title","url","snippet"}], "more_url"}]"""
    query = query.strip()
    if not query:
        return []

    groups = []
    found = _shared_results(query, shared, per_source * 2)
    if found:
        groups.append({"source": None, "shelf": "shared", "results": found, "more_url": None})

    modules = sorted(
        module_mgr.list_modules(),
        key=lambda m: (_SHELF_ORDER.index(s) if (s := module_shelf(*m)) in _SHELF_ORDER
                       else len(_SHELF_ORDER), m[1].get("name", m[0])))

    for folder, data in modules:
        kind = data.get("type")
        results, more_url = [], None
        try:
            if kind == "zim":
                reader = module_mgr.get_zim_reader(folder)
                results = [{"title": title, "url": article_url(folder, path), "snippet": ""}
                           for title, path in _zim_hits(reader, query, per_source)]
                if reader.has_search and results:
                    more_url = f"/content/{quote(folder)}/_search?q={quote(query)}"
            elif kind == "pdf":
                reader = module_mgr.get_pdf_reader(folder)
                results = [{"title": data.get("name", folder), "snippet": snippet,
                            "url": f"/pdf/{quote(folder)}#page={page}"}
                           for page, snippet in reader.search(query, max_results=per_source)]
                if results:
                    more_url = f"/pdf/{quote(folder)}/_search?q={quote(query)}"
            elif kind == "mbtiles":
                if query.lower() in data.get("name", "").lower():
                    results = [{"title": data["name"], "url": "/shelf/maps", "snippet": ""}]
        except Exception:
            logger.exception("Search failed for module '%s'", folder)
            continue
        if results:
            groups.append({"source": data.get("name", folder), "shelf": module_shelf(folder, data),
                           "results": results, "more_url": more_url})
    return groups


def search_articles(query: str, module_mgr, per_source: int = 6) -> list[dict]:
    """Library articles matching `query`, for adding to a shared set."""
    found = []
    for folder, data in module_mgr.list_modules():
        if data.get("type") != "zim":
            continue
        try:
            hits = _zim_hits(module_mgr.get_zim_reader(folder), query, per_source)
        except Exception:
            logger.exception("Search failed for module '%s'", folder)
            continue
        found += [{"module": folder, "source": data.get("name", folder), "title": title,
                   "path": path, "url": article_url(folder, path)} for title, path in hits]
    return found
