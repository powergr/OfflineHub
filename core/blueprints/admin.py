"""
admin blueprint: the password-gated pages for whoever looks after the hub.

Home answers "can people use it?". Content adds and updates what is in the
library. Every download goes through core/installer.py, one at a time.
"""

import io
import json
import os
import secrets
import shutil
import tempfile
import time
import zipfile
from datetime import datetime

from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect,
    render_template, request, send_file, session, url_for,
)
from werkzeug.utils import secure_filename

import core.downloader as dl
import core.module_manager as module_manager_module
from core import connect, content_list, transfer
from core import hotspot as hotspot_module
from core.paths import installed_program
from core.auth import generate_salt, hash_password, verify_password
from core.benchmark import run_benchmark
from core.i18n import SUPPORTED_LANGUAGES
from core.version import get_version
from core.web import Lockout, check_csrf, csrf_token, t

bp = Blueprint("admin", __name__)

_ALWAYS_OPEN = {"admin.login"}
# Reachable without a password only until setup has been finished. Keep this
# list as short as possible: setup_finish sets the admin password.
_FIRST_RUN_ENDPOINTS = {"admin.setup", "admin.setup_finish"}

_lockout = Lockout()

CONNECT_MODES = ("hotspot", "router", "wifi")
AUDIENCES = ("everyone", "teachers", "off")
PEOPLE_CHOICES = ("few", "class", "many")
CATALOGUE_LANGS = {"en": "eng", "es": "spa", "fr": "fra", "de": "deu"}
_VISITOR_WINDOW = 600  # seconds
_SPACE_MARGIN = 500 * 1024 * 1024


# ── Accessors ────────────────────────────────────────────────────────────────

def _cfg():
    return current_app.config["APP_CONFIG"]


def _save_cfg(cfg):
    current_app.config["SAVE_CONFIG"](cfg)


def _app(name):
    return current_app.config[name]


def _modules_dir():
    return module_manager_module.MODULES_DIR


def _installed_keys() -> set[str]:
    return {folder for folder, _ in _app("MODULE_MGR").list_modules()}


def _value(name: str):
    """A field from a form or a JSON body."""
    return request.form.get(name) or (request.get_json(silent=True) or {}).get(name)


def _wants_json() -> bool:
    return request.headers.get("Accept", "").startswith("application/json")


def _world_minutes() -> int:
    from core.map_extract import estimate_seconds, tile_range

    world = dl.MAPS_CATALOGUE["map_world_overview"]
    tiles = 0
    for zoom in range(world["maxzoom"] + 1):
        x0, x1, y0, y1 = tile_range(world["bbox"], zoom)
        tiles += (x1 - x0 + 1) * (y1 - y0 + 1)
    return max(1, round(estimate_seconds(tiles) / 60))


def _free_bytes() -> int:
    folder = _modules_dir()
    while folder and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    return shutil.disk_usage(folder or ".").free


def _folder_size(path: str) -> int:
    total = 0
    for folder, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


@bp.context_processor
def _inject():
    return {"csrf_token": csrf_token}


@bp.before_request
def _gate():
    if request.endpoint in _ALWAYS_OPEN:
        return check_csrf()

    if _cfg().get("first_run", True):
        if request.endpoint in _FIRST_RUN_ENDPOINTS:
            return check_csrf()
        return redirect(url_for("admin.setup"))

    if not session.get("admin_authed"):
        return redirect(url_for("admin.login"))
    return check_csrf()


# ── Login ────────────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    return redirect(url_for("admin.home"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method != "POST":
        return render_template("admin/login.html", error=None)
    ip = request.remote_addr or "unknown"
    if _lockout.is_locked(ip):
        return render_template("admin/login.html", error=t("login.too_many_attempts"))
    cfg = _cfg()
    if verify_password(request.form.get("password", ""), cfg.get("admin_password_hash", ""),
                       cfg.get("admin_password_salt", "")):
        _lockout.clear(ip)
        session["admin_authed"] = True
        session.permanent = True
        return redirect(url_for("admin.home"))
    _lockout.fail(ip)
    return render_template("admin/login.html", error=t("login.incorrect_password"))


