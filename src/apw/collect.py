"""Polite collector: fetch tender detail pages by tid, save raw HTML gzipped, resume later.

Rate: one shared clock for all workers (request starts >= ``delay`` s apart, 1.5 s minimum),
so 2 workers only overlap the waiting for responses. AutoThrottle backs off on errors/slow
responses. ``--update`` = daily mode (new tids + re-check tenders that can still change).

Only the public detail page is fetched (never the linked ZIP/DOC/PDF files).
Rules (see CLAUDE.md): <= 1 request per 1.5-2 s, User-Agent with contact, exponential
backoff on errors, stop on repeated errors or on 403/429. HTTP 404 is normal: the
site has big gaps in the tid sequence, so it is recorded and not retried.

Language versions (``--lang hy|ru``): the same page under /hy/ or /ru/, saved in its own store (default
``data/raw-<lang>``). Only tids that answered HTTP 200 in the English index are requested (no 404 numbers), at
the same pace with the same slow-site governor. Those pages are used only for titles, buyers and participant names.

Output in ``out_dir`` (git-ignored ``data/raw/``):
  <tid>.html.gz   body of every 200 response
  _index.jsonl    one line per processed tid: tid, http status, final url, bytes, fetched_at
  _state.json     last processed tid (informational; resume uses the index)
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

URL_TEMPLATE = "https://eauction.armeps.am/en/public/tender_details/by_title/1/tid/{tid}/"
LANGS = ("hy", "ru")  # language versions besides the English one
RECENT_FIRST_FROM = 33000  # like DEFAULT_SEGMENTS: recent tids first, they matter most
USER_AGENT = "armenia-procurement-watch/0.1 (research; https://github.com/SntGeorge)"
MIN_DELAY = 1.5  # seconds between requests, enforced by the CLI
MAX_RETRIES = 4  # per tid, for network errors and 5xx
MAX_CONSECUTIVE_FAILURES = 5  # tids in a row that failed after all retries -> stop
PROGRESS_EVERY = 50  # print a progress/timing line every N fetched pages
REQUEST_TIMEOUT = 40.0  # seconds for one request (connect + whole response)
FATAL_STATUSES = {401, 403, 407, 429}  # someone is telling us to stop: stop


class StopCollecting(Exception):
    """Raised when the site asks us to stop (``fatal``: 401/403/429) or keeps failing (transient)."""

    def __init__(self, message: str, fatal: bool = False) -> None:
        super().__init__(message)
        self.fatal = fatal


EXIT_OK, EXIT_TRANSIENT, EXIT_FATAL, EXIT_PROBE_FAILED = 0, 1, 3, 4


def fetch(url: str, timeout: float = REQUEST_TIMEOUT) -> tuple[int, str, bytes]:
    """-> (http status, final url after redirects, body). Raises URLError on network problems."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.geturl(), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, url, b""


