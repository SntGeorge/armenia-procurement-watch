# armenia-procurement-watch

An open dataset of Armenian public e-auctions (eauction.armeps.am) with integrity red flags.
Work in progress: stage 2 (pilot crawl). See `ROADMAP.md`. A flag is a risk indicator, not proof of wrongdoing.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest                                                     # offline: parser, collector, reports

python -m apw.parse tests/fixtures reports/sample          # saved sample pages -> CSV for a human check
python -m apw.collect --start 48000 --end 48999            # crawl a range -> data/raw/ (git-ignored), resumable
python -m apw.collect --update                             # daily mode: new tids + tenders that can still change
python -m apw.quality data/raw reports/pilot README.md     # report (+ regenerate the findings below)
python -m apw.buyers data/raw reports/buyers_review.md     # buyer names: ambiguous ones and likely duplicates
```

Rate rule: request starts are at least 1.5 s apart **in total** (`--delay`), however many workers (`--workers`, default 2)
run; extra workers only overlap the waiting for responses. The collector slows itself down on errors and slow
responses, stops on HTTP 403/429, and resumes from `data/raw/_index.jsonl`.

### Unattended runs
1. **GitHub Actions**: it is not known yet whether the runners can reach the site (the site is sometimes unreachable).
   Check once: push, then Actions -> `site-check` -> Run workflow. It makes one request and prints a verdict.
2. **Full history on your own machine**, in the background (survives closing the terminal, resumes on restart):
   `./scripts/run_full_crawl.sh`, follow with `tail -f logs/full_crawl.log`, stop with `./scripts/run_full_crawl.sh --stop`.
3. **Daily update on a Mac**: `./scripts/install_launchd.sh` (06:40 daily; runs at wake-up if the Mac was asleep),
   remove with `./scripts/install_launchd.sh --remove`. Log: `logs/daily.log`, latest report: `reports/latest.md`.

All numbers in reports are produced by code (`src/apw/quality.py`); none are typed by hand.
Data model: `docs/data-model.md`. Status grouping (a hypothesis to review): `docs/statuses.md`.

## Что это (по-русски)

Открытый набор данных по государственным электронным аукционам Армении и индикаторы рисков
(один участник, «бросовые» ставки и т. п.). Индикатор риска не доказывает нарушение.
Команды запуска см. выше; результаты пилотного обхода появятся в `reports/pilot.md`.

## Pilot findings (generated)

## Running in the cloud (GitHub Actions)

- `crawl` (manual): full-history crawl in chunks of up to 330 minutes; raw store lives in the private release asset `raw-data/raw.tar`; it re-dispatches itself until finished. First try it with `budget_minutes=5`.
- `daily` (06:40 Yerevan): incremental update, refreshed `reports/latest.md/json`.
- Both share one concurrency group so they never touch the store at the same time.

## Two parallel crawls (night run)

- Cloud: workflow `crawl` does tids 33000-49200 only (raw store in the release `raw-data`).
- Mac: `scripts/mac_crawl.sh start|status|stop` does tids 1-32999 as a launchd agent, entirely in `~/apw-data` (outside iCloud): pages in `~/apw-data/raw`, log in `~/apw-data/crawl.log`, no upload. It resumes after errors and restarts; it stops for good only after a 401/403/429-type answer.
- Throttle (both): base pause 1.5 s between request starts, back to base after 20 good responses in a row, slower only after errors/5xx; request timeout 40 s; a `progress:` line every 50 pages (timeouts share, server latency vs our wait).

## Red flags

`python -m apw.flags data/raw reports/flags` writes `reports/flags_summary.md` (aggregates only: share of lots with a single bid / with all but one bid rejected, by tender group and status, and counts of affected buyers).
Six flags: single bid, all but one eliminated, decoy bid (last price >= 10x the estimate), small price drop (winner < 1% below the estimate with >= 3 valid bids),
repeat winner per buyer and co-bidding pairs. Thresholds are in `config/flags.json`. Files with buyer or supplier names stay local (git-ignored).
Definitions, thresholds and caveats: `docs/flags.md`. A flag is a risk indicator, not proof. Current numbers: `reports/flags_summary.md` (generated; second-batch section at the end).

<!-- pilot-findings:start -->
1. **Coverage.** Pilot crawl of 1000 consecutive tids: 936 had a tender page, 64 returned 404 (the tid sequence has gaps). 100.0% of pages parsed with no warnings; 936 tenders, 12787 lots, 34666 bids.
2. **Competition.** In tenders with status group awarded (hypothesis, `docs/statuses.md`), 52.65% of the 8485 lots that have at least one valid (not rejected) bid have exactly one valid bid; 1460 more lots had no valid bid at all. Tenders still in evaluation are reported separately. This is a risk indicator, not proof: a lot can be single-bid for ordinary reasons.
3. **Very high first bids are common.** 4616 of 34666 bids (13.32%) have a first bid at least 10x the estimate; 3816 of those were rejected. The first bid is placed before the live auction, so a decoy flag must not rely on it alone.
<!-- pilot-findings:end -->
