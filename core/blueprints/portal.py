"""
portal blueprint: public, LAN-facing routes. No authentication: this is
what students connect to over the hotspot. Serves ZIM content in-process
(no kiwix-serve subprocess), map tiles from mbtiles, and the LLM chat UI.
"""

import re

import os
import time

from flask import (
    Blueprint, Response, abort, current_app, jsonify, redirect, render_template,
    request, send_file, session, url_for,
)

from core import connect
from core.i18n import SUPPORTED_LANGUAGES
from core.library_search import article_url, module_shelf, search_library
from core.retrieval import retrieve
from core.web import LANG_COOKIE

bp = Blueprint("portal", __name__)


def _module_mgr():
    return current_app.config["MODULE_MGR"]


def _registry():
    return current_app.config["REGISTRY"]


def _tile_server():
    return current_app.config["TILE_SERVER"]


def _hotspot_mgr():
    return current_app.config["HOTSPOT_MGR"]


def _usage():
    return current_app.config["USAGE"]


def _shared():
    return current_app.config["SHARED"]


@bp.before_request
def _note_visitor():
    """Remembers which other devices have used the library lately, so the
    admin's home page can say whether people are getting through."""
    ip = request.remote_addr
    if ip and ip not in ("127.0.0.1", "::1") and ip not in connect.list_addresses():
        visitors = current_app.config["VISITORS"]
        if len(visitors) < 1000 or ip in visitors:
            visitors[ip] = time.time()


# ── What a visitor can open ──────────────────────────────────────────────────

SHELVES = ("lookup", "books", "health", "maps", "science", "videos", "code", "travel",
           "files", "helper")
SHELF_EMOJI = {"lookup": "🔎", "books": "📖", "health": "🩺", "maps": "🗺️", "science": "🧪",
               "videos": "🎬", "code": "💻", "travel": "🧭", "files": "🗂️", "helper": "💬"}


def _helper_allowed() -> bool:
    audience = current_app.config["APP_CONFIG"].get("helper_audience", "everyone")
    if audience == "off":
        return False
    if audience == "teachers":
        from core.blueprints.teacher import is_teacher
        return is_teacher()
    return True


def _shelves() -> dict[str, list[tuple[str, dict]]]:
    """{shelf: [(module id, manifest)]} with only things that really open."""
    module_mgr, registry = _module_mgr(), _registry()
    shelves: dict[str, list] = {}
    for folder, data in module_mgr.list_modules():
        if registry.get_status(folder) == "error":
            continue
        if data.get("type") == "llm" and not _helper_allowed():
            continue
        shelves.setdefault(module_shelf(folder, data), []).append((folder, data))
    return shelves


def _open_url(folder: str, data: dict) -> str:
    kind = data.get("type", "zim")
    if kind == "llm":
        return url_for("portal.chat_page", module_id=folder)
    if kind == "pdf":
        return url_for("portal.pdf_view", module_id=folder)
    return url_for("portal.content_index", module_id=folder)


# ── Home page ─────────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    shelves, sets = _shelves(), _shared().list()
    tiles = []
    for shelf in SHELVES:
        modules = shelves.get(shelf, [])
        if not modules and not (shelf == "files" and sets):
            continue
        # A tile with just one thing behind it opens that thing directly.
        if len(modules) == 1 and shelf not in ("maps", "files"):
            url = _open_url(*modules[0])
        else:
            url = url_for("portal.shelf_page", shelf=shelf)
        tiles.append({"shelf": shelf, "emoji": SHELF_EMOJI[shelf], "url": url})
    return render_template("portal/index.html", tiles=tiles, sets=sets)