def load_index(out_dir: Path) -> dict[int, dict]:
    path = out_dir / "_index.jsonl"
    done: dict[int, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done[row["tid"]] = row
    return done



def lang_url_template(lang: str, template: str = URL_TEMPLATE) -> str:
    """The same page address in another language: /en/ -> /hy/ or /ru/."""
    if lang not in LANGS:
        raise ValueError(f"lang must be one of {LANGS}, got {lang!r}")
    if "/en/" not in template:
        raise ValueError("the URL template has no /en/ part to replace")
    return template.replace("/en/", f"/{lang}/")


def english_200_tids(en_dir: str | Path, start: int | None = None, end: int | None = None) -> list[int]:
    """Tids that answered HTTP 200 in the English index (404 gaps are never requested again in another language).

    Recent tids first (>= RECENT_FIRST_FROM), then the older ones; each group ascending."""
    tids = [t for t, row in load_index(Path(en_dir)).items()
            if row.get("status") == 200 and (start is None or t >= start) and (end is None or t <= end)]
    return sorted(tids, key=lambda t: (t < RECENT_FIRST_FROM, t))


STATUS_LOG = "_status_log.jsonl"


def _tender_status(html: bytes | str) -> str | None:
    return _tender_info(html)[0]


def _tender_info(html: bytes | str):
    """-> (status, auction_time) of a saved page."""
    from apw.parse import parse_html  # local import: plain fetching does not need selectolax

    text = html if isinstance(html, str) else html.decode("utf-8", errors="replace")
    t = parse_html(text).tender
    return t.status, t.auction_time


def _log_status_change(out: Path, tid: int, new_body: bytes, lock: threading.Lock, log: Callable[[str], None]) -> None:
    """When a saved page is fetched again, remember status transitions (tid, old, new, date) in _status_log.jsonl.

    Never raises: a parsing problem must not stop the crawl.
    """
    old_path = out / f"{tid}.html.gz"
    if not old_path.exists():
        return
    try:
        old, old_auction = _tender_info(gzip.decompress(old_path.read_bytes()))
        new = _tender_status(new_body)
    except Exception as e:  # noqa: BLE001
        log(f"tid {tid}: status comparison skipped ({type(e).__name__}: {e})")
        return
    if old != new:
        row = {"tid": tid, "old_status": old, "new_status": new,
               "old_auction_time": old_auction.isoformat() if old_auction else None,
               "seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with lock, (out / STATUS_LOG).open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        log(f"tid {tid}: status {old} -> {new}")


class RateLimiter:
    """One shared start-to-start clock for all workers: request starts are >= ``interval`` s apart.

    Measured from the START of each request (a slow response does not add idle time), and shared,
    so two workers never double the request rate: they only overlap the waiting for responses.
    """

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval = interval
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            self._sleep(start - now)


class AutoThrottle:
    """Slows down when the site fails (network error, 5xx), goes straight back to the base interval after GOOD_STREAK good responses (never faster than the base rate).

    A SLOW but successful response does NOT slow us down: the request rate is already capped by the shared
    start-to-start limiter (>= base interval, at most ``workers`` requests in flight). Slowness is only measured
    and reported (see Stats). 429/401/403/407 stop the crawl completely (FATAL_STATUSES).
    """

    GOOD_STREAK = 20  # this many good responses in a row -> straight back to the base interval

    def __init__(self, limiter: RateLimiter, base: float, max_interval: float = 10.0,
                 log: Callable[[str], None] = print) -> None:
        self.limiter, self.base, self.max_interval, self._log = limiter, base, max_interval, log
        self._lock = threading.Lock()
        self._good = 0

    def record(self, ok: bool, latency: float = 0.0) -> None:  # latency kept for the call signature, not used
        with self._lock:
            if not ok:
                self._good = 0
                new = min(self.max_interval, self.limiter.interval * 2.0)
                if new > self.limiter.interval:
                    self._log(f"  throttle: interval {self.limiter.interval:.1f}s -> {new:.1f}s (error)")
                    self.limiter.interval = new
                return
            self._good += 1
            if self._good >= self.GOOD_STREAK and self.limiter.interval > self.base:
                self._good = 0
                self._log(f"  throttle: interval {self.limiter.interval:.1f}s -> {self.base:.1f}s ({self.GOOD_STREAK} good responses in a row)")
                self.limiter.interval = self.base


class Stats:
    """Where does the time go? Server latency (request -> full response) and our own waiting, kept apart.

    - latency: time inside ``fetch`` (server + network + download)
    - wait:    time spent in the rate limiter (our politeness pause) plus retry backoff sleeps
    """

    SLOW_SECONDS = 10.0  # only counted and reported

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.latencies: list[float] = []
        self.waits: list[float] = []
        self.sizes: list[int] = []
        self.retries = 0
        self.slow = 0
        self.timeouts = 0
        self.window_start = time.monotonic()
        self.window_pages = 0

    def request(self, latency: float, waited: float, timed_out: bool = False) -> None:
        with self._lock:
            self.latencies.append(latency)
            self.waits.append(waited)
            self.slow += latency > self.SLOW_SECONDS
            self.timeouts += timed_out

    def retry(self) -> None:
        with self._lock:
            self.retries += 1

    def page(self, size: int) -> None:
        with self._lock:
            self.sizes.append(size)
            self.window_pages += 1

    @staticmethod
    def _q(xs: list[float], q: float) -> float:
        if not xs:
            return 0.0
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(q * len(xs)))]

    def report_and_reset(self, interval: float, workers: int) -> str:
        with self._lock:
            now = time.monotonic()
            dur = max(now - self.window_start, 1e-9)
            lat, wt, sz = self.latencies, self.waits, self.sizes
            n = max(len(lat), 1)
            line = (f"progress: {self.window_pages} tids in {dur:.0f}s = {60 * self.window_pages / dur:.1f} tid/min | "
                    f"requests {len(lat)}, timeouts {self.timeouts} ({100 * self.timeouts / n:.1f}%) | "
                    f"server latency avg {sum(lat) / n:.1f}s p50 {self._q(lat, .5):.1f}s p90 {self._q(lat, .9):.1f}s max {max(lat, default=0):.1f}s | "
                    f"our wait avg {sum(wt) / n:.1f}s | interval now {interval:.1f}s | workers {workers} | "
                    f"slow(>{self.SLOW_SECONDS:.0f}s) {self.slow} | retries {self.retries} | avg page {sum(sz) / max(len(sz), 1) / 1024:.0f} KB")
            self.latencies, self.waits, self.sizes = [], [], []
            self.retries = self.slow = self.window_pages = self.timeouts = 0
            self.window_start = now
            return line


