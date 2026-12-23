"""
web: small request helpers shared by the admin, teacher and visitor pages:
which language to speak, CSRF protection, and a lockout for guessed
passwords and PINs.
"""

import secrets
import threading
import time

from flask import abort, current_app, request, session

from core.i18n import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, translate

LANG_COOKIE = "lang"


def current_lang() -> str:
    """Visitors and teachers may pick their own language. The admin pages
    follow the language chosen in Settings."""
    config = current_app.config["APP_CONFIG"]
    if request.blueprint in ("portal", "teacher"):
        chosen = request.cookies.get(LANG_COOKIE)
        if chosen in SUPPORTED_LANGUAGES:
            return chosen
    return config.get("language", DEFAULT_LANGUAGE)


def t(key: str, **kwargs) -> str:
    return translate(key, current_lang(), **kwargs)


# ── CSRF ─────────────────────────────────────────────────────────────────────
# A session-bound token. Forms carry it as a hidden field, and the pages'
# scripts send it as an X-CSRF-Token header.

def csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def check_csrf():
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    submitted = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    expected = session.get("csrf_token")
    if not expected or not submitted or not secrets.compare_digest(submitted, expected):
        abort(403)
    return None


class Lockout:
    """Blocks an address after too many wrong guesses in a short time."""

    def __init__(self, max_attempts: int = 5, window: int = 300):
        self.max_attempts, self.window = max_attempts, window
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def is_locked(self, who: str) -> bool:
        with self._lock:
            recent = [t for t in self._failures.get(who, []) if time.time() - t < self.window]
            self._failures[who] = recent
            return len(recent) >= self.max_attempts

    def fail(self, who: str):
        with self._lock:
            self._failures.setdefault(who, []).append(time.time())

    def clear(self, who: str):
        with self._lock:
            self._failures.pop(who, None)
