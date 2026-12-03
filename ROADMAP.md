# ROADMAP — armenia-procurement-watch

Work top to bottom. Tick a box only when its "Done when" is true.
Claude: read this file at the start of every session, continue from the first unticked item,
and update the ticks + "Notes" at the end of the session.

## Stage 0 — Setup
- [ ] Repo created (public, MIT), CLAUDE.md + ROADMAP.md in root
- [ ] Python env + `requirements.txt` (httpx, selectolax/bs4, duckdb, pandas, pydantic, pytest)
- [x] `.gitignore` includes `data/raw/`, `.env`, `*.duckdb` (until we decide what to publish)
- [ ] `data/SOURCES.md` started
**Done when:** `pytest` runs (even with 0 tests), first commit pushed.

## Stage 1 — Parser on samples
- [x] Save ~20 detail pages as fixtures: finished / failed / canceled / ongoing; 1 lot and many lots;
      goods / services / works; at least one with absurd bids (tid 39432)
- [x] Data model written down (tables: tenders, lots, bids, buyers, suppliers) with field meanings
- [x] `parse.py` turns a page into these tables
- [x] Tests for every fixture, incl. edge cases (missing estimated price, Armenian-only names, VAT 0%)
**Done when:** all fixtures parse, tests green, a sample CSV looks right to a human.

## Stage 2 — Pilot crawl (~1 000 tenders)
- [x] `collect.py`: polite (1 req / 1.5–2 s), User-Agent with contact, retries + backoff, resume from state file
- [x] Crawl ~1 000 recent tids, raw HTML gzipped to `data/raw/`
- [x] Data-quality report: % parsed, empty fields, duplicates, odd values
- [x] First look: bids per lot distribution, share of single-bid lots, top buyers
**Done when:** ≥ 98 % pages parsed, quality report saved in `reports/`, 3 first observations in README.

## Stage 3 — Full history + automation
- [ ] Crawl all tids (≈ 49 k) in chunks; can stop and resume
- [x] Incremental mode: new tids + re-check non-final statuses
- [ ] GitHub Actions daily job: collect → parse → checks → commit small outputs
- [ ] `checks.py`: row counts, required columns, value ranges; on failure the workflow opens an issue
**Done when:** daily run green 3 days in a row; a deliberately broken check opens an issue.

## Stage 4 — OCDS
- [ ] Mapping table: our fields → OCDS 1.1 fields (doc in `docs/ocds-mapping.md`)
- [ ] Export OCDS release packages (JSONL) to `data/ocds/`
- [ ] Validate with OCP tools, fix errors
**Done when:** validation passes, Cardinal `coverage` runs on the file.

## Stage 5 — Red flags
- [ ] Cardinal indicators on our OCDS (incl. R018 single bid)
- [x] First batch on parsed pages (`src/apw/flags.py`, lot level, awarded tenders): `single_bid`, `eliminated_to_one`; public aggregate `reports/flags_summary.md/.json`; name-level files (`flags_detail.*`, `flags_lots.csv`, `flags_buyers.csv`) are git-ignored until Stage 6
- [x] Second batch (`src/apw/flags_extra.py`, thresholds in `config/flags.json`): `decoy`, `low_price_drop`, `repeat_winner`, `co_bidding`; private `flags_repeat_winners.csv`, `flags_co_bidding.csv` (git-ignored)
- [ ] Failed + relaunched flag; manual top-10 check and false-positive notes; re-check thresholds after the full crawl
- [ ] Each flag: formula, threshold, caveat in `docs/flags.md` (all six flags written)
- [ ] Manual check of top-10 flagged cases per flag (are they real?)
**Done when:** flags table published, false-positive notes written.

## Stage 6 — Publish
- [ ] README: 3–5 findings in plain language, method, limits ("risk signal, not proof"), how to run
- [ ] GitHub Pages: summary charts + downloadable data
- [ ] Data release (CSV/Parquet/OCDS) attached to a GitHub Release
**Done when:** someone outside can download the data and understand the findings in 5 minutes.

