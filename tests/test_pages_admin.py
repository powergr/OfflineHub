"""Every admin page and action."""

import io
import json
import zipfile

import pytest

import core.blueprints.admin as admin_module
import core.downloader as dl
from conftest import make_zim
from core.auth import generate_salt, hash_password, verify_password


@pytest.fixture
def library(hub):
    hub.add_module("wikipedia_en_simple", "zim", name="Simple Wiki")
    hub.add_module("handbook", "pdf", name="Handbook")
    hub.add_module("country_cy", "mbtiles", name="Map: Cyprus")
    return hub


@pytest.fixture
def jobs(hub, monkeypatch):
    """Records what would be downloaded instead of downloading it."""
    calls = []
    installer = hub.app.config["INSTALLER"]
    for name in ("zim", "map_pack", "country", "llm", "update"):
        monkeypatch.setattr(installer, name,
                            lambda *args, name=name, **kw: calls.append((name, args[0])) or f"job-{len(calls)}")
    monkeypatch.setattr(dl, "resolve_catalogue_entry",
                        lambda *a, **k: {"url": "https://download.kiwix.org/x.zim", "size": 1000})
    return calls


def _page(client, url):
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.get_data(as_text=True)


GET_PAGES = ["/admin/home", "/admin/content", "/admin/content?welcome=1", "/admin/help",
             "/admin/settings", "/admin/poster", "/admin/login"]


@pytest.mark.parametrize("lang", ["en", "es", "fr", "de"])
@pytest.mark.parametrize("url", GET_PAGES)
def test_every_page_renders_in_every_language(library, url, lang):
    library.config["language"] = lang
    page = _page(library.admin(), url)
    assert f'lang="{lang}"' in page
    for prefix in ("home", "content", "poster", "help", "settings", "nav"):
        assert f">{prefix}." not in page


ADMIN_GETS = ["/admin/home", "/admin/content", "/admin/content/collections", "/admin/poster",
              "/admin/connect/status", "/admin/downloads/active", "/admin/downloads/countries",
              "/admin/diagnostics/export", "/admin/settings", "/admin/help"]
ADMIN_POSTS = ["/admin/connect", "/admin/hotspot/toggle", "/admin/teacher-pin", "/admin/downloads/collection",
               "/admin/downloads/quickstart", "/admin/downloads/search", "/admin/downloads/custom",
               "/admin/downloads/map", "/admin/downloads/map_country", "/admin/downloads/llm",
               "/admin/assistant/install", "/admin/assistant/audience", "/admin/benchmark/run",
               "/admin/content/check", "/admin/downloads/update", "/admin/downloads/update_all",
               "/admin/downloads/x/cancel", "/admin/modules/install", "/admin/modules/remove",
               "/admin/transfer/export", "/admin/transfer/import", "/admin/settings"]


@pytest.mark.parametrize("url", ADMIN_GETS)
def test_pages_need_a_login(hub, url):
    response = hub.visitor().get(url)
    assert response.status_code == 302 and "/admin/login" in response.headers["Location"]


@pytest.mark.parametrize("url", ADMIN_POSTS)
def test_actions_need_a_login_and_a_token(hub, url):
    assert "/admin/login" in hub.visitor().post(url).headers["Location"]
    client = hub.admin()
    del client.environ_base["HTTP_X_CSRF_TOKEN"]
    assert client.post(url).status_code == 403


@pytest.mark.parametrize("url", ADMIN_GETS + ADMIN_POSTS)
def test_nothing_but_setup_is_open_before_setup_is_done(hub, url):
    hub.config["first_run"] = True
    client = hub.visitor()
    response = client.post(url) if url in ADMIN_POSTS else client.get(url)
    assert response.status_code == 302 and "/admin/setup" in response.headers["Location"], url


# ── Login and setup ──────────────────────────────────────────────────────────

def _login(client, password):
    client.get("/admin/login")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    return client.post("/admin/login", data={"password": password, "csrf_token": token})


def test_login_logout_and_lockout(hub):
    hub.config["admin_password_salt"] = generate_salt()
    hub.config["admin_password_hash"] = hash_password("secret123", hub.config["admin_password_salt"])
    client = hub.visitor()
    assert "Incorrect password" in _login(client, "nope").get_data(as_text=True)
    assert _login(client, "secret123").headers["Location"].endswith("/admin/home")
    assert client.get("/admin/").status_code == 302
    client.get("/admin/logout")
    assert client.get("/admin/home").status_code == 302
    for _ in range(5):
        _login(client, "nope")
    assert "Too many attempts" in _login(client, "secret123").get_data(as_text=True)


