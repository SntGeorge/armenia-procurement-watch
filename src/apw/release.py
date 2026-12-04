"""Files of the data release (tag ``data-v2``): tenders, lots, bids as CSV.gz and Parquet, a README with the fields and the licence, checksums.

    python -m apw.release <processed dir> <out dir> [tag]        # tag defaults to data-v2

The tables are the output of ``python -m apw.build`` and have no flag columns. Before anything is written, ``apw.privacy.check_bids``
checks every participant name again with the current rules (entrepreneur marker, strict "no legal form" rule) and every supplier id
against the hashed ids file (``config/masked_extra_ids.json``, key ``APW_IDS_KEY``); one problem = no release.
Nothing is uploaded: the printed ``gh release create`` command is for the author to run.
"""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from apw import privacy
from apw.build import COLUMNS
from apw.parse import MASKED_NAME

TABLES = ("tenders", "lots", "bids")
LICENSE = "CC BY 4.0"
REPO = "https://github.com/SntGeorge/armenia-procurement-watch"

FIELDS: dict[str, dict[str, str]] = {
    "tenders": {
        "tid": "Sequential tender id on eauction.armeps.am (key).",
        "source_url": "Page the row was parsed from.",
        "is_archive": "True if the page is in the portal's archive section.",
        "code": "Tender code as published. A code can occur in several tenders (re-launches, changed versions).",
        "title": "Tender title as published (English where the portal has it, otherwise Armenian). Early tenders are titled just 'Invitation'.",
        "procurer": "Buyer name as published. The page has no buyer id and spellings vary.",
        "procurer_id": "Buyer id if the page links one (empty in all samples seen).",
        "procurement_type": "Goods, Services or Works.",
        "status": "The portal's own status (Finished, Failed, Changed, Award, Canceled, Published, ...). Exact meanings are not documented by the portal.",
        "publish_time": "Publish time (Armenia local time).",
        "bid_end_time": "Bid end time (local time).",
        "auction_time": "Reverse auction time (local time).",
        "clarification_deadline": "Last time to send a clarification request (local time).",
        "has_changed_versions": "True if the page lists changed versions of the tender.",
        "fetched_at": "When the page was fetched (UTC).",
    },
    "lots": {
        "tid": "Tender id (key with lot_no).",
        "lot_no": "Lot number inside the tender (key).",
        "cpv": "CPV code as published; empty for some lots.",
        "title": "Lot title; empty for some lots.",
        "site_lot_id": "Portal lot id; only on early-stage pages.",
        "initial_price": "Initial price; only on early-stage pages.",
        "initial_currency": "Currency of initial_price.",
        "start_time": "Lot start time; only on early-stage pages.",
        "lot_status": "Lot status; only on early-stage pages.",
    },
    "bids": {
        "tid": "Tender id (key with lot_no and row_no).",
        "lot_no": "Lot number (key).",
        "place": "Place after the reverse auction. Ranking is by value WITHOUT VAT; rejected bids can repeat a place.",
        "supplier_id": "Portal id of the participant: use it as the supplier key. Empty for masked participants.",
        "supplier_name": f"Participant name as published; '{MASKED_NAME}' for individual entrepreneurs and private persons, "
                         f"'{privacy.MASKED_UNNAMED}' for a name that shows no legal form (it may be a private person).",
        "is_test_participant": "True if the name marks a test participant (Տեստ / Test / Тест). Such bids are not counted as participants in any flag.",
        "is_individual_entrepreneur": "True if the name carries an individual-entrepreneur marker (such rows are masked). Names without any marker cannot be recognised.",
        "estimated_price": "Buyer's estimate for the lot, incl. VAT as published.",
        "first_value": "First bid, value without VAT.",
        "first_vat_pct": "VAT percent of the first bid.",
        "first_price": "First bid, price incl. VAT.",
        "last_value": "Last bid after the live auction, value without VAT.",
        "last_vat_pct": "VAT percent of the last bid.",
        "last_price": "Last bid, price incl. VAT. Compare it with the estimate (also incl. VAT).",
        "estimated_currency": "Currency of the estimate (AMD in almost all rows).",
        "first_currency": "Currency of the first bid.",
        "last_currency": "Currency of the last bid. Never compare amounts across currencies.",
        "participant_status": "Raw participant status text; empty = not rejected, 'Rejected' = removed after the auction (the reason is in a protocol PDF we do not collect).",
        "rejected": "True if participant_status is 'Rejected'.",
        "row_no": "Row order inside the page (part of the key).",
    },
}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def readme(tag: str, counts: dict, built: str, publish_range: tuple[str, str], fetched_up_to: str) -> str:
    L = [f"# Armenian public e-auctions: open tables ({tag})", "",
         f"Tenders, lots and bids from the public pages of [eauction.armeps.am](https://eauction.armeps.am/), collected by "
         f"[armenia-procurement-watch]({REPO}). Built {built}; pages fetched up to {fetched_up_to}; tenders published {publish_range[0]} to {publish_range[1]}.", "",
         f"**Licence: {LICENSE}** (https://creativecommons.org/licenses/by/4.0/). Please credit \"armenia-procurement-watch (SntGeorge), data from eauction.armeps.am\". "
         "The source pages are public; this release is a structured copy of what they show.", "",
         "## Files", "", "| file | rows |", "|---|---|"]
    for t in TABLES:
        L.append(f"| `{t}.parquet`, `{t}.csv.gz` | {counts[t]} |")
    L += ["| `SHA256SUMS` | checksums of all files |", "",
          "CSV is UTF-8, comma separated, one header line, gzip-compressed; empty cell = missing value; booleans are `true`/`false`; times are ISO 8601. "
          "Parquet has the same columns and exact decimal money (DECIMAL(38,8)).", "",
          "Keys: `tenders.tid`; `lots (tid, lot_no)`; `bids (tid, lot_no, row_no)`.", "",
          "## What is not here", "",
          "- **No flags or scores.** These are the facts as published. Risk indicators are computed separately (see the repository) and are indicators, not proof.",
          "- **Individual entrepreneurs and private persons are masked** (name replaced, supplier id empty). For now every participant "
          f"whose name shows no legal form (LLC, CJSC, ՍՊԸ, ООО, foundation, ...) is masked too (`{privacy.MASKED_UNNAMED}`): some of them are "
          "companies, but a private person must never be named. Tell us if you find a person's name.",
          "- Linked documents (protocols, invitations, applications) are not included.", "",
          "## Things to know before you use it", "",
          "- Compare an estimate with `last_price` (incl. VAT); places follow `last_value` (without VAT).",
          "- Some bids are far above the estimate (for example 10 times and more) and are almost always rejected. Count them with care when you count bidders.",
          "- A lot appears only if it has bids, so the lot total is probably lower than the portal's own counter (the saved pages list only lots that received bids). "
          "Statuses `Changed`, `Canceled`, `Published` and `Նոր` are re-published versions, cancelled and not-yet-open tenders; one code can appear in several tenders.",
          "- Years before 2021 hold almost no finished tenders with bids, and 2021 may be incomplete.",
          "", "## Fields", ""]
    for t in TABLES:
        L += [f"### {t}", "", "| column | meaning |", "|---|---|"] + [f"| `{c}` | {FIELDS[t][c]} |" for c, _ in _columns(t)] + [""]
    return "\n".join(L)