## Stage 7 — Outreach
- [ ] Update the TIAC email draft with 2–3 real numbers + repo link, send
- [ ] Then: Hetq data team, CivilNet, EVN Report; post on LinkedIn
- [ ] Log replies in `docs/outreach.md`

## Notes (update every session)
- Last session (2026-12-02, later): statuses grouped as a hypothesis (`src/apw/statuses.py`, `docs/statuses.md`; the site gives no definitions); buyer names normalized by rules + `data/buyer_synonyms.csv` (`src/apw/buyers.py`; pilot: 168 names = 168 buyers, 3 names cut by the site); collector: shared start-to-start limiter (>= 1.5 s total), 2 workers, auto-throttle, `--update`, `--probe`, exit codes; `scripts/run_full_crawl.sh` (nohup), `scripts/daily_update.sh` + `scripts/install_launchd.sh`; `.github/workflows/site-check.yml` (one request). 92 tests green. Later: `collect --full --budget-minutes` + `_run.json` for CI; workflows `crawl.yml` (chunked, self-redispatch) and `daily.yml`; 96 tests green. Statuses follow-up: lot outcomes (`src/apw/outcomes.py`), headline single-valid-bid metric on awarded tenders only, status transition log (`_status_log.jsonl`), re-launch candidates CSV, Award vs Finished compared (no field differs). 100 tests green.
- Next step: `site-check` passed (site reachable from GitHub Actions). Push, then run workflow `crawl` once with budget_minutes=5 to verify the release round trip (raw-data/raw.tar), then run it with the default 330: it re-dispatches itself until the full history is done (watch Actions minutes on a private repo: ~1200 min for full crawl). `daily` (06:40 Yerevan) then keeps data fresh and commits `reports/latest.*`. Fallback if minutes run out: `./scripts/run_full_crawl.sh` + `./scripts/install_launchd.sh` on the Mac. Workflows `crawl.yml`/`daily.yml` are untested until first run. Crawl safety: restore failure aborts the run (fresh_start=true only for the very first run); store.sh refuses to upload an archive with fewer pages than restored. Segment order now recent tids first (33000-49200), then 1-4000, then the probe-gated middle. WATCH SPEED: the first test runs fetched only ~29 old pages (tids 1-30) in ~15 crawl minutes; check the "Speed" line in the run summary before letting the chain continue. Speed fix (crawl #5 gave 4.7 tid/min): the AutoThrottle used to treat any response >10 s as pressure (x1.5 per slow response, relaxes only after 40 fast ones), so on the slow runner->site path it likely sat at its 10 s cap (<= 6 tid/min). Now only errors/5xx slow us down; collector prints a `progress:` line every 100 pages (server latency avg/p50/p90/max vs our wait, interval, retries). Check the first 15 min of the next crawl log. NIGHT RUN: cloud crawl = tids 33000-49200 only; Mac = `scripts/mac_crawl.sh start` (tids 1-32999 into ~/apw-data/raw, no upload). Merging the two stores is a later task (script not written yet). STAGE 5: second batch of flags done (decoy, low_price_drop, repeat_winner, co_bidding; config/flags.json; thresholds are first guesses on a partial snapshot). STAGE 5 STARTED: first flags (`python -m apw.flags data/raw reports/flags`). Also new: `mac_crawl.sh start <from> <to>` (several ranges, adaptive slow-site governor), `scripts/merge_store.sh [--no-upload]` (Mac store + release raw.tar, by tid, fresher wins, checks, upload), crawl.yml has no cron and a `chain` switch.
- Open questions: procurer has no id link in any sample (buyers keyed by name for now); requirements.txt lists only selectolax/pydantic/pytest (httpx, duckdb, pandas need approval); share of all procurement that goes through e-auctions? OCDS ocid prefix (needs OCP registration or use a local one)?
