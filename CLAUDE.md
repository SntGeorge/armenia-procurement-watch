# CLAUDE.md — armenia-procurement-watch

## What this project is
An open, automatically updated dataset of Armenian public **e-auctions** (eauction.armeps.am),
converted to the **Open Contracting Data Standard (OCDS)**, plus **integrity red flags**
(single bidder, implausible bids, repeat winners, price anomalies).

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
2. `parse` — HTML → normalized tables (tenders, lots, bids, buyers, suppliers) as pydantic models / CSV (DuckDB/Parquet: planned, Stage 6).
3. `ocds` — export OCDS release packages (JSON Lines) to `data/ocds/`.
4. `flags` — red-flag indicators on parsed pages (`src/apw/flags.py`, `flags_extra.py`, thresholds in `config/flags.json`; Cardinal on OCDS: planned, Stage 4-5).
5. `publish` — small CSV/Parquet extracts + summary JSON for a static site (GitHub Pages).

## Red flags (implemented; formulas and caveats in `docs/flags.md`)
- **Implausible bid** (information, not a risk flag): last price (incl. VAT) ≥ 10× the estimate (threshold in config). It replaces the earlier
  "decoy bid" idea (e.g. a bid thousands of times above the estimate): such bids are not counted as participants, and the lot is judged by the real bids only.
- Single bid (one real bid, valid) and "all but one eliminated" (≥ 2 real bids, 1 valid). Headline share = awarded tenders only.
- Cheaper bid rejected (rejected bid cheaper than the best valid one and not above the estimate), one real bidder with no price drop,
  small price drop of the winner with several valid bids.
- Repeat winner (share of a buyer's won lots, with minimum lots and tenders), co-bidding pairs (joint tenders, share, lift).
- Planned: failed tenders re-launched with the same code (candidates already listed in `reports/*_relaunch.csv`).
- Price basis: the estimate is compared with the price including VAT; places on the site follow the value without VAT.
Each flag = documented formula + threshold + caveat ("a flag is a risk signal, not proof").

## Hard rules
- Polite scraping: ≤ 1 request / 1.5–2 s, identify with a clear User-Agent containing a contact,
  exponential backoff on errors, stop on repeated 4xx/5xx. Never bypass any protection.
- Only public pages. Do not download bidders' application ZIPs or personal data.
- **Individual entrepreneurs and private persons: no name and no id anywhere in the repository, tests and fixtures included.**
  (Published data is masked by `apw.privacy`; the masked-ids file holds hashes only; examples in tests use placeholder names.)
- Raw HTML from crawls (`data/raw*/`) is never committed. Commit only processed data that is small enough, otherwise publish as release assets.
  Test samples in `tests/fixtures/` are anonymized pages (`scripts/anonymize_fixtures.py`), never pages as downloaded.
  The pre-commit hook enforces this: `git config core.hooksPath .githooks` once per clone.
- Per-flag exports with buyer or supplier names/ids (`reports/flags_*.csv`, `flags_detail.*`) are never committed: only the aggregate `*_summary` files, until Stage 6.
- Every number in README must be reproducible from code. No hand-typed figures.
- Be careful with wording: "risk indicator", never "corruption" about a specific company.
- No secrets in the repo.

## Stack
- In use: Python 3.11+ (3.10 works), `urllib` from the standard library for fetching, `selectolax` (parsing), `pydantic` (schemas), `pytest`.
  Dependencies: `pyproject.toml` / `requirements.txt` (only selectolax, pydantic, pytest). Ask before adding anything.
- Planned, not in the code yet: `duckdb` / `pandas` / `polars` (tables, Parquet), OCDS 1.1 export validated with `ocdskit` / `lib-cove-ocds`,
  OCP **Cardinal** (`ocdscardinal`, see cardinal.readthedocs.io).
- Automation: GitHub Actions (`site-check`, manual `crawl`, daily `daily`; see `docs/operations.md`); heavy crawling runs on the author's Mac.
  Planned: data-quality checks that open an issue on failure.
- Site: static HTML + small JS charts on GitHub Pages (Stage 6).

## Repo layout
```
src/apw/          collect.py, parse.py, outcomes.py, statuses.py, buyers.py, flags*.py, merge.py, quality.py (ocds.py, checks.py: planned)
tests/            fixtures/ (saved sample pages, *.html.gz), test_parse.py
data/raw/         (git-ignored)
data/processed/   parquet / duckdb
data/ocds/        OCDS JSONL
reports/          notebooks, figures
site/             GitHub Pages
.github/workflows site-check.yml, crawl.yml, daily.yml
data/SOURCES.md   source URLs, licence notes, collection dates
```

## How to work with me (Claude)
- Plan before large changes; show the plan first.
- Start small: parse 20 saved sample pages with tests before any bulk crawl.
- Then crawl a pilot of ~1 000 tids, check data quality, only then the full history.
- After each step: update README with 2–3 findings in plain language.
- Ask before adding a new dependency or data source.
- Replies to Yuri in Russian; code, comments, README in English (short Russian section at end of README).

## Git on the mounted folder
On this mounted folder git loses the executable bit on `scripts/*.sh` (it shows up as `mode change 100755 => 100644`).
Before every commit run `git diff --cached --summary | grep "mode change"` and, if anything shows up, restore 755
(`chmod 755 scripts/*.sh` and `git update-index --chmod=+x scripts/*.sh`) before committing.