def _columns(t: str) -> list[tuple[str, str]]:
    from apw.build import schema
    return list(schema()[t])


def build(processed_dir: str | Path, out_dir: str | Path, tag: str = "data-v2", *,
          ids_file: str | Path | None = privacy.DEFAULT_IDS_FILE, require_ids: bool = True) -> dict:
    src, out = Path(processed_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    counts = {}
    try:
        for t in TABLES:
            have = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{src / (t + '.parquet')}')").fetchall()]
            if have != COLUMNS[t]:
                raise ValueError(f"{t}: columns {have} differ from the documented {COLUMNS[t]} (a flag column must not be in the release)")
            missing = [c for c in have if c not in FIELDS[t]]
            if missing:
                raise ValueError(f"{t}: no description for {missing}")
        bids = str(src / "bids.parquet").replace("'", "''")
        problems = privacy.check_bids(con, f"read_parquet('{bids}')", ids_file, require_ids=require_ids)
        if problems:
            raise ValueError("not published: " + "; ".join(problems))
        for t in TABLES:
            q = f"SELECT * FROM read_parquet('{src / (t + '.parquet')}')"
            con.execute(f"COPY ({q}) TO '{out / (t + '.csv.gz')}' (FORMAT CSV, HEADER true, COMPRESSION gzip)")
            con.execute(f"COPY ({q}) TO '{out / (t + '.parquet')}' (FORMAT PARQUET, COMPRESSION ZSTD)")
            counts[t] = con.execute(f"SELECT count(*) FROM read_parquet('{out / (t + '.parquet')}')").fetchone()[0]
        first, last, fetched = con.execute(f"SELECT min(publish_time), max(publish_time), max(fetched_at) FROM read_parquet('{src / 'tenders.parquet'}')").fetchone()
    finally:
        con.close()
    built = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (out / "README.md").write_text(readme(tag, counts, built, (first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d")), fetched.strftime("%Y-%m-%d")), encoding="utf-8")
    names = sorted(p.name for p in out.iterdir() if p.is_file() and p.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_text("".join(f"{_sha256(out / n)}  {n}\n" for n in names), encoding="utf-8")
    return {"counts": counts, "files": names + ["SHA256SUMS"]}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not 2 <= len(args) <= 3:
        print("usage: python -m apw.release <processed dir> <out dir> [tag, default data-v2]")
        return 2
    tag = args[2] if len(args) == 3 else "data-v2"
    r = build(args[0], args[1], tag)
    print(f"{r['counts']} -> {args[1]}/ ({', '.join(r['files'])})")
    print(f"to publish (run it yourself): gh release create {tag} {args[1]}/* --title \"Open data {tag}\" --notes-file {args[1]}/README.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