@bp.route("/logout")
def logout():
    session.pop("admin_authed", None)
    return redirect(url_for("portal.index"))


# ── First-run setup: three questions and a password ──────────────────────────

@bp.route("/setup")
def setup():
    from core.map_extract import load_countries

    cfg = _cfg()
    chosen = request.args.get("lang")
    if cfg.get("first_run", True) and chosen in SUPPORTED_LANGUAGES:
        cfg["language"] = chosen
        _save_cfg(cfg)
    countries = sorted(((name, iso) for iso, (name, _bbox) in load_countries().items()))
    return render_template("admin/setup.html", config=cfg, countries=countries)


@bp.route("/setup/finish", methods=["POST"])
def setup_finish():
    cfg = _cfg()
    ssid = request.form.get("ssid", "OfflineHub").strip() or "OfflineHub"
    wifi_password = request.form.get("hotspot_password", "")
    p1 = request.form.get("admin_password", "")
    p2 = request.form.get("admin_password_confirm", "")

    error = None
    if len(p1) < 6:
        error = "flash.password_too_short"
    elif p1 != p2:
        error = "flash.passwords_dont_match"
    elif not _valid_wifi_password(wifi_password):
        error = "flash.wifi_password_length"
    if error:
        flash(t(error), "error")
        return redirect(url_for("admin.setup"))

    cfg["hotspot"]["ssid"] = ssid
    cfg["hotspot"]["password"] = wifi_password
    language = request.form.get("language")
    if language in SUPPORTED_LANGUAGES:
        cfg["language"] = language
    cfg["country"] = request.form.get("country", "")
    people = request.form.get("people")
    cfg["people"] = people if people in PEOPLE_CHOICES else "few"
    # More than eight people cannot all join the PC's own hotspot.
    cfg["connect_mode"] = "hotspot" if cfg["people"] == "few" else "router"

    cfg["admin_password_salt"] = generate_salt()
    cfg["admin_password_hash"] = hash_password(p1, cfg["admin_password_salt"])
    cfg["first_run"] = False
    _save_cfg(cfg)
    session["admin_authed"] = True
    flash(t("flash.setup_complete"), "success")
    return redirect(url_for("admin.content", welcome=1))


def _valid_wifi_password(password: str) -> bool:
    """Windows and every phone expect 8 to 63 characters, or none at all."""
    return not password or 8 <= len(password) <= 63


# ── Home: can people use it? ─────────────────────────────────────────────────

def _connection() -> dict:
    cfg = _cfg()
    mode = cfg.get("connect_mode", "hotspot")
    manager = _app("HOTSPOT_MGR")
    address = manager.get_local_ip()
    port = cfg.get("portal_port", 8000)
    wifi = cfg.get("hotspot", {}) if mode == "hotspot" else cfg.get("router_wifi", {})
    return {
        "mode": mode,
        "running": manager.is_running(),
        "address": address,
        "url": connect.portal_url(address, port),
        "other_urls": [connect.portal_url(a, port) for a in connect.list_addresses() if a != address],
        "network_ok": not address.startswith("127."),
        "ssid": wifi.get("ssid", ""),
        "password": wifi.get("password", ""),
    }


def _recent_visitors() -> int:
    now = time.time()
    return sum(1 for seen in _app("VISITORS").values() if now - seen < _VISITOR_WINDOW)


@bp.route("/home")
def home():
    module_mgr, registry = _app("MODULE_MGR"), _app("REGISTRY")
    content = [
        folder for folder, data in module_mgr.list_modules()
        if data.get("type") != "llm" and registry.get_status(folder) != "error"
    ]
    return render_template(
        "admin/home.html", config=_cfg(), connection=_connection(),
        content_count=len(content) + len(_app("SHARED").list()),
        visitors=_recent_visitors(), updates=_app("UPDATES").last(),
        free_bytes=_free_bytes(), is_admin=hotspot_module.is_admin(),
    )


