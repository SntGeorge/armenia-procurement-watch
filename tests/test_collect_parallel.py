from __future__ import annotations

import gzip
import json
import shutil
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from apw import collect as C

PILOT = Path(__file__).parent / "fixtures" / "pilot"


# ---------------------------------------------------------------- rate limiter and throttle


class FakeTime:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_limiter_spaces_request_starts_by_the_interval():
    ft = FakeTime()
    lim = C.RateLimiter(1.5, clock=ft.clock, sleep=ft.sleep)
    starts = []
    for _ in range(4):
        lim.acquire()
        starts.append(ft.t)
    assert starts == [0.0, 1.5, 3.0, 4.5]


def test_limiter_counts_from_request_start_not_from_its_end():
    """A request that itself took 1 s only needs 0.5 s more of waiting (interval 1.5)."""
    ft = FakeTime()
    lim = C.RateLimiter(1.5, clock=ft.clock, sleep=ft.sleep)
    lim.acquire()
    ft.t += 1.0  # the response took 1 s
    lim.acquire()
    assert ft.sleeps == [0.5]


def test_limiter_is_shared_between_threads():
    lim = C.RateLimiter(0.05)
    starts: list[float] = []
    lock = threading.Lock()

    def work():
        for _ in range(4):
            lim.acquire()
            with lock:
                starts.append(time.monotonic())

    ts = [threading.Thread(target=work) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    starts.sort()
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(starts) == 8 and min(gaps) >= 0.04  # 8 starts in total, never closer than ~the interval


def test_autothrottle_backs_off_on_errors_and_returns_to_base_after_20_good():
    lim = C.RateLimiter(1.5)
    th = C.AutoThrottle(lim, base=1.5, max_interval=10.0, log=lambda *_: None)
    th.record(False, 0.1)
    assert lim.interval == 3.0
    for _ in range(5):
        th.record(False, 0.1)
    assert lim.interval == 10.0  # capped
    for _ in range(C.AutoThrottle.GOOD_STREAK - 1):
        th.record(True, 0.1)
    assert lim.interval == 10.0  # not yet
    th.record(True, 0.1)
    assert C.AutoThrottle.GOOD_STREAK == 20 and lim.interval == 1.5  # straight back to base, never faster


def test_autothrottle_ignores_slow_but_successful_responses():
    lim = C.RateLimiter(2.0)
    th = C.AutoThrottle(lim, base=2.0, log=lambda *_: None)
    for _ in range(50):
        th.record(True, 60.0)  # very slow, but no error: the interval must stay at the base
    assert lim.interval == 2.0
    th.record(False, 0.1)
    assert lim.interval == 4.0  # errors still slow us down


def test_stats_separate_server_latency_from_our_wait():
    st = C.Stats()
    for lat, wt in ((4.0, 0.5), (8.0, 1.5), (12.0, 1.0)):
        st.request(lat, wt)
        st.page(2048)
    st.retry()
    line = st.report_and_reset(1.5, 2)
    assert "timeouts 0 (0.0%)" in line and "server latency avg 8.0s" in line and "our wait avg 1.0s" in line and "slow(>10s) 1" in line
    assert "retries 1" in line and "interval now 1.5s" in line and "workers 2" in line
    assert st.report_and_reset(1.5, 2).startswith("progress: 0 tids")  # window was reset


# ---------------------------------------------------------------- two workers against a local server


class Handler(BaseHTTPRequestHandler):
    pages: dict[int, bytes] = {}
    hits: dict[int, int] = {}
    active = 0
    max_active = 0
    lock = threading.Lock()
    forbidden_from: int | None = None
    latency = 0.0

    def log_message(self, *a):
        pass

    def do_GET(self):
        tid = int(self.path.rstrip("/").split("/")[-1])
        cls = Handler
        cls.hits[tid] = cls.hits.get(tid, 0) + 1
        with cls.lock:
            cls.active += 1
            cls.max_active = max(cls.max_active, cls.active)
        try:
            time.sleep(cls.latency)
            if cls.forbidden_from is not None and tid >= cls.forbidden_from:
                self.send_response(403); self.end_headers(); return
            body = cls.pages.get(tid)
            if body is None:
                self.send_response(404); self.end_headers(); return
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
        finally:
            with cls.lock:
                cls.active -= 1


@pytest.fixture()
def server():
    Handler.pages, Handler.active, Handler.max_active, Handler.hits = {}, 0, 0, {}
    Handler.forbidden_from, Handler.latency = None, 0.0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/tid/{{tid}}/"
    srv.shutdown()


def kw(template, **extra):
    return dict(url_template=template, delay=0, backoff=0.01, sleep=lambda s: time.sleep(min(s, 0.01)), log=lambda *_: None, **extra)


def test_two_workers_overlap_requests_and_store_every_page_once(server, tmp_path):
    Handler.pages = {t: f"<html>{t}</html>".encode() for t in range(1, 13)}
    Handler.latency = 0.05
    res = C.collect(1, 12, tmp_path, workers=2, **kw(server))
    assert res["ok"] == 12 and res["failed"] == 0
    assert Handler.max_active == 2  # both connections were in use at the same time
    index = [json.loads(l) for l in (tmp_path / "_index.jsonl").read_text().splitlines()]
    assert sorted(r["tid"] for r in index) == list(range(1, 13))  # no tid twice, none missing
    assert all(gzip.decompress((tmp_path / f"{t}.html.gz").read_bytes()) == f"<html>{t}</html>".encode() for t in range(1, 13))
    assert not list(tmp_path.glob("*.tmp"))


def test_403_stops_all_workers(server, tmp_path):
    Handler.pages = {t: b"<html></html>" for t in range(1, 200)}
    Handler.forbidden_from = 6
    with pytest.raises(C.StopCollecting, match="403"):
        C.collect(1, 199, tmp_path, workers=2, **kw(server))
    assert Handler.max_active <= 2
    assert len(C.load_index(tmp_path)) < 20  # it stopped early, it did not walk through all 199 tids


def test_cli_worker_and_delay_limits():
    with pytest.raises(SystemExit):
        C.main(["--start", "1", "--end", "2", "--workers", "9"])
    with pytest.raises(SystemExit):
        C.main(["--start", "1", "--end", "2", "--delay", "1.0"])
    with pytest.raises(SystemExit):
        C.main([])  # needs --start/--end or --update


# ---------------------------------------------------------------- update mode


def test_update_finds_new_tids_and_rechecks_only_tenders_that_can_change(server, tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    # tid 1: End bid (can change); tid 2: Failed (final); tid 3: Award with an old auction (settled)
    for tid, src in ((1, "48961"), (2, "48484"), (3, "48230")):
        shutil.copy(PILOT / f"{src}.html.gz", raw / f"{tid}.html.gz")
    (raw / "_index.jsonl").write_text("\n".join(
        json.dumps({"tid": t, "status": 200, "url": "u", "bytes": 1, "fetched_at": "t"}) for t in (1, 2, 3)) + "\n", encoding="utf-8")
    final_page = gzip.decompress((PILOT / "48484.html.gz").read_bytes())  # a real page with final status Failed
    Handler.pages = {1: b"<html>tid 1 changed</html>", 4: final_page, 5: final_page}

    now = datetime(2027, 6, 1)  # long after every auction date in the fixtures
    res = C.update(raw, now=now, rotation=0, **kw(server, workers=2))
    assert res["new_pages"] == 2 and res["rechecked"] == 1
    assert gzip.decompress((raw / "1.html.gz").read_bytes()) == b"<html>tid 1 changed</html>"
    assert (raw / "4.html.gz").exists() and (raw / "5.html.gz").exists()
    assert Handler.hits.get(2, 0) == 0 and Handler.hits.get(3, 0) == 0  # final / settled tenders were not fetched again
    idx = C.load_index(raw)
    assert idx[4]["status"] == 200 and 6 in idx  # the search for new tids ended on 404s


def _index(raw, rows):
    (raw / "_index.jsonl").write_text("\n".join(json.dumps({"url": "u", "bytes": 1, **r}) for r in rows) + "\n", encoding="utf-8")


def test_update_rechecks_404_tail_after_last_page(server, tmp_path):
    raw = tmp_path
    final_page = gzip.decompress((PILOT / "48484.html.gz").read_bytes())
    rows = [{"tid": t, "status": 200, "fetched_at": "t"} for t in range(1, 101)] + \
           [{"tid": t, "status": 404, "fetched_at": "t"} for t in range(101, 151)]
    _index(raw, rows)
    for t in range(1, 101):
        shutil.copy(PILOT / "48484.html.gz", raw / f"{t}.html.gz")
    Handler.pages = {120: final_page}  # the site now serves a tender inside the old 404 tail
    res = C.update(raw, now=datetime(2027, 6, 1), rotation=0, **kw(server, workers=2))
    assert res["new_pages"] == 1 and (raw / "120.html.gz").exists()
    assert C.load_index(raw)[120]["status"] == 200


def test_rotation_rechecks_oldest_final_tenders_first(server, tmp_path):
    raw = tmp_path
    final_page = gzip.decompress((PILOT / "48484.html.gz").read_bytes())
    _index(raw, [{"tid": t, "status": 200, "fetched_at": f"2026-12-0{t}"} for t in (1, 2, 3, 4)])
    for t in (1, 2, 3, 4):
        shutil.copy(PILOT / "48484.html.gz", raw / f"{t}.html.gz")
    Handler.pages = {t: final_page for t in range(1, 10)}
    res = C.update(raw, now=datetime(2027, 6, 1), rotation=2, **kw(server, workers=1))
    assert res["rotated"] == 2 and res["rechecked"] == 0
    assert Handler.hits.get(1) and Handler.hits.get(2) and not Handler.hits.get(3) and not Handler.hits.get(4)
    # next run continues the circle: 1 and 2 are fresh now, so 3 and 4 are the oldest
    Handler.hits.clear()
    C.update(raw, now=datetime(2027, 6, 1), rotation=2, **kw(server, workers=1))
    assert Handler.hits.get(3) and Handler.hits.get(4) and not Handler.hits.get(1)


def test_collect_config(tmp_path):
    assert C.load_collect_config(tmp_path / "none.json")["rotation_final_tids"] == 300
    (tmp_path / "c.json").write_text('{"rotation_final_tids": 50}')
    assert C.load_collect_config(tmp_path / "c.json")["rotation_final_tids"] == 50
    (tmp_path / "c.json").write_text('{"bogus": 1}')
    with pytest.raises(ValueError):
        C.load_collect_config(tmp_path / "c.json")


def test_recent_award_is_rechecked_for_a_while(tmp_path):
    raw = tmp_path
    shutil.copy(PILOT / "48230.html.gz", raw / "3.html.gz")
    (raw / "_index.jsonl").write_text(json.dumps({"tid": 3, "status": 200, "url": "u", "bytes": 1, "fetched_at": "t"}) + "\n")
    from apw.parse import parse_file

    auction = parse_file(raw / "3.html.gz").tender.auction_time
    assert C.tids_to_recheck(raw, now=auction) == [3]  # on the auction day: re-check
    assert C.tids_to_recheck(raw, now=datetime(auction.year + 1, 1, 1)) == []  # a year later: settled


def test_update_on_empty_index_refuses(tmp_path):
    with pytest.raises(C.StopCollecting, match="empty index"):
        C.update(tmp_path)


def test_exit_codes_distinguish_fatal_from_transient(server, tmp_path, capsys):
    Handler.pages = {t: b"<html></html>" for t in range(1, 50)}
    Handler.forbidden_from = 3
    rc = C.main(["--start", "1", "--end", "20", "--out", str(tmp_path / "a"), "--url-template", server, "--delay", "1.5", "--workers", "1"])
    assert rc == C.EXIT_FATAL and "asked us to stop" in capsys.readouterr().out


def test_probe_reports_and_saves_nothing(server, tmp_path, monkeypatch):
    monkeypatch.setattr(C.time, "sleep", lambda s: None)
    Handler.pages = {7: b"<html></html>"}
    lines: list[str] = []
    assert C.probe([7, 8], server, delay=0, log=lines.append) == 1
    assert any("tid 7: HTTP 200" in l for l in lines) and any("tid 8: HTTP 404" in l for l in lines)
    assert C.main(["--probe", "8", "--url-template", server]) == C.EXIT_PROBE_FAILED


# ---------------------------------------------------------------- time budget and full-history plan


def test_deadline_stops_cleanly_and_keeps_progress(server, tmp_path):
    Handler.pages = {t: b"<html></html>" for t in range(1, 60)}
    Handler.latency = 0.02
    res = C.collect(1, 59, tmp_path, workers=2, deadline=time.monotonic() + 0.3, **{**kw(server), "delay": 0.02})
    assert res["budget_reached"] == 1 and 0 < res["ok"] < 59
    done = set(C.load_index(tmp_path))
    res2 = C.collect(1, 59, tmp_path, workers=2, **kw(server))  # the next run continues, nothing is fetched twice
    assert res2["skipped"] == len(done) and res2["budget_reached"] == 0
    assert len(C.load_index(tmp_path)) == 59


def test_full_plan_runs_segments_in_order_and_gates_the_unverified_one(server, tmp_path):
    Handler.pages = {t: b"<html></html>" for t in list(range(1, 6)) + list(range(20, 26)) + [10]}
    segs = [(1, 5, False), (20, 25, False), (6, 19, True)]
    r = C.run_full(tmp_path, segments=segs, known=[10], **kw(server))
    assert r["finished"] and r["skipped_segments"] == [] and r["counters"]["ok"] == 5 + 6 + 1
    order = [row["tid"] for row in map(json.loads, (tmp_path / "_index.jsonl").read_text().splitlines())]
    assert max(order[:11]) <= 25 and set(order[11:]) == set(range(6, 20))  # gated segment came last
    again = C.run_full(tmp_path, segments=segs, known=[10], **kw(server))
    assert again["finished"] and again["counters"]["fetched"] == 0  # nothing left to do


def test_gated_segment_is_skipped_when_probe_fails(server, tmp_path):
    Handler.pages = {t: b"<html></html>" for t in range(1, 4)}
    r = C.run_full(tmp_path, segments=[(1, 3, False), (50, 60, True)], known=[55], **kw(server))
    assert r["finished"] and r["skipped_segments"] == ["50-60"] and r["counters"]["ok"] == 3
    assert not any(t >= 50 for t in C.load_index(tmp_path))


def test_cli_writes_run_summary(server, tmp_path):
    Handler.pages = {t: b"<html></html>" for t in range(1, 4)}
    rc = C.main(["--start", "1", "--end", "3", "--out", str(tmp_path), "--url-template", server, "--workers", "1", "--budget-minutes", "5"])
    summary = json.loads((tmp_path / "_run.json").read_text())
    assert rc == 0 and summary["finished"] is True and summary["counters"]["ok"] == 3


def test_progress_line_is_logged_every_100_pages(server, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "PROGRESS_EVERY", 10)
    Handler.pages = {t: b"<html></html>" for t in range(1, 26)}
    lines = []
    C.collect(1, 25, tmp_path, workers=2, **{**kw(server), "delay": 0.01, "log": lines.append})
    progress = [x for x in lines if x.startswith("progress:")]
    assert len(progress) == 2 and "server latency" in progress[0] and "our wait" in progress[0]


def test_timeouts_are_counted_and_request_timeout_is_40s():
    assert C.REQUEST_TIMEOUT == 40.0 and C.PROGRESS_EVERY == 50
    import socket
    import urllib.error
    assert C._is_timeout(socket.timeout("timed out")) and C._is_timeout(urllib.error.URLError(socket.timeout("timed out")))
    assert not C._is_timeout(ConnectionResetError("reset"))
    st = C.Stats()
    st.request(40.0, 0.1, timed_out=True)
    st.request(2.0, 0.1)
    assert "timeouts 1 (50.0%)" in st.report_and_reset(1.5, 2)


# ---------------------------------------------------------------- governor: slow site -> 1 worker, 3 s


def _governor(workers=2, base=1.5, clock=None):
    lim = C.RateLimiter(base)
    th = C.AutoThrottle(lim, base=base, log=lambda *_: None)
    gate = C.Gate(workers)
    kw = {"clock": clock} if clock else {}
    return C.Governor(lim, th, gate, base=base, workers=workers, log=lambda *_: None, **kw), lim, th, gate


def test_governor_goes_slow_on_p90_over_10s_and_back_under_7s():
    g, lim, th, gate = _governor()
    for _ in range(49):
        g.record(12.0)
    assert g.mode == "normal" and gate.limit == 2  # needs the full window of 50
    g.record(12.0)
    assert g.mode == "slow" and gate.limit == 1 and lim.interval == 3.0 and th.base == 3.0
    for _ in range(50):
        g.record(8.5)
    assert g.mode == "slow"  # p90 8.5 s is between the thresholds (7 and 10): keep
    for _ in range(50):
        g.record(6.5)  # a daytime portal answering in about 6 s is fast enough
    assert g.mode == "normal" and gate.limit == 2 and lim.interval == 1.5 and th.base == 1.5


def test_governor_tries_normal_after_15_minutes_in_slow_and_returns_to_slow_by_itself():
    now = [1000.0]
    g, lim, th, gate = _governor(clock=lambda: now[0])
    for _ in range(50):
        g.record(12.0)
    assert g.mode == "slow"
    now[0] += 14 * 60
    g.record(9.0)
    assert g.mode == "slow"  # not yet 15 minutes, and p90 is not low enough to leave
    now[0] += 61
    g.record(9.0)
    assert g.mode == "normal" and gate.limit == 2 and lim.interval == 1.5 and th.base == 1.5
    for _ in range(49):
        g.record(12.0)
    assert g.mode == "normal"  # the new window is not full yet
    g.record(12.0)
    assert g.mode == "slow" and gate.limit == 1 and lim.interval == 3.0
    now[0] += 5 * 60
    g.record(12.0)
    assert g.mode == "slow"  # the 15 minutes start again from the last switch to slow


def test_governor_p90_ignores_a_few_outliers():
    g, lim, th, gate = _governor()
    for i in range(50):
        g.record(40.0 if i % 20 == 0 else 3.0)  # 3 of 50 slow = well under the 90th percentile
    assert g.mode == "normal" and gate.limit == 2


def test_gate_limits_requests_in_flight_and_limit_can_change():
    import threading as th_
    gate = C.Gate(2)
    seen, cur, lock = [], [0], th_.Lock()

    def job():
        with gate:
            with lock:
                cur[0] += 1
                seen.append(cur[0])
            time.sleep(0.05)
            with lock:
                cur[0] -= 1

    ts = [th_.Thread(target=job) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert max(seen) <= 2
    gate.set_limit(1)
    seen.clear()
    ts = [th_.Thread(target=job) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert max(seen) == 1
