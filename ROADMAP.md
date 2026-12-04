# ROADMAP — armenia-procurement-watch

Work top to bottom. Tick a box only when its "Done when" is true.
Claude: read this file at the start of every session, continue from the first unticked item,
and update the ticks + "Notes" at the end of the session.

## Stage 0 — Setup
- [x] Repo created (public, MIT), CLAUDE.md + ROADMAP.md in root
- [x] Python env + `requirements.txt` (selectolax, pydantic, pytest; fetching via stdlib `urllib`; duckdb / pandas only when needed, with approval)
- [x] `.gitignore` includes `data/raw/`, `.env`, `*.duckdb` (until we decide what to publish)
- [ ] `data/SOURCES.md` started
**Done when:** `pytest` runs (even with 0 tests), first commit pushed. (Only `data/SOURCES.md` is still missing.)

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
- [ ] Crawl all tids (≈ 49 k) in chunks; can stop and resume (tooling done: chunked cloud `crawl`, Mac range agents, resume; the crawl itself is running)
- [x] Incremental mode: new tids + re-check non-final statuses
- [x] GitHub Actions workflows written: `crawl` (manual, chunked), `daily` (06:40, commits `reports/latest.*`), `site-check`; `daily` itself is not run yet (needs the completion marker)
- [x] Store tooling: crash-safe release store (`scripts/store.sh`), merge of the Mac store with the release archive (`scripts/merge_store.sh`, `apw.merge`)
- [ ] After the merge: set the completion marker (`_full_done`) and decide where `daily` lives (the cloud runner catches timeouts on this site: Mac launchd or cloud)
- [ ] `checks.py` (not written; `quality.py` reports exist): row counts, required columns, value ranges; on failure the workflow opens an issue
**Done when:** daily run green 3 days in a row; a deliberately broken check opens an issue.

## Stage 4 — OCDS
- [ ] Mapping table: our fields → OCDS 1.1 fields (doc in `docs/ocds-mapping.md`)
- [ ] Export OCDS release packages (JSONL) to `data/ocds/`
- [ ] Validate with OCP tools, fix errors
**Done when:** validation passes, Cardinal `coverage` runs on the file.

## Stage 5 — Red flags
- [ ] Cardinal indicators on our OCDS (incl. R018 single bid)
- [x] First batch (`src/apw/flags.py`, lot level, awarded tenders): `single_bid`, `eliminated_to_one`; public aggregate `reports/flags_summary.md/.json`; name-level files are git-ignored until Stage 6
- [x] More flags (`src/apw/flags_extra.py`, thresholds in `config/flags.json`): `implausible_bid` (information; implausible bids are not participants), `cheaper_rejected`, `single_bid_no_drop`, `low_price_drop`, `repeat_winner`, `co_bidding`; private `flags_repeat_winners.csv`, `flags_co_bidding.csv`
- [x] `short_submission` (publish_time -> bid_end_time < 7.5 days, `config/flags.json`); distribution and threshold rationale in `docs/flags.md`
- [x] Processed tables: `python -m apw.build` -> `data/processed/{tenders,lots,bids}.parquet` (incremental by `fetched_at`, DECIMAL money, IE masked); SQL flags `python -m apw.flags_sql` equal to `apw.flags` (tested)
- [x] Completeness check in the quality report: ours vs site totals (31,739 tenders, 370,239 lots; `site_totals` in config)
- [x] Each flag: formula, threshold, caveat in `docs/flags.md`; price basis (estimate with VAT, places without VAT) documented
- [ ] Failed + relaunched flag
- [ ] Manual check of top-10 flagged cases per flag (are they real?), false-positive notes; re-check thresholds after the full crawl
**Done when:** flags table published, false-positive notes written.

## Stage 6 — Publish
- [ ] README: 3–5 findings in plain language, method, limits ("risk signal, not proof"), how to run
- [x] GitHub Pages v1: `site/` (index.html, app.js, style.css, no framework), data from `python -m apw.site_data`, workflow `.github/workflows/pages.yml` (after `daily`); one-time setup: Settings -> Pages -> Source = GitHub Actions
- [x] Pages: link to the `data-v1` release (the link works once the release is published)
- [x] GitHub Pages v1: `site/` (EN / ՀՅ / РУ, no build), `apw.site_data`, `pages.yml`; Armenian is a machine translation (note flag in `site/config.json`)
- [ ] Data release (CSV/Parquet/OCDS) attached to a GitHub Release
- [ ] Tables tenders / lots / bids in Parquet + CSV as release assets: tooling done (`python -m apw.release`, IE masked, no flag columns, CC BY 4.0, SHA256SUMS); waiting for `gh release create data-v1` (run by Yuri)
**Done when:** someone outside can download the data and understand the findings in 5 minutes.