@bp.route("/shelf/<shelf>")
def shelf_page(shelf):
    if shelf not in SHELVES:
        abort(404)
    modules = []
    for folder, data in _shelves().get(shelf, []):
        entry = {"id": folder, "name": data.get("name", folder), "emoji": data.get("emoji", "📖"),
                 "description": data.get("description", ""), "type": data.get("type", "zim")}
        if entry["type"] != "mbtiles":
            entry["url"] = _open_url(folder, data)
        else:
            entry.update(_map_details(folder, data))
        modules.append(entry)
    return render_template(
        "portal/shelf.html", shelf=shelf, emoji=SHELF_EMOJI[shelf], modules=modules,
        sets=_shared().list() if shelf == "files" else [],
    )


@bp.route("/search")
def search():
    query = request.args.get("q", "")[:200].strip()
    groups = search_library(query, _module_mgr(), _shared())
    return render_template("portal/library_search.html", query=query, groups=groups,
                           emoji=SHELF_EMOJI | {"shared": "🗂️"})


@bp.route("/set/<set_id>")
def set_page(set_id):
    data = _shared().get(set_id)
    if not data:
        abort(404)
    installed = {folder for folder, _ in _module_mgr().list_modules()}
    items = []
    for item in data["items"]:
        if item["type"] == "article":
            if item["module"] in installed:
                items.append({**item, "url": article_url(item["module"], item["path"])})
        else:
            items.append({**item, "url": url_for("portal.set_file", set_id=set_id,
                                                 name=item["file"])})
    return render_template("portal/set.html", set=data, items=items)


_SET_MIMETYPES = {
    ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
}


@bp.route("/set/<set_id>/file/<name>")
def set_file(set_id, name):
    path = _shared().file_path(set_id, name)
    if not path:
        abort(404)
    mimetype = _SET_MIMETYPES.get(os.path.splitext(name)[1], "application/octet-stream")
    # conditional=True gives Range support, so videos can be skipped through.
    response = send_file(path, mimetype=mimetype, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@bp.route("/connect-help")
def connect_help():
    return render_template("portal/connect_help.html")


@bp.route("/lang/<code>")
def set_language(code):
    target = request.args.get("next", "/")
    # Only ever back to a page on this hub.
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        target = "/"
    response = redirect(target)
    if code in SUPPORTED_LANGUAGES:
        response.set_cookie(LANG_COOKIE, code, max_age=365 * 24 * 3600, samesite="Lax")
    return response


@bp.route("/api/modules")
def api_modules():
    module_mgr = _module_mgr()
    registry = _registry()
    result = {}
    for folder, data in module_mgr.list_modules():
        status = registry.get_status(folder)
        entry = {
            "name":        data.get("name", folder),
            "emoji":       data.get("emoji", "📖"),
            "description": data.get("description", ""),
            "type":        data.get("type", "zim"),
            "status":      "error" if status == "error" else "ready",
            "format":      data.get("format", "raster"),
        }
        if entry["type"] == "mbtiles":
            entry.update(_map_details(folder, data))
        result[folder] = entry
    return jsonify(result)


def _map_details(folder: str, data: dict) -> dict:
    """What the map viewer needs to know, read from the file's own metadata."""
    meta = _tile_server().metadata(folder)
    details = {"format": data.get("format", "raster")}

    # Lets the viewer jump to wherever this map actually covers.
    parts = meta.get("bounds", "").split(",")
    if len(parts) == 4:
        try:
            details["bounds"] = [float(p) for p in parts]
        except ValueError:
            pass

    # Without this the viewer asks for tiles deeper than the map goes and
    # shows blank gaps instead of enlarging the deepest tile it has.
    try:
        details["maxzoom"] = int(meta.get("maxzoom", 0)) or None
    except (TypeError, ValueError):
        pass

    # The file's own "format" is more reliable than the manifest's: asking
    # for .png tiles from a vector map draws nothing, with no error.
    if meta.get("format") == "pbf":
        details["format"] = "vector"
    elif meta.get("format") in ("png", "jpg", "jpeg", "webp"):
        details["format"] = "raster"
    return details


@bp.route("/api/ip")
def api_ip():
    return jsonify({"ip": _hotspot_mgr().get_local_ip()})


@bp.route("/api/track-open/<module_id>", methods=["POST"])
def track_open(module_id):
    """
    Records one "opened" for aggregate usage visibility (plan.md Phase 4,
    item 15 - "which modules actually get opened, so a school knows what
    to download more of instead of guessing"). Maps have no server-side
    "entry page" route the way ZIM/chat modules do (they open as a client-
    side overlay straight from the home page), so the frontend calls this
    explicitly instead; content_index()/chat_page() below record their own
    opens directly since they ARE real page loads.
    """
    if _module_mgr().get_manifest(module_id) is not None:
        _usage().record_open(module_id)
    return ("", 204)


# ── ZIM content (replaces the old kiwix-serve subprocess) ────────────────────

@bp.route("/content/<module_id>/")
def content_index(module_id):
    try:
        reader = _module_mgr().get_zim_reader(module_id)
    except Exception:
        abort(404)
    main_path = reader.main_path()
    if main_path is None:
        abort(404)
    _usage().record_open(module_id)
    return redirect(url_for("portal.content_page", module_id=module_id, zim_path=main_path))


@bp.route("/content/<module_id>/_search")
def content_search(module_id):
    try:
        reader = _module_mgr().get_zim_reader(module_id)
    except Exception:
        abort(404)
    query = request.args.get("q", "")
    results = reader.search(query) if reader.has_search else []
    return render_template(
        "portal/search.html", module_id=module_id, query=query, results=results,
        has_search=reader.has_search,
    )


@bp.route("/content/<module_id>/<path:zim_path>")
def content_page(module_id, zim_path):
    try:
        reader = _module_mgr().get_zim_reader(module_id)
    except Exception:
        abort(404)

    target = reader.is_redirect(zim_path)
    if target is not None:
        return redirect(url_for("portal.content_page", module_id=module_id, zim_path=target))

    # Video/audio entries need real HTTP Range support to be seekable and to
    # start playing before the whole file has downloaded - confirmed live to
    # matter: without this, resolve() always returned the entire entry in
    # one response with no Accept-Ranges/206 handling at all, so a browser
    # could only force-download a multi-minute video before it would play,
    # and every simultaneous viewer re-downloaded the whole file over the
    # hotspot. A plain GET (no Range header) still gets the full response;
    # this only changes what happens when a client actually asks for one.
    range_header = request.headers.get("Range")
    if range_header:
        response = _serve_zim_range(reader, zim_path, range_header)
        if response is not None:
            return response
        abort(404)

    result = reader.resolve(zim_path)
    if result is None:
        abort(404)
    content, mimetype = result
    response = Response(content, mimetype=mimetype)
    response.headers["Accept-Ranges"] = "bytes"
    return response


_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)$")


