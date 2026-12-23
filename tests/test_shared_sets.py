"""Sets of material made in the teacher corner, and search across everything."""

import io
import json

import pytest
from werkzeug.datastructures import FileStorage

from core.library_search import module_shelf, search_articles, search_library
from core.retrieval import retrieve
from core.shared_sets import SharedSets
from test_pdf_reader import _make_pdf


def _upload(name, data=b"data"):
    return FileStorage(stream=io.BytesIO(data), filename=name)


@pytest.fixture
def shared(tmp_path):
    return SharedSets(str(tmp_path / "sets"))


def test_create_add_and_remove(shared):
    set_id = shared.create("  Volcanoes  ", "Week 3")
    item = shared.add_file(set_id, _upload("Photo of Etna.JPG"))
    assert item["kind"] == "image" and item["title"] == "Photo of Etna"
    shared.add_article(set_id, "wiki", "Volcano", "Volcano")

    data = shared.get(set_id)
    assert data["title"] == "Volcanoes" and len(data["items"]) == 2
    path = shared.file_path(set_id, item["file"])
    assert path and shared.remove_item(set_id, item["id"])
    assert shared.file_path(set_id, item["file"]) is None
    assert shared.delete(set_id) and shared.list() == []


@pytest.mark.parametrize("name", ["page.html", "drawing.svg", "run.exe", "noextension", "x.js"])
def test_files_a_browser_would_run_are_refused(shared, name):
    set_id = shared.create("S")
    with pytest.raises(ValueError):
        shared.add_file(set_id, _upload(name))


def test_the_uploaded_name_is_never_used_as_a_path(shared):
    set_id = shared.create("S")
    item = shared.add_file(set_id, _upload("..\\..\\..\\evil.pdf"))
    assert item["title"] == "evil" and item["file"] != "evil.pdf"
    assert shared.file_path(set_id, item["file"]).startswith(shared.base_dir)


@pytest.mark.parametrize("set_id", ["..", "../..", "abc", "", None])
def test_odd_set_ids_find_nothing(shared, set_id):
    assert shared.get(set_id) is None
    assert shared.delete(set_id) is False


def test_a_tampered_set_file_cannot_point_outside(shared, tmp_path):
    set_id = shared.create("S")
    path = tmp_path / "sets" / set_id / "set.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"] = [{"id": "1", "type": "file", "file": "..\\..\\secret.txt", "title": "x"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert shared.get(set_id)["items"] == []
    assert shared.file_path(set_id, "..\\..\\secret.txt") is None


def test_a_set_needs_a_name(shared):
    with pytest.raises(ValueError):
        shared.create("   ")


# ── Search over everything ───────────────────────────────────────────────────

def test_one_search_covers_sets_books_documents_and_maps(hub):
    hub.add_module("wikipedia_en_simple", "zim", name="Wiki")
    hub.add_module("handbook", "pdf", name="Handbook")
    hub.add_module("country_cy", "mbtiles", name="Map: Volcano Island")
    set_id = hub.shared.create("Volcano week")
    hub.shared.add_file(set_id, _upload("notes.pdf", _make_pdf(["The volcano erupted today"])))

    groups = search_library("volcano", hub.modules, hub.shared)

    assert groups[0]["shelf"] == "shared"
    assert [g["source"] for g in groups[1:]] == ["Wiki", "Handbook", "Map: Volcano Island"]
    urls = [r["url"] for g in groups for r in g["results"]]
    assert f"/set/{set_id}" in urls
    assert "/content/wikipedia_en_simple/Volcano" in urls
    assert "/pdf/handbook#page=2" in urls
    assert any(u.endswith(".pdf#page=1") for u in urls)
    assert search_library("zzzz", hub.modules, hub.shared) == []
    assert search_library("   ", hub.modules, hub.shared) == []


def test_article_search_only_returns_library_articles(hub):
    hub.add_module("wiki", "zim", name="Wiki")
    hub.add_module("handbook", "pdf")
    found = search_articles("river", hub.modules)
    assert [(r["module"], r["path"]) for r in found] == [("wiki", "River")]


def test_each_kind_of_module_has_a_tile():
    assert module_shelf("x", {"type": "mbtiles"}) == "maps"
    assert module_shelf("x", {"type": "llm"}) == "helper"
    assert module_shelf("x", {"type": "pdf"}) == "files"
    assert module_shelf("x", {"type": "zim", "shelf": "travel"}) == "travel"
    assert module_shelf("medlineplus", {"type": "zim"}) == "health"
    assert module_shelf("phet_fr", {"type": "zim"}) == "science"
    assert module_shelf("mine", {"type": "zim", "source_url": "https://x/wikibooks_en.zim"}) == "books"
    assert module_shelf("mine", {"type": "zim"}) == "lookup"


def test_the_helper_reads_local_documents_first(hub):
    hub.add_module("wiki", "zim", name="Wiki")
    hub.add_module("handbook", "pdf", name="Handbook")
    context = retrieve("What is the volcano safety drill?", hub.modules, hub.modules.list_modules())
    assert context[0]["module_name"] == "Handbook"
    assert "safety drill" in context[0]["snippet"]
    assert any(c["module_name"] == "Wiki" for c in context)
    assert retrieve("hello there", hub.modules, hub.modules.list_modules()) == []


def test_a_set_can_be_read_while_it_is_being_changed(shared):
    from concurrent.futures import ThreadPoolExecutor

    set_id = shared.create("Busy")
    missing = []

    def both(i):
        if i % 4 == 0:
            shared.add_article(set_id, "wiki", f"p{i}", "t")
        elif shared.get(set_id) is None:
            missing.append(i)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(both, range(1200)))
    assert missing == []
    assert len(shared.get(set_id)["items"]) == 300