## Stage 7 — Outreach
- [ ] Update the TIAC email draft with 2–3 real numbers + repo link, send
- [ ] Then: Hetq data team, CivilNet, EVN Report; post on LinkedIn
- [ ] Log replies in `docs/outreach.md`

## Notes (update every session)
- State (2026-12-04): Stage 5 in progress on the full store (merged 2026-12-04: tids 1-49700, 36,563 pages, uploaded as the `raw.tar` release asset). Collector, store merge, statuses, buyers, outcomes
  and all flags are written (incl. `short_submission`), processed Parquet tables and SQL flags exist; 163 tests green. Completeness on the full merge: 36,563 tenders vs 31,739 on the site (+4,824: the statuses Changed, Canceled, Published and Նոր, 4,831 tenders, would explain it, hypothesis, -7); 304,324 lots vs 370,239 (82.2%; the page lists only lots with bids). Crawl details and commands: `docs/operations.md`; flags: `docs/flags.md`; status grouping (to be confirmed): `docs/statuses.md`.
- Next steps: decide where `daily` lives; check the top-10 cases per flag, re-tune thresholds, write false-positive notes.
- Privacy: only `*_summary` flag files are committed. `python -m apw.parse` masks individual entrepreneurs in its CSV (name replaced, supplier id empty); `reports/sample/bids.csv` was regenerated that way, but the older version with their names and ids is still in git history.
- Open questions: procurer has no id link in any sample (buyers keyed by name; `< > FOUNDATION` and `The fund of` need real full names); share of all procurement that goes through e-auctions; OCDS ocid prefix (OCP registration or a local one); data/SOURCES.md.
- 2026-12-04: page in three languages (`site/i18n/*.json`, key sets tested), section 4 "Implausible bids" (aggregates only), 2021 footnote, `junk_bid` renamed `implausible_bid` (old config keys still work), `apw.release` for the `data-v1` assets.
- 2026-12-04 (later): English text pre-rendered into `index.html` (`apw.site_static`), ru «допущенная заявка» instead of «валидная ставка», plural forms via `Intl.PluralRules` (ru/hy), release link replaced by "coming soon" until `data-v1` exists (`apw.release_status`, `site/data/release.json`).
- 2026-12-04 (explorer): `site/explore.html` (search, year/type/status filters, sorting, 50 per page, lots and bids on click, link to the portal page; EN/HY/RU), data from `apw.explore_data` (not committed, built by the pages workflow), `common.js` shared by both pages. Names are public on this page by Yuri's decision; individual entrepreneurs stay masked.
- 2026-12-04 (explorer shards): lots and bids are split into tender-id-range shards (~0.2 MB gzipped) with an index `shards.json` instead of per-year files; opening a tender on throttled slow 4G (1.6 Mbit/s, CPU 4x) went from 12.3 s to about 1.5 s.
- 2026-12-04 (explorer terms, language crawl): explorer labels, statuses and types use the portal's words (ru/hy/en checked on tid 37603 and the portal's status filter); default view = Finished + Award, sorted by date descending, with an explanatory note; a line says that names are from the English portal. `collect --lang hy|ru`, `apw.lang_names` and `mac_crawl.sh start-lang|stop-lang` are ready, NOT run. Open: run a small hy/ru pilot and check the parser on real pages, then crawl, then add the names to the explorer. Known gaps: no portal word found for the status `Changed` (shown as published); the hy words for Services and Works and the ru word for the participant status `Rejected` were not seen on a page (hy `Մերժված` was).
- 2026-12-04 (language pilot, 23 pages each in hy/ru): parser found title/buyer/participants on every page and no unmasked entrepreneurs after `mask_names`. Findings: (1) 2 of the pilot's suppliers are entrepreneurs only in the hy/ru names (English name has no marker); `entrepreneur_supplier_ids` + `mask_individual_entrepreneurs(extra_ids=)` exist but are NOT wired into `build` yet; the processed data and the explorer must be rebuilt after the language crawl. (2) The English marker `I/Е` was written with a Cyrillic Е: the rule now accepts Cyrillic look-alikes (5 more suppliers, 143 bids in the current tables; rebuild needed). (3) Pasted machine-translation text in ru titles is ignored. (4) `~/apw-data/raw/_index.jsonl` on the Mac covers only tids up to 32999, so `start-lang` would skip the recent range until an English index for 33000+ is given. (5) Person names with no marker in any language cannot be recognised.
- 2026-12-04 (masking after the language crawl): the merged store is now `~/apw-data/raw-en` (old Mac store kept as `raw-old-mac`); `start-lang ... [--index-from DIR]` defaults to it. `apw.build --hy-raw/--ru-raw` masks marker-entrepreneurs named in hy/ru and private persons (no organisation form in any Armenian name), writes `reports/person_review.csv` and `masked_extra_ids.json`. Not run on real data yet (no hy/ru store). Open: give the CI pages build the ids file; the rule needs a spot check on the review list (organisations named without a form will show up there).