def _finish(hub, **fields):
    hub.config["first_run"] = True
    client = hub.visitor()
    _page(client, "/admin/setup")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    data = {"admin_password": "secret123", "admin_password_confirm": "secret123",
            "ssid": "School", "hotspot_password": "goodpassword", "csrf_token": token, **fields}
    return client, client.post("/admin/setup/finish", data=data)


@pytest.mark.parametrize("people,mode", [("few", "hotspot"), ("class", "router"), ("many", "router")])
def test_setup_answers_are_saved(hub, people, mode):
    client, response = _finish(hub, people=people, country="CY", language="fr")
    assert "/admin/content?welcome=1" in response.headers["Location"]
    cfg = hub.config
    assert (cfg["first_run"], cfg["connect_mode"], cfg["country"], cfg["language"]) == (False, mode, "CY", "fr")
    assert verify_password("secret123", cfg["admin_password_hash"], cfg["admin_password_salt"])
    assert client.get("/admin/home").status_code == 200  # already logged in
    assert 'const COUNTRY = "CY"' in _page(client, "/admin/content?welcome=1")


@pytest.mark.parametrize("fields", [
    {"admin_password": "abc", "admin_password_confirm": "abc"},
    {"admin_password_confirm": "different"},
    {"hotspot_password": "short"},
])
def test_setup_refuses_bad_passwords(hub, fields):
    _client, response = _finish(hub, **fields)
    assert response.headers["Location"].endswith("/admin/setup")
    assert hub.config["first_run"] is True


def test_setup_language_can_be_switched_before_finishing(hub):
    hub.config["first_run"] = True
    assert "Welche Sprache" in _page(hub.visitor(), "/admin/setup?lang=de")
    assert "Cyprus" in _page(hub.visitor(), "/admin/setup")


# ── Home ─────────────────────────────────────────────────────────────────────

def test_home_says_whether_people_can_use_it(hub):
    hub.config["connect_mode"] = "router"
    assert "Not yet" in _page(hub.admin(), "/admin/home")
    hub.add_module("handbook", "pdf")
    hub.visitor("192.168.1.99").get("/")
    page = _page(hub.admin(), "/admin/home")
    assert "Everything is in place" in page and "Devices seen in the last 10 minutes: 1" in page
    assert "http://192.168.1.10:8000" in page and "/connect-help" in page


def test_connection_choice_and_wifi_details(hub):
    client = hub.admin()
    client.post("/admin/connect", data={"mode": "router"})
    client.post("/admin/connect", data={"mode": "router", "ssid": "Library", "password": "readmore1"})
    assert hub.config["router_wifi"] == {"ssid": "Library", "password": "readmore1"}
    assert hub.config["hotspot"]["ssid"] == "OfflineHub"

    page = client.post("/admin/connect", data={"mode": "router", "ssid": "x", "password": "123"},
                       follow_redirects=True).get_data(as_text=True)
    assert "8 to 63" in page and hub.config["router_wifi"]["ssid"] == "Library"

    client.post("/admin/connect", data={"mode": "hotspot", "ssid": "MyHub", "password": "password99"})
    assert hub.config["hotspot"]["ssid"] == "MyHub"
    client.post("/admin/connect", data={"mode": "carrier-pigeon"})
    assert hub.config["connect_mode"] == "hotspot"


def test_hotspot_button_starts_stops_and_reports_problems(hub, monkeypatch):
    manager = hub.app.config["HOTSPOT_MGR"]
    monkeypatch.setattr(manager, "start", lambda: (False, "Administrator rights are required"))
    page = hub.admin().post("/admin/hotspot/toggle", follow_redirects=True).get_data(as_text=True)
    assert "Administrator rights" in page
    monkeypatch.setattr(manager, "start", lambda: (True, "ok"))
    hub.admin().post("/admin/hotspot/toggle")
    assert hub.config["hotspot"]["enabled"] is True
    stopped = []
    monkeypatch.setattr(manager, "is_running", lambda: True)
    monkeypatch.setattr(manager, "stop", lambda: stopped.append(True))
    monkeypatch.setattr(admin_module.connect, "hotspot_places", lambda: (3, 8))
    assert hub.admin().get("/admin/connect/status").get_json()["places"] == {"used": 3, "maximum": 8}
    hub.admin().post("/admin/hotspot/toggle")
    assert stopped and hub.config["hotspot"]["enabled"] is False


