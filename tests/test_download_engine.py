"""
The download rules, against a real local web server: a partial file is only
continued from the address that made it, every file is checked, and a broken
or incomplete download is never installed.
"""

import hashlib
import shutil
import threading
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import core.downloader as dl
from core.content_list import is_allowed_url

DATA = bytes(range(256)) * 4000  # about 1 MB


class Files:
    def __init__(self):
        self.files, self.requests = {}, []
        self.ignore_range = False
        self.cut_at = None


@pytest.fixture
def server():
    state = Files()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state.requests.append((self.path, self.headers.get("Range")))
            body = state.files.get(self.path)
            if body is None:
                self.send_error(404)
                return
            start = 0
            wanted = self.headers.get("Range")
            if wanted and not state.ignore_range:
                start = int(wanted.split("=")[1].split("-")[0])
                if start >= len(body):
                    self.send_response(416)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            self.wfile.write(body[start:state.cut_at])

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield state
    httpd.shutdown()
    httpd.server_close()


def _download(url, dest, **kwargs):
    outcome = {}

    def done(success, path, error=None):
        outcome.update(success=success, error=error)

    dl.Downloader().download(url, str(dest), None, done, **kwargs)
    return outcome


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _partial(dest, url, data):
    dest.with_name(dest.name + ".part").write_bytes(data)
    dest.with_name(dest.name + ".part.url").write_text(url, encoding="utf-8")


def _leftovers(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir())


def test_plain_download_leaves_only_the_file(server, tmp_path):
    server.files["/a.zim"] = DATA
    assert _download(server.url + "/a.zim", tmp_path / "a.zim", checksum=_sha(DATA))["success"]
    assert (tmp_path / "a.zim").read_bytes() == DATA
    assert _leftovers(tmp_path) == ["a.zim"]


def test_partial_file_resumes_from_the_same_address(server, tmp_path):
    server.files["/a.zim"] = DATA
    dest = tmp_path / "a.zim"
    _partial(dest, server.url + "/a.zim", DATA[:1000])
    assert _download(server.url + "/a.zim", dest, checksum=_sha(DATA))["success"]
    assert server.requests[-1] == ("/a.zim", "bytes=1000-")


@pytest.mark.parametrize("recorded", ["older address", None])
def test_partial_file_from_elsewhere_is_never_mixed_in(server, tmp_path, recorded):
    server.files["/new.zim"] = DATA
    dest = tmp_path / "a.zim"
    _partial(dest, recorded or "", b"OLD" * 500)
    if recorded is None:
        dest.with_name("a.zim.part.url").unlink()
    assert _download(server.url + "/new.zim", dest)["success"]
    assert dest.read_bytes() == DATA
    assert server.requests[-1] == ("/new.zim", None)


def test_server_that_ignores_range_restarts_cleanly(server, tmp_path):
    server.files["/a.zim"] = DATA
    server.ignore_range = True
    dest = tmp_path / "a.zim"
    _partial(dest, server.url + "/a.zim", DATA[:1000])
    assert _download(server.url + "/a.zim", dest)["success"]
    assert dest.read_bytes() == DATA


def test_partial_file_longer_than_the_source_restarts(server, tmp_path):
    server.files["/a.zim"] = DATA
    dest = tmp_path / "a.zim"
    _partial(dest, server.url + "/a.zim", DATA + b"extra")
    assert _download(server.url + "/a.zim", dest)["success"]
    assert dest.read_bytes() == DATA


def test_wrong_checksum_is_rejected_and_thrown_away(server, tmp_path):
    server.files["/a.zim"] = DATA
    result = _download(server.url + "/a.zim", tmp_path / "a.zim", checksum=_sha(b"other"))
    assert not result["success"] and "checksum" in result["error"]
    assert _leftovers(tmp_path) == []


def test_wrong_size_is_rejected_when_there_is_no_checksum(server, tmp_path):
    server.files["/a.zim"] = DATA
    assert not _download(server.url + "/a.zim", tmp_path / "a.zim", expected_size=10)["success"]
    assert _leftovers(tmp_path) == []


def test_interrupted_download_is_not_accepted_and_can_continue(server, tmp_path):
    server.files["/a.zim"] = DATA
    server.cut_at = 5000
    dest = tmp_path / "a.zim"
    assert not _download(server.url + "/a.zim", dest)["success"]
    assert not dest.exists()

    server.cut_at = None
    assert _download(server.url + "/a.zim", dest, checksum=_sha(DATA))["success"]


