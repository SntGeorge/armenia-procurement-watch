"""Data for the explorer page (``site/explore.html``): facts as published by the portal, no flags, no risk labels.

    python -m apw.explore_data <processed dir> [<out dir, default site/data/explore>]
    python -m apw.explore_data --check <explore dir>

Files (JSON, UTF-8, compact; GitHub Pages serves them gzip-compressed):
  tenders.json              one entry per tender, column-wise (``data[column][i]``), text values dictionary-encoded
  lots_bids_<year>.json     lots and the bids of the tenders published in that year (``unknown`` = no publish time), loaded on demand

These files carry buyer and supplier names, so they are NOT committed: the ``pages`` workflow builds them and publishes them with the page
(``site/data/explore/`` is git-ignored). Individual entrepreneurs are already masked in the Parquet tables (name replaced, no supplier id);
``build`` refuses to run if one is not, and ``check`` looks for unmasked ones again in the finished files.
Money: ``value`` is the last bid without VAT, ``price`` the last bid with VAT. "Valid bid" in ``n_lots_one_valid_bid`` means a bid
that was not rejected (a count of lots with exactly one such bid); it is a count of facts, not a judgement.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import duckdb

from apw.parse import _INDIVIDUAL, MASKED_NAME

TENDER_COLUMNS = ("tid", "code", "buyer", "title", "type", "status", "published", "n_lots", "currency", "sum_estimate", "n_lots_one_valid_bid")
ENCODED = {"buyer": "buyers", "title": "titles", "type": "types", "status": "statuses", "currency": "currencies"}   # column -> dictionary key
BID_FIELDS = ("name", "place", "value", "vat_pct", "price", "rejected")      # name = index into the shard's "names"
LOT_FIELDS = ("lot_no", "title", "cpv", "estimate", "currency", "bids")      # currency = index into the shard's "currencies"
MAX_TENDERS_BYTES = 6 * 1024 * 1024
# words that would mean a judgement; none of them may appear in any column or field name of the explorer files
JUDGEMENT_WORDS = ("flag", "risk", "implausible", "single", "decoy", "junk", "suspicious", "eliminated", "cheaper", "anomal", "red_")


def _num(v, digits: int = 2):
    return None if v is None else round(float(v), digits)


def _dump(path: Path, doc) -> int:
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    path.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


def _index(values: list) -> tuple[list, dict]:
    uniq = sorted({v for v in values if v is not None})
    return uniq, {v: i for i, v in enumerate(uniq)}


def _tenders(con, src: Path, out: Path) -> dict:
    rows = con.execute(f"""
        WITH lot AS (
          SELECT l.tid, l.lot_no,
                 coalesce(max(b.estimated_price), any_value(l.initial_price)) AS est,
                 coalesce(any_value(b.estimated_currency), any_value(l.initial_currency)) AS cur,
                 count(b.place) FILTER (WHERE NOT b.rejected) AS n_ok
          FROM read_parquet('{src / 'lots.parquet'}') l
          LEFT JOIN read_parquet('{src / 'bids.parquet'}') b ON b.tid = l.tid AND b.lot_no = l.lot_no
          GROUP BY l.tid, l.lot_no),
        agg AS (
          SELECT tid, count(*) AS n_lots, count(*) FILTER (WHERE n_ok = 1) AS n_one,
                 count(DISTINCT cur) AS n_cur, any_value(cur) AS cur, sum(est) AS total
          FROM lot GROUP BY tid)
        SELECT t.tid, t.code, t.procurer, t.title, t.procurement_type, t.status, CAST(t.publish_time AS DATE),
               coalesce(a.n_lots, 0), CASE WHEN a.n_cur > 1 THEN 'mixed' ELSE a.cur END,
               CASE WHEN a.n_cur = 1 THEN a.total END, coalesce(a.n_one, 0)
        FROM read_parquet('{src / 'tenders.parquet'}') t LEFT JOIN agg a USING (tid)
        ORDER BY t.publish_time DESC NULLS LAST, t.tid DESC""").fetchall()
    cols = {c: [r[i] for r in rows] for i, c in enumerate(TENDER_COLUMNS)}
    dicts = {}
    for col, key in ENCODED.items():
        dicts[key], pos = _index(cols[col])
        cols[col] = [None if v is None else pos[v] for v in cols[col]]
    cols["published"] = [None if d is None else d.isoformat() for d in cols["published"]]
    cols["sum_estimate"] = [_num(v) for v in cols["sum_estimate"]]
    doc = {"n": len(rows), "columns": list(TENDER_COLUMNS), **dicts, "data": cols}
    size = _dump(out / "tenders.json", doc)
    if size > MAX_TENDERS_BYTES:
        raise ValueError(f"tenders.json is {size} bytes, the limit is {MAX_TENDERS_BYTES}")
    return {"tenders": len(rows), "bytes": size}


def _shards(con, src: Path, out: Path) -> dict:
    years = [r[0] for r in con.execute(f"SELECT DISTINCT year(publish_time) FROM read_parquet('{src / 'tenders.parquet'}') ORDER BY 1 NULLS LAST").fetchall()]
    sizes = {}
    for y in years:
        cond = "t.publish_time IS NULL" if y is None else f"year(t.publish_time) = {int(y)}"
        lots = con.execute(f"""SELECT l.tid, l.lot_no, l.title, l.cpv, l.initial_price, l.initial_currency
                               FROM read_parquet('{src / 'lots.parquet'}') l JOIN read_parquet('{src / 'tenders.parquet'}') t USING (tid)
                               WHERE {cond} ORDER BY l.tid, l.lot_no""").fetchall()
        bids = con.execute(f"""SELECT b.tid, b.lot_no, b.supplier_name, b.place, b.last_value, b.last_vat_pct, b.last_price, b.rejected,
                                      b.estimated_price, b.estimated_currency
                               FROM read_parquet('{src / 'bids.parquet'}') b JOIN read_parquet('{src / 'tenders.parquet'}') t USING (tid)
                               WHERE {cond} ORDER BY b.tid, b.lot_no, b.place NULLS LAST, b.row_no""").fetchall()
        names, npos = _index([b[2] for b in bids])
        cur_values = {b[9] for b in bids if b[9]} | {l[5] for l in lots if l[5]}
        currencies, cpos = _index(list(cur_values))
        by_lot: dict[tuple, list] = {}
        est: dict[tuple, tuple] = {}
        for tid, lot_no, name, place, value, vat, price, rejected, e, ecur in bids:
            by_lot.setdefault((tid, lot_no), []).append([npos[name] if name is not None else None, place, _num(value), _num(vat, 4), _num(price), int(bool(rejected))])
            if e is not None and (tid, lot_no) not in est:
                est[(tid, lot_no)] = (_num(e), cpos.get(ecur))
        tenders: dict[str, list] = {}
        for tid, lot_no, title, cpv, ip, icur in lots:
            e, c = est.get((tid, lot_no), (_num(ip), cpos.get(icur)))
            tenders.setdefault(str(tid), []).append([lot_no, title, cpv, e, c, by_lot.get((tid, lot_no), [])])
        key = "unknown" if y is None else str(int(y))
        sizes[key] = _dump(out / f"lots_bids_{key}.json", {"year": key, "lot_fields": list(LOT_FIELDS), "bid_fields": list(BID_FIELDS),
                                                            "names": names, "currencies": currencies, "tenders": tenders})
    return sizes


def build(processed_dir: str | Path, out_dir: str | Path = "site/data/explore") -> dict:
    src, out = Path(processed_dir), Path(out_dir)
    con = duckdb.connect()
    try:
        leak = con.execute(f"""SELECT count(*) FROM read_parquet('{src / 'bids.parquet'}')
                               WHERE is_individual_entrepreneur AND (supplier_id IS NOT NULL OR supplier_name <> '{MASKED_NAME}')""").fetchone()[0]
        if leak:
            raise ValueError(f"{leak} individual-entrepreneur bids are not masked")
        out.mkdir(parents=True, exist_ok=True)
        for old in list(out.glob("lots_bids_*.json")):   # a year that disappeared must not stay published
            old.unlink()
        t = _tenders(con, src, out)
        shards = _shards(con, src, out)
    finally:
        con.close()
    return {"tenders": t, "shards": shards}


def check(explore_dir: str | Path) -> list[str]:
    """Problems: a missing or oversized file, a judgement-like field name, a field outside the documented set, an unmasked individual entrepreneur."""
    d, problems = Path(explore_dir), []
    try:
        tenders = json.loads((d / "tenders.json").read_text(encoding="utf-8"))
        if tuple(tenders["columns"]) != TENDER_COLUMNS or set(tenders["data"]) != set(TENDER_COLUMNS):
            problems.append(f"tenders.json: columns {tenders['columns']} differ from the documented {list(TENDER_COLUMNS)}")
        if (d / "tenders.json").stat().st_size > MAX_TENDERS_BYTES:
            problems.append(f"tenders.json is larger than {MAX_TENDERS_BYTES} bytes")
        if len({len(v) for v in tenders["data"].values()}) != 1:
            problems.append("tenders.json: columns have different lengths")
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"tenders.json: {e}")
        tenders = None
    shards = sorted(d.glob("lots_bids_*.json"))
    if not shards:
        problems.append("no lots_bids_<year>.json shard")
    for p in shards:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            problems.append(f"{p.name}: {e}")
            continue
        if tuple(doc.get("lot_fields", ())) != LOT_FIELDS or tuple(doc.get("bid_fields", ())) != BID_FIELDS:
            problems.append(f"{p.name}: fields differ from the documented lot/bid fields")
        bad = [n for n in doc.get("names", []) if _INDIVIDUAL.search(n) and n != MASKED_NAME]
        if bad:
            problems.append(f"{p.name}: {len(bad)} participant names look like individual entrepreneurs and are not masked")
    all_names = list(TENDER_COLUMNS) + list(BID_FIELDS) + list(LOT_FIELDS)
    for w in JUDGEMENT_WORDS:
        hit = [n for n in all_names if w in n]
        if hit:
            problems.append(f"field names with a judgement word {w!r}: {hit}")
    return problems


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if len(a) == 2 and a[0] == "--check":
        bad = check(a[1])
        print("\n".join(bad) if bad else f"{a[1]}: ok")
        return 1 if bad else 0
    if not 1 <= len(a) <= 2:
        print(__doc__)
        return 2
    res = build(a[0], a[1] if len(a) > 1 else "site/data/explore")
    print(f"tenders.json: {res['tenders']['tenders']} tenders, {res['tenders']['bytes'] / 1e6:.2f} MB; shards: "
          + ", ".join(f"{k} {v / 1e6:.1f} MB" for k, v in res["shards"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
