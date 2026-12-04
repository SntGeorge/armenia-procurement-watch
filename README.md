# armenia-procurement-watch

An open dataset of Armenian public e-auctions (eauction.armeps.am), converted step by step to OCDS, with integrity red flags (single bidder, price anomalies, repeat winners, co-bidding).
Status: Stage 5, red flags on a partial snapshot while the full-history crawl runs; thresholds are first guesses. Plan: `ROADMAP.md`.
Current numbers: [`reports/flags_summary.md`](reports/flags_summary.md). A flag is a risk indicator, not proof of wrongdoing.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest                                                     # offline: parser, collector, reports

python -m apw.parse tests/fixtures reports/sample          # saved sample pages -> CSV for a human check
                                                           # individual entrepreneurs are masked in the CSV (name replaced, supplier id empty)
python -m apw.collect --start 48000 --end 48999            # crawl a range -> data/raw/ (git-ignored), resumable
python -m apw.collect --update                             # daily mode: new tids + tenders that can still change
python -m apw.quality data/raw reports/pilot README.md     # report (+ regenerate the findings below)
python -m apw.buyers data/raw reports/buyers_review.md     # buyer names: ambiguous ones and likely duplicates
python -m apw.flags data/raw reports/flags                 # red flags: public *_summary + private (git-ignored) detail files
python -m apw.build data/raw data/processed                # raw pages -> Parquet tables (incremental; git-ignored)
python -m apw.flags_sql data/processed reports/flags       # the same flags in SQL (DuckDB), identical output
python -m apw.site_data data/processed site/data           # JSON for the web page in site/ (aggregates only, no names)
python -m apw.implausible_profile data/processed reports/implausible_profile   # LOCAL ONLY: firms with implausible bids (has names, git-ignored)
python -m apw.explore_data data/processed site/data/explore   # explorer data WITH names (git-ignored, built by the pages workflow; also done by apw.site_data)
python -m apw.release_status                              # is the data-v2 release published? -> site/data/release.json (the page says "coming soon" until it is)
python -m apw.site_static                                  # English fallback text in site/index.html (also done by apw.site_data)
python -m apw.release data/processed release/data-v2 data-v2   # CSV.gz + Parquet + README + SHA256SUMS; prints the `gh release create` command
python -m http.server -d site 8000                         # preview the page (languages: ?lang=en|hy|ru)
```

Web page (`site/`, no build): texts are in `site/i18n/{en,hy,ru}.json` (a test keeps the key sets identical), the switcher remembers the choice in `?lang=` and localStorage.
The Armenian text is a machine translation: the page shows a "under review" note until `hy_machine_translation_note` is set to `false` in `site/config.json`.
The explorer (`site/explore.html`, `site/explore.js`) is a searchable table of every tender with its lots and bids, facts only (no flags or labels; individual entrepreneurs masked). Column names, statuses and procurement types use the portal's own words in each language; by default it shows completed tenders only (status Finished and Award), the other statuses are one filter away. Titles, buyers and participant names come from the English version of the portal for now; the collector can already fetch the Armenian and Russian versions (`collect --lang hy|ru`, see `docs/operations.md`). Its data (`site/data/explore/`: `tenders.json`, `shards.json` and `lots_bids_<first-tid>.json` shards of consecutive tender ids, about 0.2 MB gzipped each, so opening a tender on a slow 4G connection takes about 1.5 s) contains buyer and supplier names and is large, so it is git-ignored and built only when the page is published; `explore_data.check` (run by the workflow and by tests) rejects judgement-like column names, unmasked entrepreneurs and a `tenders.json` over 6 MB, an oversized shard or a shard missing from the index.
Index.html already contains the English text (pre-rendered from `en.json`, so the page is readable before or without JavaScript); `app.js` swaps in the chosen language. Counted nouns use `plural.<word>.<category>` strings and `Intl.PluralRules` (ru: 1 компания / 2–4 компании / 5+ компаний). Terms: "risk indicator" = ռիսկի ցուցիչ / индикатор риска. The data release (`data-v2`) holds tenders, lots and bids only, with individual entrepreneurs, private persons and names without a legal form masked, and no flag columns; licence CC BY 4.0.

Crawling, storage and automation (Mac agents, GitHub Actions, store merge): `docs/operations.md`.

Rate rule: request starts are at least 1.5 s apart **in total** (`--delay`), however many workers (`--workers`, default 2)
run; extra workers only overlap the waiting for responses. The collector slows itself down on errors and slow
responses, stops on HTTP 403/429, and resumes from `data/raw/_index.jsonl`.

All numbers in reports are produced by code (`src/apw/quality.py`); none are typed by hand.
Data model: `docs/data-model.md`. Status grouping (a hypothesis to review): `docs/statuses.md`. Red flags: `docs/flags.md`. Operations: `docs/operations.md`.

## Что это (по-русски)

Открытый набор данных по государственным электронным аукционам Армении (eauction.armeps.am) и индикаторы рисков:
один участник, неправдоподобные ставки (≥10× сметы, не считаются участниками), отклонённая более дешёвая ставка, малое снижение цены,
повторный победитель у заказчика, пары, которые часто участвуют вместе. Индикатор риска не доказывает нарушение.
Текущие цифры: `reports/flags_summary.md`; методика и пороги: `docs/flags.md`, `config/flags.json`; запуск обходов: `docs/operations.md`.

## Red flags

`python -m apw.flags data/raw reports/flags` writes `reports/flags_summary.md` (aggregates only: share of lots with a single bid / with all but one bid rejected, by tender group and status, and counts of affected buyers).
Flags: single bid, all but one eliminated (both on real bids: bids >= 10x the estimate are "implausible" and not counted as participants), cheaper bid rejected,
one real bidder with no price drop, small price drop (winner < 1% below the estimate with >= 3 valid bids), repeat winner per buyer and co-bidding pairs. Thresholds are in `config/flags.json`. Files with buyer or supplier names stay local (git-ignored).
Definitions, thresholds and caveats: `docs/flags.md`. A flag is a risk indicator, not proof. Current numbers: `reports/flags_summary.md` (generated; second-batch section at the end).

## Findings (generated)

<!-- pilot-findings:start -->
1. **Coverage.** Crawl of 49700 consecutive tids: 36563 had a tender page, 13137 returned 404 (the tid sequence has gaps). 100.0% of pages parsed with no warnings; 36563 tenders, 304324 lots, 864340 bids.
2. **Competition.** In tenders with status group awarded (hypothesis, `docs/statuses.md`), 44.82% of the 251576 lots that have at least one valid (not rejected) bid have exactly one valid bid; 39452 more lots had no valid bid at all. Tenders still in evaluation are reported separately. This is a risk indicator, not proof: a lot can be single-bid for ordinary reasons.
3. **Very high first bids are common.** 166417 of 864340 bids (19.25%) have a first bid at least 10.0x the estimate; 136496 of those were rejected. The first bid is placed before the live auction, so the `implausible_bid` rule (`docs/flags.md`) looks at the last price instead; implausible bids are not counted as participants.
<!-- pilot-findings:end -->