@bp.route("/connect", methods=["POST"])
def save_connection():
    cfg = _cfg()
    mode = request.form.get("mode")
    if mode in CONNECT_MODES:
        cfg["connect_mode"] = mode
    if "ssid" in request.form:
        password = request.form.get("password", "")
        if not _valid_wifi_password(password):
            flash(t("flash.wifi_password_length"), "error")
            return redirect(url_for("admin.home"))
        target = "hotspot" if cfg.get("connect_mode", "hotspot") == "hotspot" else "router_wifi"
        cfg.setdefault(target, {})["ssid"] = request.form.get("ssid", "").strip()
        cfg[target]["password"] = password
    _save_cfg(cfg)
    flash(t("flash.settings_saved"), "success")
    return redirect(url_for("admin.home"))


@bp.route("/hotspot/toggle", methods=["POST"])
def hotspot_toggle():
    cfg = _cfg()
    manager = _app("HOTSPOT_MGR")
    if manager.is_running():
        manager.stop()
        cfg["hotspot"]["enabled"] = False
    else:
        ok, message = manager.start()
        cfg["hotspot"]["enabled"] = ok
        if not ok:
            flash(message, "error")
    _save_cfg(cfg)
    return redirect(url_for("admin.home"))


@bp.route("/connect/status")
def connect_status():
    """Who is connected. Asked for separately because Windows is slow to say."""
    places = None
    if _app("HOTSPOT_MGR").is_running():
        places = connect.hotspot_places()
        if places is None:
            places = (len(_app("HOTSPOT_MGR").list_connected_devices()),
                      connect.DEFAULT_HOTSPOT_LIMIT)
    return jsonify({
        "visitors": _recent_visitors(),
        "places": {"used": places[0], "maximum": places[1]} if places else None,
    })


@bp.route("/poster")
def poster():
    connection = _connection()
    wifi_qr = None
    if connection["ssid"]:
        wifi_qr = connect.qr_svg(connect.wifi_qr_text(connection["ssid"], connection["password"]))
    return render_template(
        "admin/poster.html", connection=connection, wifi_qr=wifi_qr,
        url_qr=connect.qr_svg(connection["url"]),
    )


@bp.route("/teacher-pin", methods=["POST"])
def teacher_pin():
    cfg = _cfg()
    if request.form.get("action") == "remove":
        cfg["teacher_pin_hash"] = cfg["teacher_pin_salt"] = ""
        flash(t("flash.pin_removed"), "success")
    else:
        pin = request.form.get("pin", "").strip()
        if len(pin) < 4:
            flash(t("flash.pin_too_short"), "error")
            return redirect(url_for("admin.home"))
        cfg["teacher_pin_salt"] = generate_salt()
        cfg["teacher_pin_hash"] = hash_password(pin, cfg["teacher_pin_salt"])
        flash(t("flash.pin_saved"), "success")
    _save_cfg(cfg)
    return redirect(url_for("admin.home"))


# ── Content ──────────────────────────────────────────────────────────────────

@bp.route("/content")
def content():
    module_mgr, registry = _app("MODULE_MGR"), _app("REGISTRY")
    counts = _app("USAGE").get_counts()
    stale = {item["key"] for item in _app("UPDATES").last()["items"]}
    installed = [
        {
            "key": folder, "data": data, "status": registry.get_status(folder),
            "size": _folder_size(os.path.join(_modules_dir(), folder)),
            "opens": counts.get(folder, 0), "outdated": folder in stale,
        }
        for folder, data in module_mgr.list_modules()
    ]
    keys = {m["key"] for m in installed}
    lang = CATALOGUE_LANGS.get(_cfg().get("language", "en"), "eng")
    # The library's language and English. Other languages are found by search.
    catalogue = sorted(
        ((key, item) for key, item in dl.CATALOGUE.items() if item.get("lang", "eng") in (lang, "eng")),
        key=lambda kv: (kv[1].get("lang", "eng") != lang, kv[1]["name"]),
    )
    return render_template(
        "admin/content.html", config=_cfg(), installed=installed, installed_keys=keys,
        search_lang=lang,
        catalogue=catalogue, llm_catalogue=dl.LLM_CATALOGUE,
        llm_names={k: v["name"] for k, v in dl.LLM_CATALOGUE.items()},
        maps_catalogue=dl.MAPS_CATALOGUE, free_bytes=_free_bytes(),
        world_minutes=_world_minutes(),
        helper_installed=any(m["data"].get("type") == "llm" for m in installed),
        welcome=request.args.get("welcome"),
    )


