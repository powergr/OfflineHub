"""The content list: what goes in each collection, and what it may not do."""

import json

import core.content_list as content_list
import core.downloader as dl


def _list(**parts):
    return {"version": 1, **parts}


def test_shipped_list_only_names_items_the_app_knows():
    with open(content_list.BUNDLED_PATH, encoding="utf-8") as f:
        data = json.load(f)
    for lang, tiers in data["collections"].items():
        assert set(tiers) == {"essentials", "full"}, lang
        for keys in tiers.values():
            assert [k for k in keys if k not in dl.CATALOGUE] == [], lang
        wanted = {"en": "eng", "es": "spa", "fr": "fra", "de": "deu"}[lang]
        assert {dl.CATALOGUE[k].get("lang", "eng") for k in tiers["full"]} <= {wanted, "eng"}
    content_list.load()
    assert content_list.collections_for("de")["essentials"]


def test_unknown_language_falls_back_to_english():
    content_list.apply(_list(collections={"en": {"essentials": ["vikidia_en"]}}))
    assert content_list.collections_for("el") == {"essentials": ["vikidia_en"]}


def test_new_items_are_added_without_any_address_from_the_list():
    content_list.apply(_list(items={"new_book": {
        "name": "New", "opds_name": "new_book_all", "opds_flavour": "nopic", "lang": "fra",
        "url": "https://evil.example/x.zim", "shelf": "health",
    }}, collections={"fr": {"essentials": ["new_book", "no_such_item", 5]}}))
    item = dl.CATALOGUE["new_book"]
    assert "url" not in item and item["shelf"] == "health"
    assert content_list.collections_for("fr")["essentials"] == ["new_book"]


def test_bad_entries_are_ignored():
    content_list.apply(_list(items={
        "../escape": {"name": "x", "opds_name": "y"},
        "no_name": {"opds_name": "y"},
        "odd_opds": {"name": "x", "opds_name": "a b/c"},
    }))
    assert not {"../escape", "no_name", "odd_opds"} & set(dl.CATALOGUE)
    assert content_list.apply({"version": 2}) is False
    assert content_list.apply([]) is False


def test_model_revision_may_only_be_a_commit_hash(monkeypatch):
    key = "assistant_phi4_mini"
    monkeypatch.setitem(dl.LLM_CATALOGUE, key, dict(dl.LLM_CATALOGUE[key]))
    content_list.apply(_list(models={key: {"revision": "main"}}))
    assert dl.LLM_CATALOGUE[key]["revision"] != "main"
    content_list.apply(_list(models={key: {"revision": "a" * 40, "repo": "evil/repo"}}))
    assert dl.LLM_CATALOGUE[key]["revision"] == "a" * 40
    assert dl.LLM_CATALOGUE[key]["repo"].startswith("microsoft/")


class _Reply:
    def __init__(self, body):
        self.content = body

    def raise_for_status(self):
        pass


def test_refresh_saves_a_good_list_and_ignores_a_bad_one(monkeypatch):
    good = json.dumps(_list(collections={"en": {"full": ["vikidia_en"]}})).encode()
    monkeypatch.setattr(content_list.requests, "get", lambda url, **kw: _Reply(good))
    assert content_list.refresh() is True
    with open(content_list.CACHE_PATH, encoding="utf-8") as f:
        assert json.load(f)["version"] == 1

    for body in (b"<html>", json.dumps({"version": 9}).encode(), b" " * 300_000):
        monkeypatch.setattr(content_list.requests, "get", lambda url, body=body, **kw: _Reply(body))
        assert content_list.refresh() is False


def test_refresh_is_quiet_offline_and_refuses_other_sites(monkeypatch):
    def offline(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(content_list.requests, "get", offline)
    assert content_list.refresh() is False
    assert content_list.refresh("http://example.com/list.json") is False
