"""
app_factory: builds the single Flask app that replaces the old split
between a customtkinter desktop app and a separate Flask portal. "/" and
"/content"/"/tiles"/"/chat" are the public LAN-facing student portal.
"/admin" is the password-gated setup/management UI.
"""

import os
import secrets
import sys
import time

from flask import Flask, redirect, request, url_for

import core.module_manager as module_manager_module
import core.shared_sets as shared_sets_module
import core.updates as updates_module
from core import content_list, web
from core.downloader import Downloader
from core.hotspot import HotspotManager
from core.i18n import SUPPORTED_LANGUAGES
from core.installer import Installer
from core.jobs import DownloadQueue, JobTracker
from core.module_manager import ModuleManager
from core.registry import ContentRegistry
from core.tileserver import TileServer
from core.usage_stats import UsageTracker
from core.version import get_version

# Resolve asset path whether running from source or frozen (Nuitka)
if getattr(sys, "frozen", False):
    _APP_ROOT = os.path.dirname(sys.executable)
else:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_TEMPLATE_DIR = os.path.join(_APP_ROOT, "templates")
_ASSETS_DIR = os.path.join(_APP_ROOT, "assets", "portal")

_SETUP_OPEN_PREFIXES = ("/admin/setup", "/admin/login", "/connect-help", "/lang/",
                        "/static", "/_internal")


def create_app(config: dict, save_config) -> Flask:
    app = Flask(
        __name__,
        template_folder=_TEMPLATE_DIR,
        static_folder=_ASSETS_DIR,
        static_url_path="/static",
    )

    if not config.get("secret_key"):
        config["secret_key"] = secrets.token_hex(32)
        save_config(config)
    app.secret_key = config["secret_key"]
    # Other websites must not be able to make a logged-in browser post here.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["MAX_CONTENT_LENGTH"] = None  # ZIM/model uploads can be multi-GB

    registry = ContentRegistry()
    module_mgr = ModuleManager(registry)
    downloader = Downloader()
    hotspot_mgr = HotspotManager(config)
    tile_server = TileServer()

    content_list.load()
    jobs = JobTracker()
    queue = DownloadQueue(jobs)
    updates = updates_module.UpdateChecker(
        module_mgr, module_manager_module.MODULES_DIR, updates_module.UPDATES_PATH,
        config.get("content_list_url") or content_list.DEFAULT_URL,
    )

    app.config.update(
        APP_CONFIG=config,
        SAVE_CONFIG=save_config,
        REGISTRY=registry,
        MODULE_MGR=module_mgr,
        DOWNLOADER=downloader,
        JOBS=jobs,
        QUEUE=queue,
        INSTALLER=Installer(downloader, module_mgr, queue, tile_server, updates),
        UPDATES=updates,
        SHARED=shared_sets_module.SharedSets(shared_sets_module.SHARED_DIR),
        VISITORS={},
        HOTSPOT_MGR=hotspot_mgr,
        TILE_SERVER=tile_server,
        USAGE=UsageTracker(),
    )

    from core.blueprints.admin import bp as admin_bp
    from core.blueprints.portal import bp as portal_bp
    from core.blueprints.teacher import bp as teacher_bp

    app.register_blueprint(portal_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(teacher_bp, url_prefix="/teacher")

    @app.context_processor
    def _inject_version():
        # Every template, portal and admin alike, can use {{ app_version }}
        # without each route remembering to pass it. The single source of
        # truth is the VERSION file (core/version.py), not something re-typed here.
        return {"app_version": get_version()}

    @app.context_processor
    def _inject_i18n():
        # Read fresh on every request, so a language change shows at once.
        return {
            "t": web.t,
            "current_lang": web.current_lang(),
            "supported_languages": SUPPORTED_LANGUAGES,
        }

    @app.template_filter("size")
    def _size(value):
        """1536000000 -> "1.4 GB"."""
        value = float(value or 0)
        for unit in ("B", "KB", "MB"):
            if value < 1024:
                return f"{value:.0f} {unit}"
            value /= 1024
        return f"{value:.1f} GB"

    @app.template_filter("ago")
    def _ago(epoch):
        hours = int(max(time.time() - epoch, 0) // 3600)
        if hours < 1:
            return web.t("common.just_now")
        if hours < 48:
            return web.t("common.hours_ago", count=hours)
        return web.t("common.days_ago", count=hours // 24)

    @app.before_request
    def _first_run_gate():
        if config.get("first_run", True):
            if request.path.startswith(_SETUP_OPEN_PREFIXES):
                return None
            return redirect(url_for("admin.setup"))
        return None

    # Re-open any already-installed modules so the admin UI shows correct
    # status immediately, rather than waiting for a student's first request.
    for folder, data in module_mgr.list_modules():
        try:
            module_mgr.open_module(folder, data)
        except Exception:
            pass  # already recorded as an error in the registry

    return app