@bp.route("/content/collections")
def collections():
    """The ready-made collections with live sizes, and whether each fits."""
    lang = _cfg().get("language", "en")
    tiers = content_list.collections_for(lang)
    keys = [k for tier in tiers.values() for k in tier]
    live = dl.refresh_catalogue(keys=list(dict.fromkeys(keys)))
    installed, free = _installed_keys(), _free_bytes()

    result = {}
    for tier, tier_keys in tiers.items():
        items = [
            {"key": k, "name": dl.CATALOGUE[k]["name"], "size": live.get(k, {}).get("size", 0),
             "installed": k in installed}
            for k in tier_keys if k in dl.CATALOGUE
        ]
        remaining = sum(i["size"] for i in items if not i["installed"])
        result[tier] = {
            "items": items, "remaining_size": remaining,
            "complete": all(i["installed"] for i in items),
            "fits": remaining + _SPACE_MARGIN <= free,
            "sizes_known": all(i["size"] or i["installed"] for i in items),
        }
    return jsonify({"collections": result, "free": free})


@bp.route("/downloads/collection", methods=["POST"])
def download_collection():
    tiers = content_list.collections_for(_cfg().get("language", "en"))
    keys = tiers.get(_value("tier") or "")
    if not keys:
        return jsonify({"error": t("flash.unknown_catalogue_key")}), 404
    missing = [k for k in keys if k in dl.CATALOGUE and k not in _installed_keys()]
    if not missing:
        return jsonify({"error": t("flash.bundle_already_installed")}), 409

    live = dl.refresh_catalogue(keys=missing)
    if sum(live[k].get("size", 0) for k in missing) + _SPACE_MARGIN > _free_bytes():
        return jsonify({"error": t("content.not_enough_space")}), 409

    installer = _app("INSTALLER")
    return jsonify({"job_ids": [installer.zim(k, dl.CATALOGUE[k]) for k in missing]})


@bp.route("/downloads/quickstart", methods=["POST"])
def download_quickstart():
    key = _value("key")
    if key not in dl.CATALOGUE:
        return jsonify({"error": t("flash.unknown_catalogue_key")}), 404
    if key in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=key)}), 409
    return jsonify({"job_id": _app("INSTALLER").zim(key, dl.CATALOGUE[key])})


@bp.route("/downloads/search", methods=["POST"])
def download_search():
    body = request.get_json(silent=True) or {}
    query = (body.get("q") or "").strip()
    if not query:
        return jsonify({"results": []})
    # The library's language unless another is picked. "" means any language.
    lang = body.get("lang")
    if lang not in (*CATALOGUE_LANGS.values(), ""):
        lang = CATALOGUE_LANGS.get(_cfg().get("language", "en"), "eng")
    try:
        results = dl.search_catalogue(query, lang=lang, count=20)
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"results": results})


@bp.route("/downloads/custom", methods=["POST"])
def download_custom():
    """Adds one result of the live Kiwix search."""
    body = request.get_json(silent=True) or {}
    url = body.get("url") or ""
    if not url:
        return jsonify({"error": t("flash.missing_url")}), 400
    if not content_list.is_allowed_url(url):
        return jsonify({"error": t("flash.unapproved_site")}), 400

    name = (body.get("title") or body.get("name") or t("flash.custom_content_default")).strip()
    opds_name, flavour = body.get("opds_name") or None, body.get("opds_flavour") or None
    lang = (body.get("lang") or "eng").split(",")[0]
    key = next(
        (k for k, item in dl.CATALOGUE.items()
         if item["opds_name"] == opds_name and item.get("opds_flavour") == flavour),
        None,
    ) or _slugify("_".join(p for p in (opds_name, flavour) if p) or name)
    if key in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=name)}), 409

    item = {"name": name, "emoji": "📚", "description": body.get("summary", ""), "url": url,
            "opds_name": opds_name, "opds_flavour": flavour, "lang": lang}
    return jsonify({"job_id": _app("INSTALLER").zim(key, item), "key": key})