def _serve_zim_range(reader, zim_path, range_header):
    """Parses one "bytes=start-end" Range header (including an open end
    like "bytes=500-" and a suffix range like "bytes=-500") and returns the
    matching 206 Partial Content (or 416) response, or None if zim_path
    doesn't resolve to a real entry at all."""
    info = reader.entry_info(zim_path)
    if info is None:
        return None
    total, mimetype = info

    match = _RANGE_RE.match(range_header)
    if match is None:
        return _range_not_satisfiable(total)
    start_s, end_s = match.groups()

    if start_s == "":
        if end_s == "":
            return _range_not_satisfiable(total)
        length = min(int(end_s), total)
        start, end = total - length, total - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else total - 1
        end = min(end, total - 1)

    if total == 0 or start >= total or start > end:
        return _range_not_satisfiable(total)

    chunk = reader.resolve_range(zim_path, start, end)
    response = Response(chunk, status=206, mimetype=mimetype)
    response.headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Length"] = str(len(chunk))
    return response


def _range_not_satisfiable(total):
    response = Response(status=416)
    response.headers["Content-Range"] = f"bytes */{total}"
    return response


# ── PDF content (a teacher's own uploaded material, plan.md Phase 6 item 24) ──

@bp.route("/pdf/<module_id>")
def pdf_view(module_id):
    """
    Serves the raw PDF straight to the browser's own built-in PDF viewer -
    no custom rendering here at all, unlike ZIM content. send_file() also
    gets real HTTP Range support for free (Werkzeug implements it), so
    seeking a large PDF still works exactly like it should.
    """
    try:
        reader = _module_mgr().get_pdf_reader(module_id)
    except Exception:
        abort(404)
    _usage().record_open(module_id)
    return send_file(reader.path, mimetype="application/pdf")


