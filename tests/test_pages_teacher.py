"""The teacher corner: switched on by a PIN, closed to everyone else."""

import io

import pytest

from core.auth import generate_salt, hash_password


def _set_pin(hub, pin="1234"):
    hub.config["teacher_pin_salt"] = generate_salt()
    hub.config["teacher_pin_hash"] = hash_password(pin, hub.config["teacher_pin_salt"])


def _teacher(hub, pin="1234"):
    client = hub.visitor()
    client.get("/teacher/login")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    response = client.post("/teacher/login", data={"pin": pin, "csrf_token": token})
    client.environ_base["HTTP_X_CSRF_TOKEN"] = token
    return client, response


def test_switched_off_until_the_admin_sets_a_pin(hub):
    page = hub.visitor().get("/teacher/login").get_data(as_text=True)
    assert "switched off" in page and 'name="pin"' not in page
    assert "/teacher/login" in hub.visitor().get("/teacher/").headers["Location"]


@pytest.mark.parametrize("method,url", [
    ("get", "/teacher/"), ("post", "/teacher/sets"), ("get", "/teacher/sets/000000000000"),
    ("post", "/teacher/sets/000000000000/upload"), ("post", "/teacher/sets/000000000000/article"),
    ("post", "/teacher/sets/000000000000/remove"), ("post", "/teacher/sets/000000000000/delete"),
])
def test_every_teacher_page_needs_the_pin(hub, method, url):
    _set_pin(hub)
    response = getattr(hub.visitor(), method)(url)
    assert response.status_code == 302 and "/teacher/login" in response.headers["Location"]


def test_wrong_pin_then_lockout(hub):
    _set_pin(hub)
    client, response = _teacher(hub, "9999")
    assert "not right" in response.get_data(as_text=True)
    for _ in range(5):
        client, response = _teacher(hub, "9999")
    assert "Too many attempts" in response.get_data(as_text=True)
    assert _teacher(hub, "1234")[1].status_code == 200  # still locked out


def test_changing_the_pin_ends_old_teacher_sessions(hub):
    _set_pin(hub)
    client, response = _teacher(hub)
    assert response.status_code == 302 and client.get("/teacher/").status_code == 200
    _set_pin(hub, "5678")
    assert client.get("/teacher/").status_code == 302


def test_posts_need_the_csrf_token(hub):
    _set_pin(hub)
    client, _ = _teacher(hub)
    del client.environ_base["HTTP_X_CSRF_TOKEN"]
    assert client.post("/teacher/sets", data={"title": "x"}).status_code == 403


def test_a_whole_lesson_from_start_to_finish(hub):
    hub.add_module("wiki", "zim", name="Wiki")
    _set_pin(hub)
    client, _ = _teacher(hub)
    assert "There are no sets yet" in client.get("/teacher/").get_data(as_text=True)

    response = client.post("/teacher/sets", data={"title": "Rivers", "description": "Year 5"})
    url = response.headers["Location"]
    set_id = url.rsplit("/", 1)[1]

    response = client.post(f"{url}/upload", content_type="multipart/form-data", follow_redirects=True, data={
        "file": [(io.BytesIO(b"%PDF-1.4"), "map.pdf"), (io.BytesIO(b"<html>"), "bad.html")],
    })
    page = response.get_data(as_text=True)
    assert "Files added: 1" in page and "can&#39;t be shared" in page

    page = client.get(url, query_string={"q": "river"}).get_data(as_text=True)
    assert 'name="path" value="River"' in page and "<svg" in page
    assert f"http://192.168.1.10:8000/set/{set_id}" in page

    client.post(f"{url}/article", data={"module": "wiki", "path": "River", "title": "River"})
    assert [i["title"] for i in hub.shared.get(set_id)["items"]] == ["map", "River"]
    assert client.post(f"{url}/article", data={"module": "nope", "path": "x"}).status_code == 400

    public = hub.visitor("192.168.1.77").get(f"/set/{set_id}").get_data(as_text=True)
    assert "map" in public and "/content/wiki/River" in public

    client.post(f"{url}/remove", data={"item": hub.shared.get(set_id)["items"][0]["id"]})
    assert len(hub.shared.get(set_id)["items"]) == 1
    client.post(f"{url}/delete")
    assert hub.shared.get(set_id) is None
    assert client.get(url).status_code == 404

    assert client.get("/teacher/logout").status_code == 302
    assert client.get("/teacher/").status_code == 302


def test_a_set_without_a_name_is_refused(hub):
    _set_pin(hub)
    client, _ = _teacher(hub)
    page = client.post("/teacher/sets", data={"title": "  "}, follow_redirects=True).get_data(as_text=True)
    assert "give the set a name" in page


@pytest.mark.parametrize("lang", ["en", "es", "fr", "de"])
def test_teacher_pages_render_in_every_language(hub, lang):
    set_id = hub.shared.create("Set")
    client = hub.admin()
    client.set_cookie("lang", lang)
    for url in ("/teacher/", f"/teacher/sets/{set_id}", "/teacher/login"):
        page = client.get(url).get_data(as_text=True)
        assert f'lang="{lang}"' in page and ">teacher." not in page