@bp.route("/downloads/map", methods=["POST"])
def download_map():
    key = _value("key")
    if key not in dl.MAPS_CATALOGUE:
        return jsonify({"error": t("flash.unknown_map_key")}), 404
    if key in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=key)}), 409
    return jsonify({"job_id": _app("INSTALLER").map_pack(key)})


@bp.route("/downloads/countries")
def download_countries():
    from core.map_extract import estimate_seconds, estimate_size_mb, load_countries, pick_maxzoom

    installed = _installed_keys()
    countries = []
    for iso, (name, bbox) in load_countries().items():
        maxzoom, tiles = pick_maxzoom(bbox)
        countries.append({
            "iso": iso, "name": name, "maxzoom": maxzoom,
            "est_size_mb": round(estimate_size_mb(tiles)),
            "est_minutes": max(1, round(estimate_seconds(tiles) / 60)),
            "installed": f"country_{iso.lower()}" in installed,
        })
    return jsonify({"countries": sorted(countries, key=lambda c: c["name"])})


@bp.route("/downloads/map_country", methods=["POST"])
def download_map_country():
    from core.map_extract import load_countries

    iso = _value("iso")
    if iso not in load_countries():
        return jsonify({"error": t("flash.unknown_country")}), 404
    if f"country_{iso.lower()}" in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=iso)}), 409
    return jsonify({"job_id": _app("INSTALLER").country(iso)})


@bp.route("/downloads/llm", methods=["POST"])
def download_llm():
    key = _value("key")
    if key not in dl.LLM_CATALOGUE:
        return jsonify({"error": t("flash.unknown_llm_key")}), 404
    if key in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=key)}), 409
    return jsonify({"job_id": _app("INSTALLER").llm(key)})


@bp.route("/assistant/install", methods=["POST"])
def assistant_install():
    """Checks the PC and fetches the best helper it can run."""
    result = run_benchmark(dl.LLM_CATALOGUE, _modules_dir())
    key = result.get("recommended")
    if not key:
        return jsonify({"error": t("content.helper_too_weak")}), 409
    if key in _installed_keys():
        return jsonify({"error": t("flash.already_installed", name=key)}), 409
    return jsonify({"job_id": _app("INSTALLER").llm(key)})


@bp.route("/assistant/audience", methods=["POST"])
def assistant_audience():
    audience = request.form.get("audience")
    if audience not in AUDIENCES:
        abort(400)
    cfg = _cfg()
    cfg["helper_audience"] = audience
    _save_cfg(cfg)
    flash(t("flash.settings_saved"), "success")
    return redirect(url_for("admin.content"))


@bp.route("/benchmark/run", methods=["POST"])
def benchmark_run():
    """Quick PC check (core/benchmark.py): score plus which helper fits."""
    return jsonify(run_benchmark(dl.LLM_CATALOGUE, _modules_dir()))


# ── Updates: always ask first ────────────────────────────────────────────────

@bp.route("/content/check", methods=["POST"])
def check_updates():
    result = _app("UPDATES").check()
    if not result["online"]:
        flash(t("flash.no_internet_for_check"), "error")
    elif not result["items"]:
        flash(t("flash.all_up_to_date"), "success")
    return redirect(url_for("admin.home"))


@bp.route("/downloads/update", methods=["POST"])
def download_update():
    key = _value("key")
    if not key or key not in _installed_keys():
        return jsonify({"error": t("flash.unknown_module")}), 404
    job_id = _app("INSTALLER").update(key)
    if not job_id:
        return jsonify({"error": t("flash.cannot_update", key=key)}), 400
    return jsonify({"job_id": job_id})


@bp.route("/downloads/update_all", methods=["POST"])
def download_update_all():
    installer = _app("INSTALLER")
    job_ids = [installer.update(item["key"]) for item in _app("UPDATES").last()["items"]]
    job_ids = [j for j in job_ids if j]
    if _wants_json():
        return jsonify({"job_ids": job_ids})
    flash(t("flash.updates_started", count=len(job_ids)), "success")
    return redirect(url_for("admin.home"))


