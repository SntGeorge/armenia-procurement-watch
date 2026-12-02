from __future__ import annotations

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from apw import collect as C


class Handler(BaseHTTPRequestHandler):
    calls: dict[int, int] = {}
    seen_ua: list[str] = []

    def log_message(self, *a):  # silence
        pass

    def do_GET(self):
        tid = int(self.path.rstrip("/").split("/")[-1])
        Handler.calls[tid] = Handler.calls.get(tid, 0) + 1
        Handler.seen_ua.append(self.headers.get("User-Agent", ""))
        if tid == 2:
            self.send_response(404); self.end_headers(); return
        if tid == 3 and not self.path.startswith('/archive'):
            self.send_response(302); self.send_header("Location", "/archive/tid/3/"); self.end_headers(); return
        if tid == 4 and Handler.calls[tid] < 3:  # fails twice, then works
            self.send_response(503); self.end_headers(); return
        if tid == 6:
            self.send_response(403); self.end_headers(); return
        if tid >= 100:  # always broken
            self.send_response(500); self.end_headers(); return
        body = f"<html>tender {tid}</html>".encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def server():
    Handler.calls, Handler.seen_ua = {}, []
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/tid/{{tid}}/"
    srv.shutdown()


def run(template, start, end, out, **kw):
    sleeps: list[float] = []
    res = C.collect(start, end, out, url_template=template, delay=0, backoff=1, sleep=sleeps.append, log=lambda *_: None, **kw)
    return res, sleeps


def test_saves_200_records_404_follows_redirect_and_retries_5xx(server, tmp_path):
    res, sleeps = run(server, 1, 5, tmp_path)
    assert res["ok"] == 4 and res["not_found"] == 1 and res["failed"] == 0
    assert gzip.decompress((tmp_path / "1.html.gz").read_bytes()) == b"<html>tender 1</html>"
    assert not (tmp_path / "2.html.gz").exists()
    index = {r["tid"]: r for r in map(json.loads, (tmp_path / "_index.jsonl").read_text().splitlines())}
    assert index[2]["status"] == 404 and index[3]["status"] == 200
    assert index[3]["url"].endswith("/archive/tid/3/")  # final url after redirect is kept
    assert Handler.calls[4] == 3 and 1 in sleeps and 2 in sleeps  # two retries, exponential backoff 1s, 2s
    assert Handler.calls[2] == 1  # 404 is not retried
    assert all(ua.startswith("armenia-procurement-watch/") and "github.com" in ua for ua in Handler.seen_ua)
    assert json.loads((tmp_path / "_state.json").read_text())["last_tid"] == 5


def test_resume_skips_already_processed_tids(server, tmp_path):
    run(server, 1, 3, tmp_path)
    before = dict(Handler.calls)
    res, _ = run(server, 1, 5, tmp_path)
    assert res["skipped"] == 3 and res["ok"] == 2
    assert Handler.calls[1] == before[1]


def test_stops_immediately_on_403(server, tmp_path):
    with pytest.raises(C.StopCollecting, match="403"):
        run(server, 5, 8, tmp_path)
    assert (tmp_path / "5.html.gz").exists() and not (tmp_path / "7.html.gz").exists()


def test_stops_after_repeated_failures_and_does_not_record_them(server, tmp_path):
    with pytest.raises(C.StopCollecting, match="in a row"):
        run(server, 100, 110, tmp_path)
    assert C.load_index(tmp_path) == {}  # failed tids stay retryable
    assert Handler.calls[100] == C.MAX_RETRIES + 1


def test_cli_refuses_impolite_delay():
    with pytest.raises(SystemExit):
        C.main(["--start", "1", "--end", "2", "--delay", "0.5"])
