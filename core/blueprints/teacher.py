"""
teacher blueprint: a small corner, protected by a PIN, for a teacher,
librarian, parent or group leader to put together sets of material. The PIN
is chosen on the admin's home page. An admin can use these pages too.
"""

from flask import (
    Blueprint, abort, current_app, flash, redirect, render_template,
    request, session, url_for,
)

from core import connect
from core.auth import verify_password
from core.library_search import search_articles
from core.web import Lockout, check_csrf, csrf_token, t

bp = Blueprint("teacher", __name__)

_lockout = Lockout()
MAX_UPLOAD = 2 * 1024 ** 3  # one request


def _cfg():
    return current_app.config["APP_CONFIG"]


def _shared():
    return current_app.config["SHARED"]


def is_teacher() -> bool:
    """The admin always counts. A teacher's session ends when the PIN changes."""
    if session.get("admin_authed"):
        return True
    salt = _cfg().get("teacher_pin_salt")
    return bool(salt) and session.get("teacher_key") == salt


@bp.context_processor
def _inject():
    return {"csrf_token": csrf_token, "is_teacher": is_teacher()}


@bp.before_request
def _gate():
    # Checked before the request body is read, so a stranger cannot make the
    # PC take in a large upload.
    if request.endpoint != "teacher.login" and not is_teacher():
        return redirect(url_for("teacher.login"))
    request.max_content_length = MAX_UPLOAD
    return check_csrf()


@bp.route("/login", methods=["GET", "POST"])
def login():
    cfg = _cfg()
    enabled = bool(cfg.get("teacher_pin_hash"))
    error = None
    if request.method == "POST" and enabled:
        ip = request.remote_addr or "unknown"
        if _lockout.is_locked(ip):
            error = t("login.too_many_attempts")
        elif verify_password(request.form.get("pin", ""), cfg["teacher_pin_hash"],
                             cfg["teacher_pin_salt"]):
            _lockout.clear(ip)
            session["teacher_key"] = cfg["teacher_pin_salt"]
            return redirect(url_for("teacher.home"))
        else:
            _lockout.fail(ip)
            error = t("teacher.wrong_pin")
    return render_template("teacher/login.html", enabled=enabled, error=error)


@bp.route("/logout")
def logout():
    session.pop("teacher_key", None)
    return redirect(url_for("portal.index"))


@bp.route("/")
def home():
    return render_template("teacher/home.html", sets=_shared().list())


@bp.route("/sets", methods=["POST"])
def create_set():
    try:
        set_id = _shared().create(request.form.get("title", ""), request.form.get("description", ""))
    except ValueError:
        flash(t("teacher.name_needed"), "error")
        return redirect(url_for("teacher.home"))
    return redirect(url_for("teacher.edit_set", set_id=set_id))


def _set_or_404(set_id):
    data = _shared().get(set_id)
    if not data:
        abort(404)
    return data


@bp.route("/sets/<set_id>")
def edit_set(set_id):
    data = _set_or_404(set_id)
    query = request.args.get("q", "").strip()
    cfg = _cfg()
    address = current_app.config["HOTSPOT_MGR"].get_local_ip()
    url = connect.portal_url(address, cfg.get("portal_port", 8000)) + url_for("portal.set_page", set_id=set_id)
    return render_template(
        "teacher/set.html", set=data, query=query, set_url=url, qr=connect.qr_svg(url, scale=4),
        results=search_articles(query, current_app.config["MODULE_MGR"]) if query else [],
    )


@bp.route("/sets/<set_id>/upload", methods=["POST"])
def upload(set_id):
    _set_or_404(set_id)
    added, problems = 0, []
    for upload_file in request.files.getlist("file"):
        if not upload_file.filename:
            continue
        try:
            _shared().add_file(set_id, upload_file)
            added += 1
        except (ValueError, OSError) as e:
            problems.append(str(e))
    if added:
        flash(t("teacher.files_added", count=added), "success")
    for problem in problems:
        flash(problem, "error")
    return redirect(url_for("teacher.edit_set", set_id=set_id))


@bp.route("/sets/<set_id>/article", methods=["POST"])
def add_article(set_id):
    _set_or_404(set_id)
    module_id = request.form.get("module", "")
    path = request.form.get("path", "")
    manifest = current_app.config["MODULE_MGR"].get_manifest(module_id)
    if not manifest or manifest.get("type") != "zim" or not path:
        abort(400)
    _shared().add_article(set_id, module_id, path, request.form.get("title", ""))
    flash(t("teacher.article_added"), "success")
    return redirect(url_for("teacher.edit_set", set_id=set_id, q=request.form.get("q", "")))


@bp.route("/sets/<set_id>/remove", methods=["POST"])
def remove_item(set_id):
    _set_or_404(set_id)
    _shared().remove_item(set_id, request.form.get("item", ""))
    return redirect(url_for("teacher.edit_set", set_id=set_id))


@bp.route("/sets/<set_id>/delete", methods=["POST"])
def delete_set(set_id):
    _set_or_404(set_id)
    _shared().delete(set_id)
    flash(t("teacher.set_deleted"), "success")
    return redirect(url_for("teacher.home"))