# ── Downloads in progress ────────────────────────────────────────────────────

@bp.route("/downloads/active")
def download_active():
    return jsonify({"jobs": _app("JOBS").active()})


@bp.route("/downloads/<job_id>/status")
def download_status(job_id):
    job = _app("JOBS").describe(job_id)
    if job is None:
        return jsonify({"error": t("flash.unknown_job")}), 404
    return jsonify(job)


@bp.route("/downloads/<job_id>/cancel", methods=["POST"])
def download_cancel(job_id):
    if not _app("JOBS").cancel(job_id):
        return jsonify({"error": t("flash.unknown_job")}), 404
    return ("", 204)


# ── Your own files, remove, USB copy ─────────────────────────────────────────

@bp.route("/modules/install", methods=["POST"])
def modules_install():
    module_mgr = _app("MODULE_MGR")
    filepath = request.form.get("filepath", "").strip().strip('"')
    upload = request.files.get("file")
    scratch = None
    try:
        if upload and upload.filename:
            # secure_filename removes any path the browser-supplied name has.
            safe_name = secure_filename(upload.filename)
            if not safe_name:
                raise ValueError(t("flash.provide_file_or_upload"))
            # A folder of its own, so uploads never overwrite other files.
            scratch = tempfile.mkdtemp(prefix="offlinehub-upload-")
            target = os.path.join(scratch, safe_name)
            upload.save(target)
        elif filepath:
            if not os.path.isfile(filepath):
                raise FileNotFoundError(t("flash.file_not_found", path=filepath))
            target = filepath
        else:
            raise ValueError(t("flash.provide_file_or_upload"))

        if target.lower().endswith(".zip"):
            module_mgr.install_from_zip(target)
        else:
            module_mgr.install_from_raw_file(target)
    except Exception as e:
        if _wants_json():
            return jsonify({"error": str(e)}), 400
        flash(str(e), "error")
        return redirect(url_for("admin.content"))
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)

    if _wants_json():
        return jsonify({"ok": True})
    flash(t("flash.module_installed"), "success")
    return redirect(url_for("admin.content"))


@bp.route("/modules/remove", methods=["POST"])
def modules_remove():
    folder = request.form.get("folder", "")
    # Only a module that is really installed, never just any path that exists.
    if folder not in _installed_keys():
        flash(t("flash.unknown_module"), "error")
        return redirect(url_for("admin.content"))
    try:
        _app("INSTALLER").remove(folder)
    except OSError as e:
        flash(str(e), "error")
        return redirect(url_for("admin.content"))
    _app("USAGE").forget(folder)
    flash(t("flash.removed", name=folder), "success")
    return redirect(url_for("admin.content"))


@bp.route("/transfer/export", methods=["POST"])
def transfer_export():
    folder = (_value("folder") or "").strip().strip('"')
    if not os.path.isdir(folder):
        return jsonify({"error": t("flash.folder_not_found", path=folder)}), 400
    modules_dir, shared_dir = _modules_dir(), _app("SHARED").base_dir
    queue, tracker = _app("QUEUE"), _app("JOBS")

    def run(job_id):
        transfer.export_library(folder, modules_dir, shared_dir,
                                tracker.progress_cb(job_id), tracker.cancel_event(job_id))
        tracker.done_cb(job_id)(True, folder)

    return jsonify({"job_id": queue.submit("usb-export", t("content.usb_export"), run)})


@bp.route("/transfer/import", methods=["POST"])
def transfer_import():
    folder = (_value("folder") or "").strip().strip('"')
    if not os.path.isdir(folder):
        return jsonify({"error": t("flash.folder_not_found", path=folder)}), 400
    module_mgr, modules_dir = _app("MODULE_MGR"), _modules_dir()
    shared_dir = _app("SHARED").base_dir
    queue, tracker = _app("QUEUE"), _app("JOBS")

    def run(job_id):
        transfer.import_library(folder, module_mgr, modules_dir, shared_dir,
                                module_manager_module.VALID_TYPES,
                                tracker.progress_cb(job_id), tracker.cancel_event(job_id))
        tracker.done_cb(job_id)(True, folder)

    return jsonify({"job_id": queue.submit("usb-import", t("content.usb_import"), run)})


