# Operations: crawling, storage, automation

How the data is collected and kept. Rules for being polite to the site are in `CLAUDE.md`; this file is the practical side.

## Rate and throttle (all crawlers)
- Request starts are at least 1.5 s apart **in total** (`--delay`), however many workers (`--workers`, default 2) run; extra workers only overlap the waiting.
- Back to the base pause after 20 good responses in a row; slower only after errors / 5xx; request timeout 40 s.
- Slow-site governor (Mac crawls): p90 latency of the last 50 requests above 10 s -> 1 worker and 3 s interval; below 7 s -> back to normal. After 15 minutes in that slow mode it tries normal again on its own (and returns to slow when the next 50 requests have p90 above 10 s).
- The collector stops on HTTP 401/403/407/429 (exit 3), exits 1 when tids failed after retries, and resumes from `_index.jsonl`.
- A `progress:` line is printed every 50 pages (timeout share, server latency vs our own wait). Run with `PYTHONUNBUFFERED=1` to see it live.

## Where the raw pages live
- Raw HTML is gzipped in `data/raw/` or `~/apw-data/raw-en` (the merged main store on the Mac; the older Mac-only copy is `~/apw-data/raw-old-mac`) (git-ignored, never committed). The repo sits on a synced Desktop, so large stores go outside iCloud: `~/apw-data`.
- Cloud copy: the release asset `raw-data/raw.tar.enc` (release title "raw-data (encrypted crawl store)"), an AES-256-CBC (`openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt`; archives saved before Dec 4 2026 used 10 000 iterations and are still read) encrypted tar, written crash-safely by `scripts/store.sh` (encrypt and check that it decrypts back, upload `raw-next.tar.enc`, delete the old asset, rename; refuses to upload fewer pages than were restored). The password is the environment variable `RAW_STORE_KEY`: the GitHub Actions secret of the same name for the workflows, `export RAW_STORE_KEY=...` for `merge_store.sh`. **Without the key the archive cannot be restored: keep a copy of it outside GitHub.** A fresh start is refused while the release already holds a store.
- Transition from the old plain `raw.tar`: if no `.enc` asset exists, `restore` uses the plain archive once; the first successful encrypted save deletes the plain `raw.tar` (and `raw-next.tar`) from the release. Earlier downloads of the public `raw.tar` cannot be recalled.
- Masking of published data (`apw.privacy`): an entrepreneur marker in the name, the hashed ids file `config/masked_extra_ids.json` (committed; HMAC-SHA256 of supplier ids, never plain ids) and, for now, the strict rule "a name without any legal form is masked". The ids file is read with the secret `APW_IDS_KEY` (GitHub Actions secret for `pages`, `export APW_IDS_KEY=...` locally); `apw.build` (CLI), `apw.release` and the explorer refuse to run without the file and the key. Refresh the file after the hy/ru crawls grow: `python -m apw.build ~/apw-data/raw-en data/processed --full --hy-raw ~/apw-data/raw-hy --ru-raw ~/apw-data/raw-ru`, then commit `config/masked_extra_ids.json`.
- Set up the key once: `openssl rand -base64 32 | tee ~/raw_store_key.txt | gh secret set RAW_STORE_KEY --repo SntGeorge/armenia-procurement-watch` (then move the file to a password manager and delete it from disk).
- Merge a Mac store with the release archive by tid (the fresher `fetched_at` wins, page counts are checked): `scripts/merge_store.sh --no-upload` first, then without the flag to upload.

## Mac crawls (the heavy work)
The site answers in 4-7 s on its own, but GitHub-hosted runners mostly get timeouts, so the full history is crawled on the Mac.
- `scripts/mac_crawl.sh start [from to]`, `status`, `stop`: a launchd agent per range; code copy, venv and logs in `~/apw-data` (log `crawl.log`); no upload.
- Armenian and Russian versions (titles, buyers, participant names only; numbers, dates and statuses stay from the English pages): `python -m apw.collect --lang hy|ru [--index-from data/raw] [--out data/raw-<lang>] [--start N --end M]` requests `/hy/` or `/ru/` pages only for tids that answered HTTP 200 in the English `_index.jsonl` (recent tids first), into a separate store, with the same 1.5 s pace, 2 workers and slow-site governor. `scripts/mac_crawl.sh start-lang hy|ru [--index-from DIR]` (index default `~/apw-data/raw-en`) runs it as its own launchd agent (store `~/apw-data/raw-hy` or `raw-ru`, log `crawl-lang-hy.log` or `crawl-lang-ru.log`, markers `DONE-lang-*` and `STOP_FATAL-lang-*`); `stop-lang`, and `status` lists the language crawls with their progress next to the range crawls. Run `start-lang` again after more English pages arrive: it resumes and takes the new tids. Each agent is its own process with its own rate limit, so a language crawl running next to a range crawl doubles the request rate: start them one after another if in doubt. `apw.lang_names` reads those pages (`parse_names_file(path, "hy"|"ru")`) and masks individual entrepreneurs (`ԱՁ`, `Ա/Ձ`, `И/П`, `ИП`, `I/E` and the words) with `mask_names`. The parser is tested on the English fixture re-labelled in hy/ru; check it on a few real pages before the full crawl.
- Ranges used: tids 1-32999 and 33000-49200 (two agents, overlap is refused). It restarts after errors (KeepAlive, 300 s throttle) and stops for good only after a 401/403/429-type answer (`STOP_FATAL` marker); `DONE` marks a finished range.