def _is_timeout(e: BaseException) -> bool:
    reason = getattr(e, "reason", None)
    return isinstance(e, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(e).lower()


class Gate:
    """Allows at most ``limit`` requests in flight; the limit can change while the crawl runs."""

    def __init__(self, limit: int) -> None:
        self._cond = threading.Condition()
        self._active = 0
        self.limit = max(1, limit)

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self.limit = max(1, limit)
            self._cond.notify_all()

    def __enter__(self) -> "Gate":
        with self._cond:
            while self._active >= self.limit:
                self._cond.wait(0.5)
            self._active += 1
        return self

    def __exit__(self, *exc) -> None:
        with self._cond:
            self._active -= 1
            self._cond.notify_all()


class Governor:
    """Slows the whole crawl down when the SITE is slow (not only when it errors).

    Looks at the last ``WINDOW`` request latencies (a timeout counts with the time it took):
    p90 > SLOW_P90 s  -> ``slow`` mode: 1 request in flight, interval SLOW_INTERVAL s
    p90 < FAST_P90 s  -> back to ``normal``: all workers, base interval
    in between        -> keep the current mode (hysteresis). The window restarts after every switch.
    SLOW_RETRY_SECONDS in ``slow`` -> try ``normal`` anyway (the site may answer faster than the daytime p90 suggests);
    if p90 is above SLOW_P90 again after a full new window, it goes back to ``slow`` by itself.
    """

    WINDOW, SLOW_P90, FAST_P90, SLOW_INTERVAL = 50, 10.0, 7.0, 3.0
    SLOW_RETRY_SECONDS = 15 * 60

    def __init__(self, limiter: RateLimiter, throttle: AutoThrottle, gate: Gate, base: float, workers: int,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._slow_since = 0.0
        self.limiter, self.throttle, self.gate, self.base, self.workers, self._log = limiter, throttle, gate, base, workers, log
        self.mode = "normal"
        self._lat: list[float] = []
        self._lock = threading.Lock()

    @staticmethod
    def p90(xs: list[float]) -> float:
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(0.9 * len(xs)))]

    def record(self, latency: float) -> None:
        if self.workers < 2 and self.base >= self.SLOW_INTERVAL:
            return  # already as gentle as slow mode
        with self._lock:
            if self.mode == "slow" and self._clock() - self._slow_since >= self.SLOW_RETRY_SECONDS:
                self._to_normal(f"{self.SLOW_RETRY_SECONDS // 60} min in SLOW mode, trying NORMAL again")
                self._lat = []
                return
            self._lat.append(latency)
            if len(self._lat) < self.WINDOW:
                return
            self._lat = self._lat[-self.WINDOW:]
            p = self.p90(self._lat)
            if self.mode == "normal" and p > self.SLOW_P90:
                self.mode = "slow"
                self._slow_since = self._clock()
                self.gate.set_limit(1)
                self.throttle.base = max(self.base, self.SLOW_INTERVAL)
                self.limiter.interval = max(self.limiter.interval, self.SLOW_INTERVAL)
                self._lat = []
                self._log(f"  governor: p90 {p:.1f}s over last {self.WINDOW} requests -> SLOW mode (1 request in flight, interval {self.limiter.interval:.1f}s)")
            elif self.mode == "slow" and p < self.FAST_P90:
                self._to_normal(f"p90 {p:.1f}s")
                self._lat = []

    def _to_normal(self, why: str) -> None:
        self.mode = "normal"
        self.gate.set_limit(self.workers)
        self.throttle.base = self.base
        self.limiter.interval = self.base
        self._log(f"  governor: {why} -> back to NORMAL ({self.workers} in flight, interval {self.base:.1f}s)")