def test_poster_has_both_codes(hub):
    page = _page(hub.admin(), "/admin/poster")
    assert page.count("<svg") == 2 and "offlinehub2026" in page and "http://192.168.1.10:8000" in page
    hub.config["connect_mode"] = "router"  # Wi-Fi details unknown: address code only
    assert _page(hub.admin(), "/admin/poster").count("<svg") == 1


def test_teacher_pin_set_and_removed(hub):
    client = hub.admin()
    client.post("/admin/teacher-pin", data={"pin": "12"})
    assert not hub.config.get("teacher_pin_hash")
    client.post("/admin/teacher-pin", data={"pin": "4321"})
    assert verify_password("4321", hub.config["teacher_pin_hash"], hub.config["teacher_pin_salt"])
    client.post("/admin/teacher-pin", data={"action": "remove"})
    assert hub.config["teacher_pin_hash"] == ""


def test_updates_are_listed_and_only_fetched_when_asked(library, jobs, monkeypatch):
    updates = library.app.config["UPDATES"]
    updates._result = {"items": [{"key": "handbook", "name": "Handbook", "size": 2_000_000}],
                       "total_size": 2_000_000, "online": True, "checked_at": 1}
    page = _page(library.admin(), "/admin/home")
    assert "Update all (1, 2 MB)" in page and jobs == []

    response = library.admin().post("/admin/downloads/update_all", headers={"Accept": "application/json"})
    assert response.get_json() == {"job_ids": ["job-1"]} and jobs == [("update", "handbook")]
    assert library.admin().post("/admin/downloads/update_all").status_code == 302

    monkeypatch.setattr(updates, "check", lambda: {"items": [], "online": False})
    page = library.admin().post("/admin/content/check", follow_redirects=True).get_data(as_text=True)
    assert "no internet" in page
    monkeypatch.setattr(updates, "check", lambda: {"items": [], "online": True})
    page = library.admin().post("/admin/content/check", follow_redirects=True).get_data(as_text=True)
    assert "Everything is up to date" in page


# ── Content ──────────────────────────────────────────────────────────────────

def test_content_lists_what_is_installed(library):
    page = _page(library.admin(), "/admin/content")
    for text in ("Simple Wiki", "Handbook", "Map: Cyprus", "Set up the helper"):
        assert text in page
    library.add_module("assistant_phi4_mini", "llm", name="Helper")
    page = _page(library.admin(), "/admin/content")
    assert 'name="audience"' in page and "Set up the helper" not in page


def test_collections_show_sizes_and_whether_they_fit(library, jobs, monkeypatch):
    library.add_module("wikipedia_en_simple_full", "zim")
    data = library.admin().get("/admin/content/collections").get_json()
    essentials = data["collections"]["essentials"]
    assert essentials["fits"] and essentials["remaining_size"] == 4000 - 1000  # one is installed

    response = library.admin().post("/admin/downloads/collection", json={"tier": "essentials"})
    assert len(response.get_json()["job_ids"]) == 3
    assert [k for _, k in jobs] == ["vikidia_en", "wiktionary_en_simple", "wikipedia_en_medicine"]

    monkeypatch.setattr(admin_module, "_free_bytes", lambda: 10)
    assert library.admin().get("/admin/content/collections").get_json()["collections"]["full"]["fits"] is False
    assert library.admin().post("/admin/downloads/collection", json={"tier": "full"}).status_code == 409
    assert library.admin().post("/admin/downloads/collection", json={"tier": "huge"}).status_code == 404


