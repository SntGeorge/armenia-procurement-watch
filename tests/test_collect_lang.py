"""``collect --lang hy|ru``: the same tids, another language, its own store, only tids that are HTTP 200 in English."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from apw import collect as C


class Handler(BaseHTTPRequestHandler):
    paths: list[str] = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Handler.paths.append(self.path)
        body = f"<html>{self.path}</html>".encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def server():
    Handler.paths = []
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/en/public/tid/{{tid}}/"
    srv.shutdown()


def english_index(path, rows):
    path.mkdir(parents=True, exist_ok=True)
    (path / "_index.jsonl").write_text("".join(json.dumps({"tid": t, "status": s}) + "\n" for t, s in rows), encoding="utf-8")


def test_lang_url_replaces_only_the_language_part():
    assert C.lang_url_template("hy") == "https://eauction.armeps.am/hy/public/tender_details/by_title/1/tid/{tid}/"
    assert C.lang_url_template("ru").startswith("https://eauction.armeps.am/ru/")
    with pytest.raises(ValueError):
        C.lang_url_template("fr")


def test_only_english_200_tids_recent_first_and_range_narrows(tmp_path):
    english_index(tmp_path, [(5, 200), (6, 404), (33001, 200), (40000, 200), (7, 500), (41000, 404)])
    assert C.english_200_tids(tmp_path) == [33001, 40000, 5]
    assert C.english_200_tids(tmp_path, 6, 33001) == [33001]
    assert C.english_200_tids(tmp_path / "missing") == []


def test_main_lang_requests_only_200_tids_into_its_own_store_and_resumes(server, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "MIN_DELAY", 0)
    en, out = tmp_path / "raw", tmp_path / "raw-hy"
    english_index(en, [(1, 200), (2, 404), (3, 200), (4, 404), (5, 200)])
    args = ["--lang", "hy", "--index-from", str(en), "--out", str(out), "--url-template", server, "--delay", "0", "--workers", "1"]
    assert C.main(args) == 0
    assert sorted(Handler.paths) == ["/hy/public/tid/1/", "/hy/public/tid/3/", "/hy/public/tid/5/"]   # no 404 numbers, /hy/ not /en/
    assert sorted(p.name for p in out.glob("*.html.gz")) == ["1.html.gz", "3.html.gz", "5.html.gz"]
    assert not list(en.glob("*.html.gz"))   # the English store is untouched
    assert json.loads((out / "_run.json").read_text())["mode"] == "lang-hy"
    Handler.paths.clear()
    assert C.main(args) == 0
    assert Handler.paths == []   # resume: everything is in the index


def test_main_lang_default_store_and_guards(server, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "MIN_DELAY", 0)
    en = tmp_path / "raw"
    english_index(en, [(1, 200)])
    for bad in (["--lang", "hy", "--update"], ["--lang", "ru", "--full"], ["--lang", "ru", "--probe", "1"]):
        with pytest.raises(SystemExit):
            C.main(bad + ["--en-raw", str(en)])
    with pytest.raises(SystemExit):   # the language store must not be the English one
        C.main(["--lang", "ru", "--en-raw", str(en), "--out", str(en), "--url-template", server])
    with pytest.raises(SystemExit):   # nothing to do: no English 200 pages in the range
        C.main(["--lang", "ru", "--en-raw", str(en), "--start", "10", "--end", "20", "--out", str(tmp_path / "x"), "--url-template", server])
    assert "collect the English pages first" in capsys.readouterr().err
    assert Handler.paths == []


def test_lang_uses_the_same_pace_floor_as_the_main_crawl(tmp_path, capsys):
    english_index(tmp_path / "raw", [(1, 200)])
    with pytest.raises(SystemExit):
        C.main(["--lang", "hy", "--en-raw", str(tmp_path / "raw"), "--delay", "1.0"])   # polite rule: >= 1.5 s


def test_tids_file_narrows_to_listed_english_200_tids(server, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MIN_DELAY", 0)
    en = tmp_path / "raw"
    english_index(en, [(1, 200), (2, 404), (3, 200), (5, 200)])
    f = tmp_path / "tids.txt"; f.write_text("3\n2\n9\n")   # 2 is a 404 in English, 9 is unknown: neither is requested
    assert C.main(["--lang", "ru", "--en-raw", str(en), "--out", str(tmp_path / "o"), "--tids-file", str(f), "--url-template", server, "--delay", "0", "--workers", "1"]) == 0
    assert Handler.paths == ["/ru/public/tid/3/"]