def _fetch_with_retries(url: str, limiter: RateLimiter, throttle: AutoThrottle, sleep: Callable[[float], None],
                        backoff: float, log, stop: threading.Event, stats: Stats | None = None,
                        gate: Gate | None = None, governor: Governor | None = None) -> tuple[int, str, bytes]:
    last_err = "unknown"
    for attempt in range(MAX_RETRIES + 1):
        if stop.is_set():
            raise OSError("stopped")
        with gate if gate is not None else contextlib.nullcontext():
            t_wait = time.monotonic()
            limiter.acquire()
            t0 = time.monotonic()
            waited = t0 - t_wait
            try:
                status, final, body = fetch(url)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                latency = time.monotonic() - t0
                if stats:
                    stats.request(latency, waited, timed_out=_is_timeout(e))
                if governor:
                    governor.record(latency)
                throttle.record(False, latency)
                last_err = f"network error: {e}"
            else:
                latency = time.monotonic() - t0
                if stats:
                    stats.request(latency, waited)
                if governor:
                    governor.record(latency)
                if status in FATAL_STATUSES:
                    raise StopCollecting(f"HTTP {status} for {url}: the site asks us to stop", fatal=True)
                throttle.record(status < 500, latency)
                if status < 500:
                    return status, final, body  # 200, 404, other 4xx: final answers
                last_err = f"HTTP {status}"
        if attempt < MAX_RETRIES:
            wait = backoff * (2**attempt)
            log(f"  retry {attempt + 1}/{MAX_RETRIES} in {wait:.0f}s ({last_err})")
            if stats:
                stats.retry()
            sleep(wait)
    raise OSError(last_err)


