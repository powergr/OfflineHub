"""
Tests core/updates.py: finding newer content. It only looks. Nothing here may
download anything.
"""

import json
from datetime import date, timedelta

import pytest

import core.updates as updates
from core.downloader import LLM_CATALOGUE

OLD = "https://download.kiwix.org/zim/wp_2026-01.zim"
NEW = "https://download.kiwix.org/zim/wp_2026-06.zim"


class _Modules:
    def __init__(self, **modules):
        self.modules = modules

    def list_modules(self):
        return list(self.modules.items())


def _zim(source_url=OLD, **extra):
    return {"name": "Wiki", "type": "zim", "source_url": source_url, "opds_name": "wp", **extra}


@pytest.fixture
def live(monkeypatch):
    """What Kiwix currently publishes."""
    answer = {"url": NEW, "size": 500}

    def resolve(name, flavour, lang="eng"):
        if answer.get("error"):
            raise OSError("no internet")
        return dict(answer)

    monkeypatch.setattr(updates, "resolve_catalogue_entry", resolve)
    return answer


def _find(tmp_path, **modules):
    return updates.find_updates(_Modules(**modules), str(tmp_path))


def test_newer_file_is_offered_with_its_size(live, tmp_path):
    result = _find(tmp_path, wiki=_zim())
    assert result["items"] == [{"key": "wiki", "name": "Wiki", "size": 500}]
    assert result["total_size"] == 500
    assert result["online"] is True


def test_same_file_from_another_mirror_is_not_an_update(live, tmp_path):
    live["url"] = "https://mirror.kiwix.org/elsewhere/wp_2026-01.zim"
    assert _find(tmp_path, wiki=_zim())["items"] == []


def test_searched_items_are_checked_too_not_only_quick_start(live, tmp_path):
    result = _find(tmp_path, some_discovered_book=_zim(opds_flavour="nopic", lang="fra"))
    assert [i["key"] for i in result["items"]] == ["some_discovered_book"]


def test_manual_installs_are_left_alone(live, tmp_path):
    assert _find(tmp_path, mine={"name": "Mine", "type": "zim"})["items"] == []


def test_offline_is_reported_and_nothing_is_flagged(live, tmp_path):
    live["error"] = True
    result = _find(tmp_path, wiki=_zim())
    assert result["items"] == []
    assert result["online"] is False


def test_old_country_map_is_offered_a_refresh(tmp_path):
    def country(age):
        built = (date.today() - timedelta(days=age)).strftime("%Y%m%d")
        return {"name": "Map: Cyprus", "type": "mbtiles", "source": "protomaps_daily_build",
                "iso": "CY", "build_date": built}

    assert _find(tmp_path, country_cy=country(10))["items"] == []
    old = _find(tmp_path, country_cy=country(updates.MAP_MAX_AGE_DAYS + 1))["items"]
    assert old[0]["key"] == "country_cy" and old[0]["size"] > 0


def test_old_world_map_is_offered_a_refresh_even_if_it_came_as_a_file(tmp_path, monkeypatch):
    world = {"name": "World", "type": "mbtiles", "source_url": "https://old.example/world"}
    monkeypatch.setattr(updates, "_map_age_days", lambda *a: updates.MAP_MAX_AGE_DAYS)
    assert [i["key"] for i in _find(tmp_path, map_world_overview=world)["items"]] == ["map_world_overview"]


def test_helper_update_only_when_the_tested_version_changed(tmp_path):
    key = "assistant_phi4_mini"
    current = LLM_CATALOGUE[key]["revision"]
    base = {"name": "Helper", "type": "llm"}

    assert _find(tmp_path, **{key: {**base, "revision": current}})["items"] == []
    assert _find(tmp_path, **{key: base})["items"] == []  # installed by an older version
    assert _find(tmp_path, **{key: {**base, "revision": "0" * 40}})["items"][0]["key"] == key


def test_checker_keeps_the_last_result_while_offline(live, tmp_path, monkeypatch):
    monkeypatch.setattr(updates.content_list, "refresh", lambda url: False)
    path = str(tmp_path / "updates.json")
    modules = _Modules(wiki=_zim())
    checker = updates.UpdateChecker(modules, str(tmp_path), path)
    assert checker.check()["total_size"] == 500

    live["error"] = True
    offline = checker.check()
    assert offline["online"] is False and offline["total_size"] == 500
    assert updates.UpdateChecker(modules, str(tmp_path), path).last()["total_size"] == 500


def test_removed_and_updated_modules_drop_off_the_list(live, tmp_path, monkeypatch):
    monkeypatch.setattr(updates.content_list, "refresh", lambda url: False)
    modules = _Modules(wiki=_zim(), book=_zim())
    checker = updates.UpdateChecker(modules, str(tmp_path), str(tmp_path / "updates.json"))
    checker.check()

    checker.forget("book")
    assert [i["key"] for i in checker.last()["items"]] == ["wiki"]
    del modules.modules["wiki"]
    assert checker.last()["items"] == []


def test_a_damaged_result_file_is_ignored(tmp_path):
    path = tmp_path / "updates.json"
    path.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert updates.UpdateChecker(_Modules(), str(tmp_path), str(path)).last()["items"] == []
