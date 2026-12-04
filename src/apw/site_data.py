"""JSON for the static site (``site/``): aggregates only, no buyer or supplier names, no tender codes (the explorer files in ``data/explore/`` are the exception, see ``apw.explore_data``).

    python -m apw.site_data <processed dir> [<out dir>]       # default out dir: site/data
    python -m apw.site_data --check <data dir>                # fails if a file is missing or a key could carry a name

Reads the Parquet tables made by ``python -m apw.build`` through DuckDB and re-uses the lot-level tables of ``apw.flags_sql``,
so every number is the one of ``reports/flags_summary.*``. Shares are computed from integer counts (the counts are in the files too).
Population of all shares: lots of awarded tenders with at least one valid (not rejected, not implausible) bid. A flag is a risk indicator, not proof.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from apw import flags_sql as S
from apw.buyers import load_synonyms
from apw.flags_config import DEFAULT_PATH, load_config
from apw.quality import completeness

MIN_LOTS_PER_ROW = 1000          # a year / type with fewer lots is listed under "not shown", shares of tiny groups mislead
DROP_EDGES = (0, 1, 5, 10, 20, 30, 50)   # winner's price drop below the estimate, percent
DROP_BINS = ("0-1", "1-5", "5-10", "10-20", "20-30", "30-50", "50+")   # ids; the page writes the labels
MIN_TENDERS_PER_YEAR = 100       # implausible-bid shares by year: smaller years are not shown
INCOMPLETE_RATIO = 0.6           # a year with fewer than 60% of the next year's tenders is marked "may be incomplete"
FILES = ("summary.json", "by_year.json", "by_type.json", "price_drop.json", "implausible.json", "completeness.json")
RELEASE_FILE = "release.json"   # written by apw.release_status, not by build()


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 2) if d else None


def _share_row(n, single, elim, sbnd, sb_priced, cheap) -> dict:
    return {"lots": n, "single_bid": single, "single_bid_pct": _pct(single, n),
            "eliminated_to_one": elim, "eliminated_to_one_pct": _pct(elim, n),
            "one_valid_bid_pct": _pct(single + elim, n),
            "single_bid_no_drop": sbnd, "single_bid_no_drop_pct": _pct(sbnd, n),
            "single_bid_no_drop_pct_of_single_bids_with_price": _pct(sbnd, sb_priced),
            "cheaper_rejected": cheap, "cheaper_rejected_pct": _pct(cheap, n)}


_AGG = """count(*), count(*) FILTER (WHERE single), count(*) FILTER (WHERE elim), count(*) FILTER (WHERE sbnd),
         count(*) FILTER (WHERE single AND has_drop), count(*) FILTER (WHERE n_cheap > 0)"""


def _grouped(con, col: str, key: str) -> dict:
    rows, hidden = [], []
    for k, *v in con.execute(f"SELECT {col}, {_AGG} FROM pop GROUP BY 1 ORDER BY 1").fetchall():
        if k is None:
            continue
        if v[0] < MIN_LOTS_PER_ROW:
            hidden.append({key: k, "lots": v[0]})
        else:
            rows.append({key: k, **_share_row(*v)})
    return {"population": "lots of awarded tenders with at least one valid bid", "min_lots_per_row": MIN_LOTS_PER_ROW,
            "rows": rows, "not_shown_too_few_lots": hidden}


def _drop(con) -> dict:
    out = {"population": "awarded lots with a valid first-place bid and a comparable estimate",
           "bins": list(DROP_BINS), "single_bid": None, "competitive": None,
           "definition": {"single_bid": "exactly one real valid bid", "competitive": "two or more valid bids"}}
    case = "CASE " + " ".join(f"WHEN drop_pct < {e} THEN {i}" for i, e in enumerate(DROP_EDGES)) + f" ELSE {len(DROP_EDGES)} END"
    for name, cond in (("single_bid", "single"), ("competitive", "n_valid >= 2")):
        counts = [0] * (len(DROP_BINS) + 1)       # index 0: winning price above the estimate (a handful of lots, not drawn)
        for b, n in con.execute(f"SELECT {case} b, count(*) FROM pop WHERE has_drop AND {cond} GROUP BY 1").fetchall():
            counts[b] = n
        total = sum(counts)
        med = con.execute(f"SELECT median(drop_pct) FROM pop WHERE has_drop AND {cond}").fetchone()[0]
        out[name] = {"lots": total, "lots_above_estimate_not_drawn": counts[0], "counts": counts[1:], "pct": [_pct(c, total) for c in counts[1:]],
                     "median_drop_pct": None if med is None else round(med, 2)}
    return out


def _implausible(con, cfg) -> dict:
    """Aggregates about implausible bids (last price >= ratio x estimate) in awarded tenders. No names, no ids."""
    n_t = con.execute("SELECT count(*) FROM tinfo WHERE grp = 'awarded'").fetchone()[0]
    t_with = con.execute("SELECT count(DISTINCT b.tid) FROM bj b JOIN tinfo t USING (tid) WHERE t.grp = 'awarded' AND b.implausible").fetchone()[0]
    lots_b, lots_with = con.execute("""SELECT count(*), count(*) FILTER (WHERE n_implausible > 0) FROM lotf WHERE grp = 'awarded'""").fetchone()
    nb, ni, nrej, nie = con.execute("""SELECT count(*), count(*) FILTER (WHERE b.implausible), count(*) FILTER (WHERE b.implausible AND b.rejected),
                                              count(*) FILTER (WHERE b.implausible AND b.is_individual_entrepreneur)
                                       FROM bj b JOIN tinfo t USING (tid) WHERE t.grp = 'awarded'""").fetchone()
    rows, hidden = [], []
    for y, n, k, ib in con.execute("""
            SELECT year(t.publish_time), count(DISTINCT t.tid), count(DISTINCT t.tid) FILTER (WHERE b.implausible), count(*) FILTER (WHERE b.implausible)
            FROM tinfo t LEFT JOIN bj b USING (tid) WHERE t.grp = 'awarded' AND t.publish_time IS NOT NULL GROUP BY 1 ORDER BY 1""").fetchall():
        (rows if n >= MIN_TENDERS_PER_YEAR else hidden).append({"year": y, "tenders": n, "with_implausible_bid": k, "pct": _pct(k, n), "implausible_bids": ib})
    per_firm = [c for (c,) in con.execute("""SELECT count(*) FROM bj b JOIN tinfo t USING (tid)
        WHERE t.grp = 'awarded' AND b.implausible AND b.supplier_id IS NOT NULL AND NOT b.is_individual_entrepreneur GROUP BY b.supplier_id ORDER BY 1 DESC""").fetchall()]
    total = sum(per_firm)

    def firms_for(share: float) -> int:
        run = 0
        for i, c in enumerate(per_firm, 1):
            run += c
            if run >= share * total:
                return i
        return 0
    return {"population": "awarded tenders", "ratio": cfg["implausible_bid"]["ratio"],
            "tenders": {"awarded": n_t, "with_implausible_bid": t_with, "pct": _pct(t_with, n_t)},
            "lots": {"with_bids": lots_b, "with_implausible_bid": lots_with, "pct": _pct(lots_with, lots_b)},
            "bids": {"all": nb, "implausible": ni, "pct": _pct(ni, nb), "implausible_rejected_pct": _pct(nrej, ni)},
            "by_year": {"min_tenders_per_row": MIN_TENDERS_PER_YEAR, "rows": rows, "not_shown_too_few_tenders": hidden},
            "concentration": {"companies": len(per_firm), "bids_by_companies": total, "firms_for_50pct_of_bids": firms_for(0.5),
                              "firms_for_90pct_of_bids": firms_for(0.9), "top10_firms_pct_of_bids": _pct(sum(per_firm[:10]), total),
                              "bids_by_individual_entrepreneurs_not_counted_here": nie}}


def build(processed_dir: str | Path, out_dir: str | Path = "site/data", synonyms_path: str | Path | None = "data/buyer_synonyms.csv",
          config: dict | None = None, generated_at: datetime | None = None) -> dict:
    cfg = config if config is not None else load_config(DEFAULT_PATH)
    con = S.connect(processed_dir)
    try:
        S._reference_tables(con, load_synonyms(synonyms_path))
        S._lot_tables(con, cfg)
        con.execute("""CREATE TEMP TABLE pop AS
            SELECT f.*, t.procurement_type AS ptype, year(t.publish_time) AS yr
            FROM lotf f JOIN tenders t USING (tid) WHERE f.grp = 'awarded' AND f.n_valid > 0""")
        total = con.execute(f"SELECT {_AGG} FROM pop").fetchone()
        by_year = _grouped(con, "yr", "year")
        by_type = _grouped(con, "ptype", "type")
        drop = _drop(con)
        implausible = _implausible(con, cfg)
        year_tenders = dict(con.execute("SELECT year(publish_time), count(*) FROM tenders WHERE publish_time IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall())

        n_tenders, n_awarded, n_lots, n_bids, first, last, fetched = con.execute("""
            SELECT (SELECT count(*) FROM tenders), (SELECT count(*) FROM tinfo WHERE grp = 'awarded'),
                   (SELECT count(*) FROM lots), (SELECT count(*) FROM bids),
                   (SELECT min(publish_time) FROM tenders), (SELECT max(publish_time) FROM tenders), (SELECT max(fetched_at) FROM tenders)""").fetchone()
        buyers = con.execute("SELECT count(DISTINCT bkey) FROM tinfo WHERE grp = 'awarded' AND NOT bamb").fetchone()[0]
        by_status = {st: {"tenders": n, "lots": l, "distinct_codes": c} for st, n, l, c in con.execute("""
            SELECT t.status, count(*), coalesce(sum(lc.n), 0), count(DISTINCT t.code)
            FROM tenders t LEFT JOIN (SELECT tid, count(*) n FROM lots GROUP BY tid) lc USING (tid) GROUP BY 1 ORDER BY 2 DESC""").fetchall()}
        comp = completeness(n_tenders, n_lots, cfg.get("site_totals"), {str(k): v for k, v in by_status.items()})
    finally:
        con.close()

    gen = generated_at or datetime.now(timezone.utc)
    stamp = gen.strftime("%Y-%m-%d")
    row = _share_row(*total)
    shown = [r["year"] for r in by_year["rows"]]
    by_year["tenders_by_year_all_statuses"] = {str(y): year_tenders.get(y, 0) for y in sorted(year_tenders)}
    by_year["possibly_incomplete_years"] = [y for y in shown if y + 1 in year_tenders and year_tenders[y] < INCOMPLETE_RATIO * year_tenders[y + 1]]
    summary = {
        "generated_on": stamp,
        "data_fetched_up_to": None if fetched is None else fetched.strftime("%Y-%m-%d"),
        "tenders_published": {"from": None if first is None else first.strftime("%Y-%m-%d"), "to": None if last is None else last.strftime("%Y-%m-%d")},
        "population": "lots of awarded tenders with at least one valid bid",
        "headline": {"one_valid_bid_pct": row["one_valid_bid_pct"], "single_bid_pct": row["single_bid_pct"],
                     "eliminated_to_one_pct": row["eliminated_to_one_pct"], "lots": row["lots"]},
        "flags": {k: row[k] for k in ("single_bid", "single_bid_pct", "eliminated_to_one", "eliminated_to_one_pct", "single_bid_no_drop", "single_bid_no_drop_pct",
                                      "single_bid_no_drop_pct_of_single_bids_with_price", "cheaper_rejected", "cheaper_rejected_pct")},
        "counts": {"tenders": n_tenders, "awarded_tenders": n_awarded, "lots": n_lots, "bids": n_bids, "buyers_awarded_tenders": buyers},
        "thresholds": {k: cfg[k] for k in ("implausible_bid", "single_bid_no_drop")},
        "median_drop_pct": {"single_bid": drop["single_bid"]["median_drop_pct"], "competitive": drop["competitive"]["median_drop_pct"]},
    }
    files = {"summary.json": summary, "by_year.json": by_year, "by_type.json": by_type, "price_drop.json": drop, "implausible.json": implausible, "completeness.json": comp}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if not (out / RELEASE_FILE).exists():   # apw.release_status fills this in; until then the page says "coming soon"
        (out / RELEASE_FILE).write_text(json.dumps({"tag": "data-v2", "published": False, "checked_on": None, "answered": False}, indent=1) + "\n", encoding="utf-8")
    return files


FORBIDDEN_KEYS = {"name", "buyer", "procurer", "supplier", "supplier_name", "supplier_id", "code", "tid", "url", "title", "buyer_name"}


def check(data_dir: str | Path) -> list[str]:
    """Problems found in a site data folder: a missing or broken file, no headline, or a key that could carry a name or an id."""
    problems: list[str] = []

    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                if str(k).lower() in FORBIDDEN_KEYS:
                    problems.append(f"{where}: key {k!r} may carry a name or id")
                walk(v, where)
        elif isinstance(x, list):
            for v in x:
                walk(v, where)

    for f in FILES:
        p = Path(data_dir) / f
        try:
            walk(json.loads(p.read_text(encoding="utf-8")), f)
        except (OSError, ValueError) as e:
            problems.append(f"{f}: {e}")
    try:
        rel = json.loads((Path(data_dir) / RELEASE_FILE).read_text(encoding="utf-8"))
        if not isinstance(rel.get("published"), bool) or not rel.get("tag"):
            problems.append(f"{RELEASE_FILE}: needs a boolean 'published' and a 'tag'")
    except (OSError, ValueError) as e:
        problems.append(f"{RELEASE_FILE}: {e}")
    try:
        if not json.loads((Path(data_dir) / "summary.json").read_text(encoding="utf-8"))["headline"]["lots"] > 0:
            problems.append("summary.json: no lots")
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"summary.json headline: {e}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--check":
        bad = check(args[1])
        print("\n".join(bad) if bad else f"{args[1]}: ok")
        return 1 if bad else 0
    if not 1 <= len(args) <= 2:
        print("usage: python -m apw.site_data <processed dir> [<out dir, default site/data>]   |   python -m apw.site_data --check <data dir>")
        return 2
    out = args[1] if len(args) > 1 else "site/data"
    files = build(args[0], out)
    from apw import explore_data, privacy
    # tenders, lots and bids with names: built for the page, never committed; refuses to run without the masked-ids file and its key
    ex = explore_data.build(args[0], Path(out) / "explore", ids_file=privacy.DEFAULT_IDS_FILE, require_ids=True)
    print(f"explorer data -> {Path(out) / 'explore'}/ (tenders.json {ex['tenders']['bytes'] / 1e6:.2f} MB, {len(ex['shards'])} year shards)")
    if (Path(out).parent / "index.html").exists():
        from apw import site_static
        site_static.write(Path(out).parent)   # keep the English fallback text in index.html in step with the numbers
    h = files["summary.json"]["headline"]
    print(f"{h['one_valid_bid_pct']}% of {h['lots']} lots with one valid bid -> {args[1] if len(args) > 1 else 'site/data'}/ ({', '.join(FILES)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
