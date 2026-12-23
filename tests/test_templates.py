"""Mistakes that a page can show without failing to render."""

import glob
import json
import re

import pytest

_CALL = re.compile(r"""(?<![\w.])(?:web\.)?t\(\s*['"]([a-z_]+\.[a-z_0-9]+)['"]""")


# Labels finished at run time, with every ending they can have.
_ENDINGS = {
    "home.mode_": ("hotspot", "router", "wifi"),
    "content.audience_": ("everyone", "teachers", "off"),
    "setup.people_": ("few", "class", "many"),
}


def _sources():
    for pattern in ("templates/**/*.html", "core/**/*.py", "main.py"):
        yield from glob.glob(pattern, recursive=True)


@pytest.mark.parametrize("lang", ["en", "es", "fr", "de"])
def test_every_label_the_app_asks_for_exists(lang):
    with open(f"translations/{lang}.json", encoding="utf-8") as f:
        labels = json.load(f)
    missing = set()
    for path in _sources():
        with open(path, encoding="utf-8") as f:
            for key in _CALL.findall(f.read()):
                wanted = [key + end for end in _ENDINGS.get(key, ("",))]
                missing |= {name for name in wanted if name not in labels}
    assert missing == set()


def test_templates_never_read_a_field_named_like_a_dict_method():
    # In Jinja "m.update" is the dictionary's own method, and always true.
    for path in glob.glob("templates/**/*.html", recursive=True):
        with open(path, encoding="utf-8") as f:
            for code in re.findall(r"\{[{%].*?[%}]\}", f.read()):
                code = re.sub(r"'[^']*'|\"[^\"]*\"", "''", code)  # ignore quoted text
                assert not re.search(r"\.(update|keys|values|copy|pop|clear)\b(?!\()", code), (path, code)


def test_update_button_only_when_there_is_an_update(hub):
    hub.add_module("handbook", "pdf", name="Handbook")
    updates = hub.app.config["UPDATES"]
    page = hub.admin().get("/admin/content").get_data(as_text=True)
    assert 'data-post="/admin/downloads/update"' not in page

    updates._result = {"items": [{"key": "handbook", "name": "Handbook", "size": 5}],
                       "total_size": 5, "online": True, "checked_at": 1}
    page = hub.admin().get("/admin/content").get_data(as_text=True)
    assert 'data-post="/admin/downloads/update"' in page


@pytest.mark.parametrize("seconds,words", [(10, "just now"), (7200, "2 hours ago"), (86400 * 3, "3 days ago")])
def test_when_updates_were_last_checked(hub, seconds, words):
    import time

    hub.app.config["UPDATES"]._result = {"items": [], "total_size": 0, "online": True,
                                         "checked_at": int(time.time()) - seconds}
    assert words in hub.admin().get("/admin/home").get_data(as_text=True)


def test_an_exact_title_comes_first(hub):
    hub.add_module("words", "zim", content=[
        ("Volcanoes", "volcanoes", "volcano volcano volcano, more than one volcano"),
        ("Volcanic", "volcanic", "volcano related: volcano"),
        ("Volcano", "volcano", "a mountain"),
    ])
    from core.retrieval import search_any

    reader = hub.modules.get_zim_reader("words")
    assert search_any(reader, "what is a volcano", 2)[0] == ("volcano", "Volcano")


def test_advanced_list_shows_the_library_language_and_english(hub):
    page = hub.admin().get("/admin/content").get_data(as_text=True)
    assert "Klexikon" not in page
    hub.config["language"] = "de"
    assert "Klexikon" in hub.admin().get("/admin/content").get_data(as_text=True)