@bp.route("/pdf/<module_id>/_search")
def pdf_search(module_id):
    try:
        reader = _module_mgr().get_pdf_reader(module_id)
    except Exception:
        abort(404)
    query = request.args.get("q", "")
    results = reader.search(query) if query.strip() else []
    return render_template(
        "portal/pdf_search.html", module_id=module_id, query=query, results=results,
    )


# ── Map tiles (unchanged approach: read straight from the mbtiles sqlite file) ─

@bp.route("/tiles/<module>/<int:z>/<int:x>/<int:y>.png")
def tile_png(module, z, x, y):
    data = _tile_server().get_tile(module, z, x, y)
    if data is None:
        abort(404)
    return Response(data, mimetype="image/png")


@bp.route("/tiles/<module>/<int:z>/<int:x>/<int:y>.pbf")
def tile_pbf(module, z, x, y):
    data = _tile_server().get_tile(module, z, x, y)
    if data is None:
        abort(404)
    response = Response(data, mimetype="application/x-protobuf")
    if len(data) >= 2 and data[0] == 0x1F and data[1] == 0x8B:
        response.headers["Content-Encoding"] = "gzip"
    return response


# ── LLM chat ──────────────────────────────────────────────────────────────────

@bp.route("/chat/<module_id>")
def chat_page(module_id):
    manifest = _module_mgr().get_manifest(module_id)
    if manifest is None or manifest.get("type") != "llm" or not _helper_allowed():
        abort(404)
    _usage().record_open(module_id)
    return render_template("portal/chat.html", module_id=module_id, module=manifest)


@bp.route("/api/chat/<module_id>/stream", methods=["POST"])
def chat_stream(module_id):
    manifest = _module_mgr().get_manifest(module_id)
    if manifest is None or manifest.get("type") != "llm" or not _helper_allowed():
        abort(404)

    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        abort(400)

    # The browser sends back everything said so far in this chat so the
    # model actually has conversation memory (see core/llm_engine.py) -
    # sanitized here rather than trusted as-is, since it's still
    # client-supplied JSON reaching the model prompt.
    history = []
    for turn in (body.get("history") or []):
        if (
            isinstance(turn, dict)
            and turn.get("role") in ("user", "assistant")
            and isinstance(turn.get("content"), str)
            and turn["content"].strip()
        ):
            history.append({"role": turn["role"], "content": turn["content"]})

    try:
        engine = _module_mgr().get_llm_engine(module_id)
    except Exception as e:
        return Response(f"data: [error] {e}\n\n", mimetype="text/event-stream")

    # Retrieval-augmented grounding (plan.md Phase 4, item 14): search the
    # ZIM content already installed on this machine for passages relevant
    # to the question and hand them to the model as optional context, so
    # it can cite the actual encyclopedia instead of answering purely from
    # its own training data. Best-effort by design (retrieve() never
    # raises) - a search hiccup must degrade to "answered without
    # grounding," never break the chat reply outright.
    try:
        context = retrieve(prompt, _module_mgr(), _module_mgr().list_modules(),
                           documents=_shared().pdf_documents())
    except Exception:
        context = []

    def event_stream():
        try:
            for chunk in engine.generate_stream(prompt, history=history, context=context):
                escaped = chunk.replace("\n", "\\n")
                yield f"data: {escaped}\n\n"
        except Exception as e:
            yield f"data: [error] {e}\n\n"
        yield "event: done\ndata: end\n\n"

    return Response(event_stream(), mimetype="text/event-stream")