def test_single_items_maps_and_models(library, jobs):
    client = library.admin()

    def post(url, body):
        return client.post(url, json=body).status_code

    assert post("/admin/downloads/quickstart", {"key": "vikidia_en"}) == 200
    assert post("/admin/downloads/quickstart", {"key": "wikipedia_en_simple"}) == 409
    assert post("/admin/downloads/quickstart", {"key": "nope"}) == 404
    assert post("/admin/downloads/map", {"key": "map_world_overview"}) == 200
    assert post("/admin/downloads/map", {"key": "map_uk"}) == 404
    assert post("/admin/downloads/map_country", {"iso": "GR"}) == 200
    assert post("/admin/downloads/map_country", {"iso": "CY"}) == 409
    assert post("/admin/downloads/map_country", {"iso": "??"}) == 404
    assert post("/admin/downloads/llm", {"key": "assistant_phi4_mini"}) == 200
    assert post("/admin/downloads/llm", {"key": "nope"}) == 404
    assert post("/admin/downloads/update", {"key": "handbook"}) == 200
    assert post("/admin/downloads/update", {"key": "..\\x"}) == 404
    assert [c[0] for c in jobs] == ["zim", "map_pack", "country", "llm", "update"]

    countries = client.get("/admin/downloads/countries").get_json()["countries"]
    cyprus = next(c for c in countries if c["iso"] == "CY")
    assert cyprus["installed"] and cyprus["est_size_mb"] > 0


def test_helper_setup_picks_what_the_pc_can_run(library, jobs, monkeypatch):
    monkeypatch.setattr(admin_module, "run_benchmark", lambda *a: {"recommended": None})
    assert library.admin().post("/admin/assistant/install").status_code == 409
    monkeypatch.setattr(admin_module, "run_benchmark", lambda *a: {"recommended": "assistant_phi3_mini"})
    assert library.admin().post("/admin/assistant/install").status_code == 200
    assert jobs == [("llm", "assistant_phi3_mini")]

    library.admin().post("/admin/assistant/audience", data={"audience": "teachers"})
    assert library.config["helper_audience"] == "teachers"
    assert library.admin().post("/admin/assistant/audience", data={"audience": "x"}).status_code == 400


