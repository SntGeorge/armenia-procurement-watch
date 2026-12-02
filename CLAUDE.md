# CLAUDE.md — armenia-procurement-watch

## What this project is
An open, automatically updated dataset of Armenian public **e-auctions** (eauction.armeps.am),
converted to the **Open Contracting Data Standard (OCDS)**, plus **integrity red flags**
(single bidder, decoy bids, repeat winners, price anomalies).

Existing Armenian tools (tender-bot, Tendra, armeps monitors) serve *suppliers* (where to bid).
This project serves *transparency*: journalists, NGOs (e.g. Transparency International Armenia),
researchers, auditors. TIAC's 2024 MAPS assessment could not compute competition metrics
(single-bidder share etc.) because no bulk, machine-readable data exists — we fill that gap.

Author: Yuri, data analyst in Yerevan. Not a procurement lawyer: explain terms plainly in README.

## Data source (MVP)
- List pages: `https://eauction.armeps.am/en/public/tender/by_id/{page}/start/{n}/`
- Tender detail: `https://eauction.armeps.am/en/public/tender_details/by_title/1/tid/{tid}/`
  - `tid` is sequential (≈ 1 … 49 000+ as of Dec 2026).
  - Detail page has: code, title, procurer, procurement type, publish / bid end / auction times,
    status, and an HTML **bids table per lot**: lot number, place, participant name,
    estimated price, first bid, last bid (value, VAT, price), participant status (e.g. Rejected).
  - Linked documents (protocol PDF, invitation ZIP, statements DOC) — **out of scope for MVP**.
- Languages: `/en/`, `/hy/`, `/ru/`. Store English text plus Armenian names where English is missing.
- No robots.txt on the site. Still be polite (see rules).
- Known risk: the site is sometimes unreachable (DNS). Collector must retry and resume.

Later sources (not now): armeps.am (open tenders), gnumner / procurement bulletin (documents),
contracts register.

## Pipeline
1. `collect` — fetch detail pages by tid, save raw HTML gzipped to `data/raw/` (git-ignored),
   keep a state file with the last processed tid. Incremental: only new / non-final tenders.
2. `parse` — HTML → normalized tables (tenders, lots, bids, buyers, suppliers) in DuckDB/Parquet.
3. `ocds` — export OCDS release packages (JSON Lines) to `data/ocds/`.
4. `flags` — run red-flag indicators (OCP Cardinal on OCDS + our own SQL for Armenian specifics).
5. `publish` — small CSV/Parquet extracts + summary JSON for a static site (GitHub Pages).

## Red flags — first batch
- Single bidder / single responsive bid per lot (OCP R018-style).
- Decoy bids: bids far above estimate (e.g. > 10× estimated price) — the "[name removed]" pattern.
- Same winner for the same buyer repeatedly (share of buyer's lots won by one supplier).
- Failed tenders (all bids rejected) and re-launched tenders with the same code.
- Price drop from estimate to winning bid; suspiciously small drop with several bidders.
- Bidder pairs that always appear together (co-bidding network).
Each flag = documented formula + threshold + caveat ("a flag is a risk signal, not proof").

## Hard rules
- Polite scraping: ≤ 1 request / 1.5–2 s, identify with a clear User-Agent containing a contact,
  exponential backoff on errors, stop on repeated 4xx/5xx. Never bypass any protection.
- Only public pages. Do not download bidders' application ZIPs or personal data.
  Participants are companies; if an individual entrepreneur (ԱՁ) appears, keep the name as published
  but never build profiles of private persons.
- Raw HTML from bulk crawls (`data/raw/`) is never committed. Commit only processed data that is small enough, otherwise publish as release assets.
  Exception: the hand-picked **test samples** in `tests/fixtures/` (gzipped, `*.html.gz`, ~20-30 pages) are allowed in git.
- Every number in README must be reproducible from code. No hand-typed figures.
- Be careful with wording: "risk indicator", never "corruption" about a specific company.
- No secrets in the repo.

## Stack
- Python 3.11+, `httpx` (or `requests`), `selectolax` or `beautifulsoup4`, `duckdb`, `pandas`/`polars`,
  `pydantic` for schemas, `pytest`.
- OCDS: follow the OCDS 1.1 schema; validate with OCP tools (e.g. `ocdskit`, `lib-cove-ocds`).
- Red flags: OCP **Cardinal** (`ocdscardinal`, see cardinal.readthedocs.io) + SQL in DuckDB.
- Automation: GitHub Actions cron (daily), data-quality checks; open an issue automatically when checks fail.
- Site: static HTML + small JS charts on GitHub Pages.

## Repo layout
```
src/apw/          collect.py, parse.py, ocds.py, flags.py, checks.py
tests/            fixtures/ (saved sample pages, *.html.gz), test_parse.py
data/raw/         (git-ignored)
data/processed/   parquet / duckdb
data/ocds/        OCDS JSONL
reports/          notebooks, figures
site/             GitHub Pages
.github/workflows daily.yml
data/SOURCES.md   source URLs, licence notes, collection dates
```

## How to work with me (Claude)
- Plan before large changes; show the plan first.
- Start small: parse 20 saved sample pages with tests before any bulk crawl.
- Then crawl a pilot of ~1 000 tids, check data quality, only then the full history.
- After each step: update README with 2–3 findings in plain language.
- Ask before adding a new dependency or data source.
- Replies to Yuri in Russian; code, comments, README in English (short Russian section at end of README).