# ── Help and settings ────────────────────────────────────────────────────────

@bp.route("/help")
def help_page():
    return render_template("admin/help.html")


@bp.route("/settings", methods=["GET", "POST"])
def settings():
    cfg = _cfg()
    if request.method != "POST":
        return render_template("admin/settings.html", config=cfg)

    try:
        port = int(request.form.get("portal_port", 8000))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        flash(t("flash.port_not_a_number"), "error")
        return redirect(url_for("admin.settings"))

    p1 = request.form.get("new_password", "")
    p2 = request.form.get("confirm_password", "")
    if p1 or p2:
        if p1 != p2:
            flash(t("flash.passwords_dont_match"), "error")
            return redirect(url_for("admin.settings"))
        if len(p1) < 6:
            flash(t("flash.password_too_short"), "error")
            return redirect(url_for("admin.settings"))
        cfg["admin_password_salt"] = generate_salt()
        cfg["admin_password_hash"] = hash_password(p1, cfg["admin_password_salt"])

    cfg["portal_port"] = port
    was_autostart = cfg.get("autostart", False)
    cfg["autostart"] = "autostart" in request.form
    if cfg["autostart"] != was_autostart:
        _set_autostart(cfg["autostart"])
    language = request.form.get("language")
    if language in SUPPORTED_LANGUAGES:
        cfg["language"] = language
    _save_cfg(cfg)
    flash(t("flash.settings_saved"), "success")
    return redirect(url_for("admin.settings"))


@bp.route("/diagnostics/export")
def diagnostics_export():
    """Zips the logs, the settings without any secrets, and the list of
    installed modules, ready to email to whoever is helping."""
    from core.logging_setup import LOG_DIR

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if os.path.isdir(LOG_DIR):
            for name in os.listdir(LOG_DIR):
                path = os.path.join(LOG_DIR, name)
                if os.path.isfile(path):
                    zf.write(path, arcname=f"logs/{name}")

        cfg = dict(_cfg())
        for field in ("admin_password_hash", "admin_password_salt", "secret_key",
                      "teacher_pin_hash", "teacher_pin_salt"):
            if field in cfg:
                cfg[field] = "[redacted]"
        for field in ("hotspot", "router_wifi"):
            if isinstance(cfg.get(field), dict):
                cfg[field] = {**cfg[field], "password": "[redacted]"}
        zf.writestr("config.json", json.dumps(cfg, indent=2))

        registry = _app("REGISTRY")
        zf.writestr("installed_modules.json", json.dumps([
            {"folder": folder, "name": data.get("name", folder), "type": data.get("type"),
             "status": registry.get_status(folder)}
            for folder, data in _app("MODULE_MGR").list_modules()
        ], indent=2))
        zf.writestr("app_version.txt", get_version())

    buf.seek(0)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"offlinehub_diagnostics_{stamp}.zip")


@bp.route("/updates/check")
def updates_check():
    """Is there a newer version of OfflineHub itself?"""
    from core.update_check import check_for_update

    update = check_for_update(get_version())
    return jsonify({"available": True, **update} if update else {"available": False})


def _autostart_command() -> str:
    """What Windows runs at sign-in. Quoted, because Program Files has a space."""
    import sys

    program = installed_program()
    if program:
        return f'"{program}"'
    # Running from source: Python alone would just open an empty console.
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "main.py")
    return f'"{pythonw}" "{main_py}"'


def _set_autostart(enabled: bool):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, "OfflineHub", 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, "OfflineHub")
                except FileNotFoundError:
                    pass
    except Exception as e:
        flash(t("flash.autostart_failed", error=str(e)), "error")


def _slugify(name: str) -> str:
    safe = "".join(c if c.isalnum() or c in (" ", "-", "_") else "_" for c in name).strip()
    return safe.replace(" ", "_").lower()[:60] or "custom_module"
