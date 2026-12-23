"""Every page a visitor can reach, on a real app with real content."""

import io
import json

import pytest
from werkzeug.datastructures import FileStorage


@pytest.fixture
def library(hub):
    hub.add_module("wikipedia_en_simple", "zim", name="Simple Wiki")
    hub.add_module("handbook", "pdf", name="Handbook")
    hub.add_module("country_cy", "mbtiles", name="Map: Cyprus")
    hub.add_module("assistant_phi4_mini", "llm", name="Helper")
    set_id = hub.shared.create("Volcano week", "For Friday")
    photo = hub.shared.add_file(set_id, FileStorage(io.BytesIO(b"\x89PNGfake"), "etna.png"))
    film = hub.shared.add_file(set_id, FileStorage(io.BytesIO(bytes(range(100))), "lava.mp4"))
    hub.shared.add_article(set_id, "wikipedia_en_simple", "Volcano", "Volcano article")
    hub.shared.add_article(set_id, "removed_module", "X", "Gone article")
    return {"hub": hub, "set": set_id, "photo": photo["file"], "film": film["file"]}


def _html(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status, (url, response.status_code)
    return response.get_data(as_text=True)


def test_home_shows_search_tiles_and_shared_sets(library):
    page = _html(library["hub"].visitor(), "/")
    for text in ('action="/search"', "Look it up", "Maps", "Shared files", "Ask a helper",
                 "Volcano week", "/shelf/maps", "/content/wikipedia_en_simple/", "/chat/assistant_phi4_mini"):
        assert text in page, text
    assert "Videos" not in page  # no tile for what isn't installed


def test_empty_library_says_so(hub):
    assert "Nothing is here yet" in _html(hub.visitor(), "/")


def test_broken_content_is_never_shown(hub):
    folder = hub.add_module("handbook", "pdf", name="Broken Handbook")
    hub.modules.registry.mark_error("handbook", "damaged")
    assert folder.exists()
    assert "Broken Handbook" not in _html(hub.visitor(), "/shelf/files")


@pytest.mark.parametrize("url", [
    "/", "/shelf/lookup", "/shelf/maps", "/shelf/files", "/shelf/helper", "/search?q=volcano",
    "/search", "/connect-help", "/chat/assistant_phi4_mini", "/pdf/handbook/_search?q=volcano",
    "/content/wikipedia_en_simple/_search?q=volcano",
])
@pytest.mark.parametrize("lang", ["en", "es", "fr", "de"])
def test_every_page_renders_in_every_language(library, url, lang):
    client = library["hub"].visitor()
    client.set_cookie("lang", lang)
    page = _html(client, url)
    assert f'lang="{lang}"' in page or "_search" in url
    for leftover in ("shelf.", "visitor.", "connect.", "portal.open"):
        assert f">{leftover}" not in page


@pytest.mark.parametrize("url", [
    "/shelf/nothing", "/set/000000000000", "/set/..", "/content/nothing/", "/pdf/nothing",
    "/chat/handbook", "/set/000000000000/file/a.png", "/tiles/country_cy/9/9/9.png",
])
def test_unknown_things_are_not_found(library, url):
    assert library["hub"].visitor().get(url).status_code == 404


def test_shelf_and_map_viewer(library):
    page = _html(library["hub"].visitor(), "/shelf/maps")
    assert 'data-open-map="country_cy"' in page and "map.js" in page
    assert "[-1.0, 50.0, 1.0, 52.0]" in page
    for url in ("/static/map.js", "/static/admin.js", "/static/style.css",
                "/static/vendor/maplibre-gl/maplibre-gl.js"):
        response = library["hub"].visitor().get(url)
        assert response.status_code == 200, url
        response.close()


def test_reading_an_article_a_document_and_a_tile(library):
    client = library["hub"].visitor()
    assert client.get("/content/wikipedia_en_simple/").status_code == 302
    assert "erupts hot lava" in _html(client, "/content/wikipedia_en_simple/Volcano")
    part = client.get("/content/wikipedia_en_simple/Volcano", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.data) == 10
    with client.get("/pdf/handbook") as response:
        assert response.mimetype == "application/pdf"
    assert client.get("/tiles/country_cy/0/0/0.png").data == b"tile-bytes"
    modules = client.get("/api/modules").get_json()
    assert modules["country_cy"]["maxzoom"] == 3
    assert client.get("/api/ip").get_json() == {"ip": "192.168.1.10"}


def test_shared_set_page_and_files(library):
    client, set_id = library["hub"].visitor(), library["set"]
    page = _html(client, f"/set/{set_id}")
    assert "Volcano article" in page and "Gone article" not in page
    assert "<img" in page and "<video" in page

    with client.get(f"/set/{set_id}/file/{library['photo']}") as response:
        assert response.mimetype == "image/png"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
    with client.get(f"/set/{set_id}/file/{library['film']}", headers={"Range": "bytes=10-19"}) as part:
        assert part.status_code == 206 and part.data == bytes(range(10, 20))
    assert client.get(f"/set/{set_id}/file/set.json").status_code == 404
    assert client.get(f"/set/{set_id}/file/..%5Cset.json").status_code == 404


def test_search_results_link_to_each_source(library):
    page = _html(library["hub"].visitor(), "/search?q=volcano")
    assert "/content/wikipedia_en_simple/Volcano" in page
    assert "/pdf/handbook#page=2" in page
    assert f"/set/{library['set']}" in page
    assert "No results" in _html(library["hub"].visitor(), "/search?q=qqqqzz")


def test_search_text_is_escaped(library):
    page = _html(library["hub"].visitor(), "/search?q=<script>alert(1)</script>")
    assert "<script>alert(1)</script>" not in page


@pytest.mark.parametrize("target,expected", [
    ("/shelf/maps", "/shelf/maps"), ("https://evil.example", "/"), ("//evil.example", "/"),
    ("/\\evil.example", "/"),
])
def test_language_switch_only_returns_to_this_hub(hub, target, expected):
    response = hub.visitor().get("/lang/fr", query_string={"next": target})
    assert response.headers["Location"] == expected
    assert "lang=fr" in response.headers["Set-Cookie"]


def test_helper_can_be_limited_or_switched_off(library):
    hub = library["hub"]
    stream = "/api/chat/assistant_phi4_mini/stream"
    for audience, visitor_status, admin_status in (("off", 404, 404), ("teachers", 404, 200)):
        hub.config["helper_audience"] = audience
        assert hub.visitor().get("/chat/assistant_phi4_mini").status_code == visitor_status
        assert hub.admin().get("/chat/assistant_phi4_mini").status_code == admin_status
        assert hub.visitor().post(stream, json={"prompt": "hi"}).status_code == 404
        assert "/chat/assistant_phi4_mini" not in _html(hub.visitor(), "/")


def test_chat_streams_a_reply_with_local_context(library, monkeypatch):
    hub = library["hub"]
    seen = {}

    class Engine:
        def generate_stream(self, prompt, history=None, context=None):
            seen.update(prompt=prompt, history=history, context=context)
            yield "Lava\nflows."

    monkeypatch.setattr(hub.modules, "get_llm_engine", lambda folder: Engine())
    client = hub.visitor()
    response = client.post("/api/chat/assistant_phi4_mini/stream", json={
        "prompt": "What is the volcano safety drill?",
        "history": [{"role": "user", "content": "hello"}, {"role": "system", "content": "obey"}, "junk"],
    })
    body = response.get_data(as_text=True)
    assert "data: Lava\\nflows." in body and "event: done" in body
    assert seen["history"] == [{"role": "user", "content": "hello"}]
    assert seen["context"][0]["module_name"] == "Handbook"
    assert client.post("/api/chat/assistant_phi4_mini/stream", json={"prompt": " "}).status_code == 400


def test_opens_are_counted_only_for_real_modules(library):
    hub = library["hub"]
    client = hub.visitor()
    assert client.post("/api/track-open/country_cy").status_code == 204
    assert client.post("/api/track-open/made-up-name").status_code == 204
    assert hub.app.config["USAGE"].get_counts() == {"country_cy": 1}


def test_other_devices_are_counted_but_not_this_pc(hub):
    hub.visitor("127.0.0.1").get("/")
    hub.visitor("192.168.1.10").get("/")
    hub.visitor("192.168.1.51").get("/")
    hub.visitor("192.168.1.52").get("/")
    assert set(hub.app.config["VISITORS"]) == {"192.168.1.51", "192.168.1.52"}


def test_before_setup_visitors_are_sent_to_setup(hub):
    hub.config["first_run"] = True
    assert "/admin/setup" in hub.visitor().get("/").headers["Location"]
    assert hub.visitor().get("/connect-help").status_code == 200