## GitHub Actions
- `site-check`: one request to the site, prints a verdict (reachable from the runner or not).
- `crawl` (manual only): chunks of up to 330 minutes, re-dispatches itself (switch `chain`); `budget_minutes` below 60 never chains; `fresh_start` only for the very first run; aborts if the store cannot be restored.
- `daily` (06:40 Yerevan): incremental update, requires `_full_done`, commits `reports/latest.md/json/_relaunch.csv`.
  The update (1) looks for new tids after the last tid that has a page; tids answered 404 in that tail are asked again, because new tenders appear there;
  (2) re-fetches tenders that can still change; (3) **rotation**: re-fetches `rotation_final_tids` (`config/collect.json`, default 300; `--rotation N` overrides) tenders with a final status,
  the longest-unchecked first (by `fetched_at`), so over time every tender is looked at again. All three steps share one time budget; rotation is the last and is skipped when the budget is used up.
  The quality report counts status changes OUT of final statuses (it must stay 0; if not, the assumption "final tenders do not change" is wrong).
- All workflows set `PYTHONPATH=src` and `PYTHONUNBUFFERED=1` and share the concurrency group `raw-data-store`, so none touches the store while another runs.
- Open decision: where `daily` should live, because the cloud runner often times out on this site (see the ROADMAP, Stage 3).

## Processed tables and SQL flags
After a merge: `python -m apw.build <raw dir> data/processed` (incremental, ~30 s for 24k pages; `--full` to rebuild),
then `python -m apw.flags_sql data/processed reports/flags`. Output is the same as `python -m apw.flags <raw dir> reports/flags`.

## Web page (GitHub Pages)
`site/` is plain HTML + JS + small JSON (no build step). `python -m apw.site_data data/processed site/data` rebuilds the JSON; `python -m apw.site_data --check site/data`
fails if a file is missing or a key could carry a name. The workflow `pages.yml` runs after `daily` succeeds (and by hand): restore the raw store, `apw.build`, `apw.site_data`, deploy.
Before the first deploy set Settings -> Pages -> Source = "GitHub Actions". To look at the page locally: `cd site && python -m http.server`.

## Local alternatives
- Full history in the background: `./scripts/run_full_crawl.sh` (log `logs/full_crawl.log`, stop with `--stop`).
- Daily update on a Mac: `./scripts/install_launchd.sh` (06:40, runs at wake-up), remove with `--remove`; log `logs/daily.log`, report `reports/latest.md`.

## Site languages and data release

- Page texts: `site/i18n/{en,hy,ru}.json`; `pytest tests/test_i18n.py` keeps keys and placeholders identical. Remove the "machine translation" note of the Armenian page by setting `hy_machine_translation_note` to `false` in `site/config.json`.
- Pages needs Settings > Pages > Source = "GitHub Actions" (workflow `pages.yml`, runs after `daily`).
- Data release: `python -m apw.release data/processed release/data-v2 data-v2` builds CSV.gz + Parquet + README + SHA256SUMS (it refuses to run if a flag column is present or an individual entrepreneur is not masked) and prints the `gh release create` command.
- After publishing the release, re-run the `pages` workflow by hand (Actions > pages > Run workflow): `apw.release_status` asks GitHub whether `data-v2` exists and the "coming soon" text becomes the link. A failed check keeps the previous answer; without one the page says "coming soon".
- `python -m apw.site_static --check site` fails if `index.html` is out of step with `en.json` and `site/data` (a test does the same).

## Explorer data

- `python -m apw.site_data data/processed site/data` also builds `site/data/explore/` (`apw.explore_data`): `tenders.json` (column-wise, dictionary-encoded, about 5 MB / 0.8 MB gzipped for 36.6 thousand tenders) and `lots_bids_<first-tid>.json` shards (50 files, each a range of consecutive tender ids, about 0.2 MB gzipped; `shards.json` maps id ranges to files and the page loads only the shard of the opened tender). `SHARD_TARGET_BYTES` in `apw.explore_data` sets the shard size. Pages serves them gzip-compressed.
- The folder has names and is git-ignored: only the `pages` workflow produces it, from the raw store. `python -m apw.explore_data --check site/data/explore` fails on a column name that sounds like a judgement (flag, risk, implausible, single...), an unmasked individual entrepreneur, or `tenders.json` above 6 MB. If the size limit is hit, shorten titles or split the file.
- Columns: tid, code, buyer, title, type, status, published, n_lots, currency, sum_estimate, n_lots_one_valid_bid ("valid" = not rejected). Estimates come from the bid tables (a lot nobody bid on has none unless the lot row has an initial price); several currencies in one tender leave the sum empty.

## Masking people who are not marked as entrepreneurs in English

After a language crawl, `python -m apw.build ~/apw-data/raw-en data/processed --hy-raw ~/apw-data/raw-hy [--ru-raw ~/apw-data/raw-ru]` masks, beyond the English page:
- a supplier with an individual-entrepreneur marker (`ԱՁ`, `И/П`, ...) in its hy or ru name;
- a supplier none of whose Armenian names shows an organisation (a legal form such as ՍՊԸ, ՓԲԸ, ԲԲԸ, ՀԿ, ՊՈԱԿ, ՀՈԱԿ, LLC, CJSC; an organisation word such as հիմնադրամ, ընկերություն, համալսարան; or guillemets/quotes): treated as a private person. One Armenian name with a form makes it an organisation. A supplier that appears in no hy page is not decided by this rule.

Masked bids get the entrepreneur flag, the name `[individual entrepreneur]` and no supplier id, in tables from earlier builds as well. `reports/person_review.csv` (git-ignored) lists the private-person cases (supplier id, hy/ru/English name, bids, tenders) for a spot check. The supplier ids are saved in `<out>/masked_extra_ids.json` (no names) and read again by later builds without `--hy-raw`, so a daily update keeps the masks. The GitHub pages build has no hy/ru store: until that file is supplied to it (for example as a release asset), the published tables only get this masking from a local build.