def test_missing_file_reports_a_plain_message(server, tmp_path):
    result = _download(server.url + "/nothing.zim", tmp_path / "a.zim")
    assert not result["success"] and result["error"]


def test_full_disk_is_noticed_before_downloading(server, tmp_path, monkeypatch):
    server.files["/a.zim"] = DATA
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(100, 90, 10))
    result = _download(server.url + "/a.zim", tmp_path / "a.zim")
    assert not result["success"] and "disk" in result["error"].lower()
    assert not (tmp_path / "a.zim.part").exists()


def test_git_blob_checksum(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"hello\n")
    # The id "git hash-object" gives this content.
    assert dl.verify_checksum(str(path), "gitsha1:ce013625030ba8dba906f756967f9e9ca394464a")
    assert not dl.verify_checksum(str(path), "gitsha1:" + "0" * 40)


class _Reply:
    def __init__(self, text="", data=None):
        self.text, self.data = text, data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_kiwix_checksum_is_read_from_the_sidecar(monkeypatch):
    seen = []
    monkeypatch.setattr(dl.requests, "get",
                        lambda url, **kw: seen.append(url) or _Reply("A" * 64 + "  wp.zim\n"))
    assert dl.fetch_kiwix_checksum("https://download.kiwix.org/zim/wp.zim") == "sha256:" + "a" * 64
    assert seen == ["https://download.kiwix.org/zim/wp.zim.sha256"]
    assert dl.fetch_kiwix_checksum("https://example.org/wp.zim") is None


def test_model_files_get_checksums_from_the_pinned_revision(monkeypatch):
    key = "assistant_phi4_mini"
    files, _ = dl.llm_download_plan(key)
    revision = dl.LLM_CATALOGUE[key]["revision"]
    assert all(revision in f["url"] for f in files)

    tree = [{"path": "x/" + f["dest"].replace("\\", "/").rsplit("/", 1)[1], "size": 1, "oid": "c" * 40}
            for f in files]
    tree[0]["lfs"] = {"oid": "d" * 64, "size": 9}
    monkeypatch.setattr(dl.requests, "get", lambda url, **kw: _Reply(data=tree))
    checked = dl.add_llm_checksums(files, key)
    assert checked[0]["checksum"] == "sha256:" + "d" * 64
    assert checked[1]["checksum"] == "gitsha1:" + "c" * 40

    monkeypatch.setattr(dl.requests, "get", lambda url, **kw: _Reply(data=tree[1:]))
    with pytest.raises(dl.CatalogueError):
        dl.add_llm_checksums(dl.llm_download_plan(key)[0], key)


def test_a_retried_model_download_keeps_the_good_files(server, tmp_path):
    server.files["/one"], server.files["/two"] = b"one" * 100, b"two" * 100
    (tmp_path / "one").write_bytes(b"one" * 100)
    files = [{"url": server.url + n, "dest": str(tmp_path / n[1:]), "checksum": _sha(server.files[n])}
             for n in ("/one", "/two")]
    outcome = {}
    dl.Downloader().download_set(files, str(tmp_path), None,
                                 lambda ok, path, error=None: outcome.update(ok=ok))
    assert outcome["ok"]
    assert [path for path, _ in server.requests] == ["/two"]


def test_only_duplicate_downloads_are_cleaned_up(tmp_path):
    modules, downloads = tmp_path / "modules", tmp_path / "downloads"
    (modules / "wiki" / "content").mkdir(parents=True)
    downloads.mkdir()
    (modules / "wiki" / "content" / "wiki.zim").write_bytes(b"x" * 10)
    (downloads / "wiki.zim").write_bytes(b"x" * 10)
    (downloads / "newer.zim").write_bytes(b"y" * 10)     # not installed
    (downloads / "wiki.zim.part").write_bytes(b"z" * 3)  # still downloading
    assert dl.remove_duplicate_downloads(str(modules), str(downloads)) == 10
    assert sorted(p.name for p in downloads.iterdir()) == ["newer.zim", "wiki.zim.part"]


@pytest.mark.parametrize("url,allowed", [
    ("https://download.kiwix.org/zim/a.zim", True),
    ("https://lb.download.kiwix.org/zim/a.zim", True),
    ("https://huggingface.co/x", True),
    ("http://download.kiwix.org/zim/a.zim", False),
    ("https://kiwix.org.example.com/a.zim", False),
    ("https://evilkiwix.org/a.zim", False),
    ("https://user@example.com/https://download.kiwix.org/", False),
    ("file:///C:/Windows/win.ini", False),
    ("", False),
])
def test_only_approved_download_sites(url, allowed):
    assert is_allowed_url(url) is allowed