def collect_tids(
    tids: list[int],
    out_dir: str | Path,
    *,
    url_template: str = URL_TEMPLATE,
    delay: float = MIN_DELAY,
    workers: int = 1,
    force: bool = False,
    deadline: float | None = None,  # time.monotonic() value: stop taking new tids after it
    backoff: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> dict[str, int]:
    """Fetch the given tids (skipping those already in the index unless ``force``). Returns counters.

    ``delay`` is the global minimum time between request STARTS across all ``workers``.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    done = load_index(out)
    counters = {"fetched": 0, "ok": 0, "not_found": 0, "other": 0, "skipped": 0, "failed": 0, "budget_reached": 0}
    budget_hit = threading.Event()
    todo: queue.Queue[int] = queue.Queue()
    for tid in tids:
        if tid in done and not force:
            counters["skipped"] += 1
        else:
            todo.put(tid)
    limiter = RateLimiter(delay, sleep=sleep)
    throttle = AutoThrottle(limiter, base=delay, log=log)
    stats = Stats()
    n_workers = max(1, workers)
    gate = Gate(n_workers)
    governor = Governor(limiter, throttle, gate, base=delay, workers=n_workers, log=log)
    stop = threading.Event()
    lock = threading.Lock()  # guards counters, the index file and the failure streak
    state = {"consecutive_failures": 0, "error": None}
    index = (out / "_index.jsonl").open("a", encoding="utf-8")

    def process(tid: int) -> None:
        try:
            status, final, body = _fetch_with_retries(url_template.format(tid=tid), limiter, throttle, sleep, backoff, log, stop, stats, gate, governor)
        except StopCollecting as e:
            with lock:
                state["error"] = state["error"] or e
            stop.set()
            return
        except OSError as e:
            with lock:
                if stop.is_set():
                    return
                counters["failed"] += 1
                state["consecutive_failures"] += 1
                log(f"tid {tid}: FAILED after retries ({e}); not recorded, will be retried on the next run")
                if state["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
                    state["error"] = StopCollecting(f"{state['consecutive_failures']} tids in a row failed, last: {e}")
                    stop.set()
            return
        if status == 200:
            _log_status_change(out, tid, body, lock, log)
            tmp = out / f"{tid}.html.gz.{threading.get_ident()}.tmp"
            tmp.write_bytes(gzip.compress(body, 9, mtime=0))
            os.replace(tmp, out / f"{tid}.html.gz")
        row = {"tid": tid, "status": status, "url": final, "bytes": len(body),
               "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with lock:
            state["consecutive_failures"] = 0
            counters["fetched"] += 1
            stats.page(len(body))
            counters["ok" if status == 200 else "not_found" if status == 404 else "other"] += 1
            index.write(json.dumps(row, ensure_ascii=False) + "\n")
            index.flush()
            if counters["fetched"] % 25 == 0:
                (out / "_state.json").write_text(json.dumps({"last_tid": tid}), encoding="utf-8")
            if counters["fetched"] % PROGRESS_EVERY == 0:
                log(f"tid {tid}: {counters}")
                log(stats.report_and_reset(limiter.interval, workers))

    def worker() -> None:
        while not stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                budget_hit.set()
                return
            try:
                tid = todo.get_nowait()
            except queue.Empty:
                return
            process(tid)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n_workers)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive():
                t.join(0.2)
    except KeyboardInterrupt:
        stop.set()
        for t in threads:
            t.join()
        index.close()
        raise
    index.close()
    if state["error"]:
        raise state["error"]
    counters["budget_reached"] = int(budget_hit.is_set() and not todo.empty())
    if tids and not counters["budget_reached"]:
        (out / "_state.json").write_text(json.dumps({"last_tid": max(tids)}), encoding="utf-8")
    return counters


def collect(start: int, end: int, out_dir: str | Path, **kw) -> dict[str, int]:
    """Fetch tids start..end inclusive, skipping those already in the index."""
    return collect_tids(list(range(start, end + 1)), out_dir, **kw)


# ---- incremental update ----------------------------------------------------------------

RECHECK_AWARD_DAYS = 30  # an Award tender may still turn into something else shortly after the auction
NEW_TID_BATCH = 50
NEW_TID_TAIL = 100  # stop looking for new tids after this many consecutive tids with no page


COLLECT_CONFIG_PATH = Path("config/collect.json")
COLLECT_DEFAULTS = {"rotation_final_tids": 300}  # how many "final" tenders ``update`` re-checks per run, oldest fetch first


def load_collect_config(path: str | Path = COLLECT_CONFIG_PATH) -> dict:
    cfg = dict(COLLECT_DEFAULTS)
    p = Path(path)
    if p.exists():
        for k, v in json.loads(p.read_text(encoding="utf-8")).items():
            if k not in COLLECT_DEFAULTS:
                raise ValueError(f"unknown collect setting {k}")
            cfg[k] = v
    if not isinstance(cfg["rotation_final_tids"], int) or cfg["rotation_final_tids"] < 0:
        raise ValueError("rotation_final_tids must be an integer >= 0")
    return cfg


def scan_saved(out_dir: str | Path, now: datetime | None = None) -> tuple[list[int], list[tuple[str, int]]]:
    """One pass over the saved pages -> (tids that can still change, [(fetched_at, tid)] of the final ones).

    Can still change: non-final status, or Award shortly after the auction. Final: everything else
    (Finished, Failed, Canceled, Changed, Award older than RECHECK_AWARD_DAYS)."""
    from apw.parse import parse_file  # local import: parse needs selectolax, plain fetching does not
    from apw.statuses import is_final

    out = Path(out_dir)
    now = now or datetime.now()
    recheck, finals = [], []
    for tid, row in sorted(load_index(out).items()):
        if row["status"] != 200 or not (out / f"{tid}.html.gz").exists():
            continue
        t = parse_file(out / f"{tid}.html.gz").tender
        recent_award = (t.status == "Award" and t.auction_time is not None
                        and (now - t.auction_time).days <= RECHECK_AWARD_DAYS)
        if not is_final(t.status) or recent_award:
            recheck.append(tid)
        else:
            finals.append((str(row.get("fetched_at") or ""), tid))
    return recheck, finals


def tids_to_recheck(out_dir: str | Path, now: datetime | None = None) -> list[int]:
    """Saved pages whose tender can still change: non-final status, or Award shortly after the auction."""
    return scan_saved(out_dir, now)[0]


def update(out_dir: str | Path, *, now: datetime | None = None, rotation: int | None = None, **kw) -> dict[str, int]:
    """Daily mode: (1) look for new tids after the highest one that has a PAGE (tids answered 404 in that tail are asked again:
    new tenders appear there), (2) re-fetch tenders that can still change, (3) rotation: re-fetch ``rotation`` "final" tenders,
    the longest-unchecked first (by ``fetched_at``), so every tender is looked at again from time to time. One time budget for all."""
    out = Path(out_dir)
    log = kw.get("log", print)
    rotation = load_collect_config()["rotation_final_tids"] if rotation is None else rotation
    known = load_index(out)
    pages = [t for t, r in known.items() if r["status"] == 200]
    if not pages:
        raise StopCollecting("empty index: run a full collect first (--start/--end)")
    total = {"fetched": 0, "ok": 0, "not_found": 0, "other": 0, "skipped": 0, "failed": 0, "budget_reached": 0,
             "rechecked": 0, "new_pages": 0, "rotated": 0}

    def add(c):
        for k, v in c.items():
            total[k] += v

    next_tid = max(pages) + 1
    empty_run = 0
    while empty_run < NEW_TID_TAIL:
        batch = list(range(next_tid, next_tid + NEW_TID_BATCH))
        c = collect_tids(batch, out, force=True, **kw)  # force: a tid in the tail that was 404 yesterday may have a page today
        add(c)
        total["new_pages"] += c["ok"]
        empty_run = 0 if c["ok"] else empty_run + NEW_TID_BATCH
        next_tid += NEW_TID_BATCH
        if c["budget_reached"]:
            return total
    again, finals = scan_saved(out, now)
    log(f"update: {total['new_pages']} new pages; re-checking {len(again)} tenders that can still change")
    c = collect_tids(again, out, force=True, **kw)
    add(c)
    total["rechecked"] = len(again)
    if c["budget_reached"] or rotation <= 0:
        return total
    chosen = [tid for _, tid in sorted(finals)[:rotation]]  # oldest fetched_at first: a circle through all final tenders
    log(f"update: rotation, re-checking {len(chosen)} of {len(finals)} final tenders (oldest fetch first)")
    c = collect_tids(chosen, out, force=True, **kw)
    add(c)
    total["rotated"] = len(chosen)
    return total


# ---- full history in ordered segments ---------------------------------------------------

# (start, end, needs_probe). The middle range gave only 404 in our first probes although the site lists tids
# there, so it goes last and is only crawled if some tid that the site lists as existing answers HTTP 200.
# Recent tids first: they matter most for the analysis and were fast in the pilot. The first 30 old tids already
# took ~10-20 s per page in Actions, so the old ranges go after them.
DEFAULT_SEGMENTS: list[tuple[int, int, bool]] = [(33000, 49200, False), (1, 4000, False), (4001, 32999, True)]
KNOWN_TIDS = [22061, 14417, 18033, 23035, 20501, 25520]


def run_full(out_dir: str | Path, *, segments=None, known=None, url_template: str = URL_TEMPLATE,
             delay: float = MIN_DELAY, log: Callable[[str], None] = print, **kw) -> dict:
    """Crawl all segments in order; skips tids already in the index, so it can be called again and again.

    Returns {"finished": bool, "budget_reached": bool, "skipped_segments": [...], "counters": {...}}.
    ``finished`` is False when the time budget ran out or some tids failed (call again to continue).
    """
    out = Path(out_dir)
    segments = DEFAULT_SEGMENTS if segments is None else segments
    known = KNOWN_TIDS if known is None else known
    total = {"fetched": 0, "ok": 0, "not_found": 0, "other": 0, "skipped": 0, "failed": 0}
    skipped: list[str] = []
    for start, end, needs_probe in segments:
        if needs_probe and not any(start <= t <= end for t in load_index(out)):
            log(f"probing tids that the site lists as existing before crawling {start}-{end}")
            if not probe(known, url_template, delay, log):
                log(f"segment {start}-{end} skipped: every probed tid answered non-200 (other URL pattern?)")
                skipped.append(f"{start}-{end}")
                continue
        log(f"segment {start}-{end}")
        c = collect_tids(list(range(start, end + 1)), out, url_template=url_template, delay=delay, log=log, **kw)
        for k in total:
            total[k] += c[k]
        if c["budget_reached"]:
            return {"finished": False, "budget_reached": True, "skipped_segments": skipped, "counters": total}
        if c["failed"]:
            return {"finished": False, "budget_reached": False, "skipped_segments": skipped, "counters": total}
    return {"finished": True, "budget_reached": False, "skipped_segments": skipped, "counters": total}


def probe(tids: list[int], url_template: str = URL_TEMPLATE, delay: float = MIN_DELAY, log=print) -> int:
    """Request a few tids that are known to exist; print what happens. Nothing is saved. -> #pages with HTTP 200."""
    ok = 0
    for i, tid in enumerate(tids):
        if i:
            time.sleep(delay)
        try:
            status, final, body = fetch(url_template.format(tid=tid))
        except OSError as e:
            log(f"probe tid {tid}: network error {e}")
            continue
        log(f"probe tid {tid}: HTTP {status} {final} ({len(body)} bytes)")
        ok += status == 200
    return ok


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Polite collector for eauction.armeps.am tender pages")
    p.add_argument("--start", type=int)
    p.add_argument("--end", type=int)
    p.add_argument("--full", action="store_true", help="whole history in ordered segments (resumable, see DEFAULT_SEGMENTS)")
    p.add_argument("--budget-minutes", type=float, help="stop cleanly after this long (for CI jobs); progress is kept")
    p.add_argument("--update", action="store_true", help="daily mode: new tids + re-check tenders that can still change")
    p.add_argument("--out", default=None, help="raw store (default data/raw, or data/raw-<lang> with --lang)")
    p.add_argument("--lang", choices=LANGS, help="collect the hy/ru version of the tids that are HTTP 200 in the English index (--en-raw); "
                   "--start/--end optionally narrow the range")
    p.add_argument("--tids-file", help="with --lang: only the tids listed in this file (one per line), still only those that are HTTP 200 in English")
    p.add_argument("--index-from", "--en-raw", dest="en_raw", default="data/raw",
                   help="English store whose _index.jsonl lists the tids for --lang (mac_crawl.sh passes ~/apw-data/raw-en)")
    p.add_argument("--delay", type=float, default=1.5,
                   help=f"global seconds between request STARTS, all workers together (min {MIN_DELAY})")
    p.add_argument("--probe", type=int, nargs="+", metavar="TID", help="only request these tids, save nothing; exit 4 if none is HTTP 200")
    p.add_argument("--url-template", default=URL_TEMPLATE, help="advanced: a mirror or a test server")
    p.add_argument("--rotation", type=int, help="with --update: how many final tenders to re-check per run (default: config/collect.json, 300)")
    p.add_argument("--workers", type=int, default=2, help="parallel connections sharing the one rate limit (1-4)")
    args = p.parse_args(argv)
    if args.delay < MIN_DELAY:
        p.error(f"--delay must be >= {MIN_DELAY} (polite scraping rule)")
    if not 1 <= args.workers <= 4:
        p.error("--workers must be between 1 and 4")
    if args.lang and (args.update or args.full or args.probe):
        p.error("--lang cannot be combined with --update, --full or --probe")
    if args.out is None:
        args.out = f"data/raw-{args.lang}" if args.lang else "data/raw"
    if args.lang and Path(args.out).resolve() == Path(args.en_raw).resolve():
        p.error("--out must not be the English store")
    if args.probe:
        return EXIT_OK if probe(args.probe, args.url_template, args.delay) else EXIT_PROBE_FAILED
    if not (args.update or args.full or args.lang) and (args.start is None or args.end is None):
        p.error("give --start and --end, or --update, or --full")
    common = dict(delay=args.delay, workers=args.workers, url_template=args.url_template)
    if args.budget_minutes is not None:
        common["deadline"] = time.monotonic() + args.budget_minutes * 60
    summary_path = Path(args.out) / "_run.json"
    started = time.monotonic()
    try:
        if args.lang:
            try:
                template = lang_url_template(args.lang, args.url_template)
            except ValueError as e:
                p.error(str(e))
            tids = english_200_tids(args.en_raw, args.start, args.end)
            if args.tids_file:
                wanted = {int(x) for x in Path(args.tids_file).read_text(encoding="utf-8").split() if x.isdigit()}
                tids = [t for t in tids if t in wanted]
            if not tids:
                p.error(f"no HTTP 200 tids in {args.en_raw}/_index.jsonl for this range: collect the English pages first")
            print(f"--lang {args.lang}: {len(tids)} tids with an English page, store {args.out}")
            counters = collect_tids(tids, args.out, **{**common, "url_template": template})
            summary = {"mode": f"lang-{args.lang}", "finished": not counters["budget_reached"] and not counters["failed"],
                       "budget_reached": bool(counters["budget_reached"]), "counters": counters}
        elif args.full:
            result = run_full(args.out, **common)
            counters = result
            summary = {"mode": "full", **result}
        elif args.update:
            counters = update(args.out, rotation=args.rotation, **common)
            summary = {"mode": "update", "finished": not counters["budget_reached"], "budget_reached": bool(counters["budget_reached"]), "counters": counters}
        else:
            counters = collect(args.start, args.end, args.out, **common)
            summary = {"mode": "range", "finished": not counters["budget_reached"] and not counters["failed"], "budget_reached": bool(counters["budget_reached"]), "counters": counters}
        summary["elapsed_s"] = round(time.monotonic() - started)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    except StopCollecting as e:
        print(f"STOPPED ({'site asked us to stop' if e.fatal else 'repeated errors'}): {e}. "
              "Progress is saved; run the same command again to resume.")
        return EXIT_FATAL if e.fatal else EXIT_TRANSIENT
    except KeyboardInterrupt:
        print("Interrupted. Progress is saved; run the same command again to resume.")
        return 130
    print(f"done: {counters}")
    if not summary["finished"] and not summary.get("budget_reached"):
        print("Some tids failed after all retries (not recorded); run the same command again to retry them.")
        return EXIT_TRANSIENT
    return 0


if __name__ == "__main__":
    sys.exit(main())