def test_kiwix_search_and_adding_a_result(library, jobs, monkeypatch):
    client = library.admin()
    monkeypatch.setattr(dl, "search_catalogue", lambda q, lang="eng", count=20: [{"title": q, "lang": lang}])
    assert client.post("/admin/downloads/search", json={"q": "cooking"}).get_json()["results"][0]["title"] == "cooking"
    assert client.post("/admin/downloads/search", json={"q": ""}).get_json() == {"results": []}

    def fail(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(dl, "search_catalogue", fail)
    assert client.post("/admin/downloads/search", json={"q": "x"}).status_code == 502

    good = {"title": "Cooking", "url": "https://download.kiwix.org/zim/c.zim",
            "opds_name": "cooking_en", "opds_flavour": "nopic", "lang": "eng"}
    assert client.post("/admin/downloads/custom", json=good).get_json()["key"] == "cooking_en_nopic"
    assert client.post("/admin/downloads/custom", json={**good, "url": "https://evil.example/c.zim"}).status_code == 400
    assert client.post("/admin/downloads/custom", json={"title": "x"}).status_code == 400
    known = {**good, "opds_name": "wikipedia_en-simple_all", "opds_flavour": "mini"}
    assert client.post("/admin/downloads/custom", json=known).status_code == 409  # already installed


def test_add_files_by_upload_and_by_path(library, tmp_path):
    client = library.admin()
    zim = make_zim(tmp_path / "My Book.zim")
    with open(zim, "rb") as f:
        response = client.post("/admin/modules/install", content_type="multipart/form-data",
                               data={"file": (io.BytesIO(f.read()), "My Book.zim")},
                               headers={"Accept": "application/json"})
    assert response.get_json() == {"ok": True}
    assert (library.dirs["modules"] / "my_book" / "manifest.json").exists()

    response = client.post("/admin/modules/install", data={"file": (io.BytesIO(b"x"), "a.exe")},
                           content_type="multipart/form-data", headers={"Accept": "application/json"})
    assert response.status_code == 400 and "Unsupported" in response.get_json()["error"]

    other = make_zim(tmp_path / "second.zim")
    page = client.post("/admin/modules/install", data={"filepath": f'"{other}"'},
                       follow_redirects=True).get_data(as_text=True)
    assert "Module installed" in page
    page = client.post("/admin/modules/install", data={"filepath": "C:\\no\\such.zim"},
                       follow_redirects=True).get_data(as_text=True)
    assert "File not found" in page


def test_remove_closes_an_open_map_first(library):
    library.visitor().get("/tiles/country_cy/0/0/0.png")
    library.visitor().get("/content/wikipedia_en_simple/Volcano")
    for key in ("country_cy", "wikipedia_en_simple"):
        library.admin().post("/admin/modules/remove", data={"folder": key})
        assert not (library.dirs["modules"] / key).exists(), key


def test_usb_copy_runs_as_a_job(library, tmp_path):
    usb = tmp_path / "usb"
    usb.mkdir()
    client = library.admin()
    assert client.post("/admin/transfer/export", json={"folder": "Q:\\nope"}).status_code == 400
    assert client.post("/admin/transfer/import", json={"folder": ""}).status_code == 400

    job = client.post("/admin/transfer/export", json={"folder": str(usb)}).get_json()["job_id"]
    library.queue.join()
    assert client.get(f"/admin/downloads/{job}/status").get_json()["success"]
    assert (usb / "OfflineHubLibrary" / "modules" / "handbook" / "manifest.json").is_file()

    client.post("/admin/modules/remove", data={"folder": "handbook"})
    job = client.post("/admin/transfer/import", json={"folder": str(usb)}).get_json()["job_id"]
    library.queue.join()
    assert client.get(f"/admin/downloads/{job}/status").get_json()["success"]
    assert library.modules.get_pdf_reader("handbook").search("volcano")


def test_job_status_and_cancel(hub):
    client = hub.admin()
    assert client.get("/admin/downloads/nope/status").status_code == 404
    assert client.post("/admin/downloads/nope/cancel").status_code == 404
    job = hub.app.config["JOBS"].new_job("k", "Label")
    assert client.get("/admin/downloads/active").get_json()["jobs"][0]["label"] == "Label"
    assert client.post(f"/admin/downloads/{job}/cancel").status_code == 204
    assert client.get("/admin/downloads/active").get_json() == {"jobs": []}


# ── Settings and diagnostics ─────────────────────────────────────────────────

def test_settings_are_checked_and_saved(hub, monkeypatch):
    autostart = []
    monkeypatch.setattr(admin_module, "_set_autostart", autostart.append)
    client = hub.admin()

    def save(**data):
        return client.post("/admin/settings", data={"portal_port": "8000", **data},
                           follow_redirects=True).get_data(as_text=True)

    assert "Port must be a number" in save(portal_port="abc")
    assert "Port must be a number" in save(portal_port="99999")
    assert "do not match" in save(new_password="secret123", confirm_password="other123")
    assert "at least 6" in save(new_password="abc", confirm_password="abc")
    save(portal_port="8080", language="de", autostart="on", new_password="newsecret", confirm_password="newsecret")
    assert hub.config["portal_port"] == 8080 and hub.config["language"] == "de"
    assert verify_password("newsecret", hub.config["admin_password_hash"], hub.config["admin_password_salt"])
    save()
    assert autostart == [True, False]  # switching it off removes it again


def test_diagnostics_hide_every_secret(library):
    library.config.update(teacher_pin_hash="TEACHERHASH", teacher_pin_salt="TEACHERSALT",
                          admin_password_hash="ADMINHASH", router_wifi={"ssid": "r", "password": "ROUTERPASS"})
    response = library.admin().get("/admin/diagnostics/export")
    with zipfile.ZipFile(io.BytesIO(response.data)) as z:
        text = z.read("config.json").decode()
        modules = json.loads(z.read("installed_modules.json"))
    for secret in ("TEACHERHASH", "TEACHERSALT", "ADMINHASH", "ROUTERPASS", "offlinehub2026", "test-key"):
        assert secret not in text, secret
    assert len(modules) == 3


def test_app_version_check(hub, monkeypatch):
    monkeypatch.setattr("core.update_check.check_for_update", lambda v: {"version": "9.9", "url": "u"})
    assert hub.admin().get("/admin/updates/check").get_json()["available"] is True
    monkeypatch.setattr("core.update_check.check_for_update", lambda v: None)
    assert hub.admin().get("/admin/updates/check").get_json() == {"available": False}


def test_search_can_look_in_another_language(library, monkeypatch):
    asked = []
    monkeypatch.setattr(dl, "search_catalogue", lambda q, lang="eng", count=20: asked.append(lang) or [])
    client = library.admin()
    for body in ({}, {"lang": "deu"}, {"lang": ""}, {"lang": "../x"}):
        client.post("/admin/downloads/search", json={"q": "x", **body})
    assert asked == ["eng", "deu", "", "eng"]
    assert 'value="eng" selected' in _page(client, "/admin/content")
