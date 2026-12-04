"""Data for the explorer page (``site/explore.html``): facts as published by the portal, no flags, no risk labels.

    python -m apw.explore_data <processed dir> [<out dir, default site/data/explore>]
    python -m apw.explore_data --check <explore dir>

Files (JSON, UTF-8, compact; GitHub Pages serves them gzip-compressed):
  tenders.json              one entry per tender, column-wise (``data[column][i]``), text values dictionary-encoded
  shards.json               list of the shard files: [[first tid, last tid, file], ...] (tender ids ascending, no overlap)
  lots_bids_<first tid>.json  lots and bids of a run of tenders, packed by tender id to about SHARD_TARGET_BYTES (roughly 0.2 MB gzipped),
                            fetched when a tender is opened; a tender with no lots is simply absent from its shard

These files carry buyer and supplier names, so they are NOT committed: the ``pages`` workflow builds them and publishes them with the page
(``site/data/explore/`` is git-ignored). Participants are masked in the Parquet tables by ``apw.build`` (``apw.privacy``: entrepreneur
marker, hashed ids file, strict "no legal form" rule); ``build`` runs ``privacy.check_bids`` and refuses to write anything if one is not,
and ``check`` looks at every published name again in the finished files.
Money: ``value`` is the last bid without VAT, ``price`` the last bid with VAT. "Valid bid" in ``n_lots_one_valid_bid`` means a bid
that was not rejected (a count of lots with exactly one such bid); it is a count of facts, not a judgement.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import duckdb

from apw import privacy
from apw.parse import _INDIVIDUAL, MASKED_NAME  # noqa: F401  (re-exported for older callers)

TENDER_COLUMNS = ("tid", "code", "buyer", "title", "type", "status", "published", "n_lots", "currency", "sum_estimate", "n_lots_one_valid_bid")
ENCODED = {"buyer": "buyers", "title": "titles", "type": "types", "status": "statuses", "currency": "currencies"}   # column -> dictionary key
BID_FIELDS = ("name", "place", "value", "vat_pct", "price", "rejected")      # name = index into the shard's "names"
LOT_FIELDS = ("lot_no", "title", "cpv", "estimate", "currency", "bids")      # currency = index into the shard's "currencies"
MAX_TENDERS_BYTES = 6 * 1024 * 1024
SHARD_TARGET_BYTES = 1_300_000     # per shard file before gzip (gzip makes it about 6x smaller: ~0.2 MB, 1-2 s on a slow 4G connection)
MAX_SHARD_BYTES = 3 * 1024 * 1024  # a shard above this is only allowed when it holds a single (huge) tender
WINDOW = 2000                      # tender ids read from DuckDB at a time (memory)
INDEX = "shards.json"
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


def _window_entries(con, src: Path, lo: int, hi: int) -> dict[int, list]:
    """Lots of the tenders with lo <= tid < hi as {tid: [[lot_no, title, cpv, estimate, currency, [bid, ...]], ...]}; names and currencies still as text."""
    lots = con.execute(f"""SELECT tid, lot_no, title, cpv, initial_price, initial_currency FROM read_parquet('{src / 'lots.parquet'}')
                           WHERE tid >= {lo} AND tid < {hi} ORDER BY tid, lot_no""").fetchall()
    bids = con.execute(f"""SELECT tid, lot_no, supplier_name, place, last_value, last_vat_pct, last_price, rejected, estimated_price, estimated_currency
                           FROM read_parquet('{src / 'bids.parquet'}') WHERE tid >= {lo} AND tid < {hi} ORDER BY tid, lot_no, place NULLS LAST, row_no""").fetchall()
    by_lot: dict[tuple, list] = {}
    est: dict[tuple, tuple] = {}
    for tid, lot_no, name, place, value, vat, price, rejected, e, ecur in bids:
        by_lot.setdefault((tid, lot_no), []).append([name, place, _num(value), _num(vat, 4), _num(price), int(bool(rejected))])
        if e is not None and (tid, lot_no) not in est:
            est[(tid, lot_no)] = (_num(e), ecur)
    out: dict[int, list] = {}
    for tid, lot_no, title, cpv, ip, icur in lots:
        e, cur = est.get((tid, lot_no), (_num(ip), icur))
        out.setdefault(tid, []).append([lot_no, title, cpv, e, cur, by_lot.get((tid, lot_no), [])])
    return out


def _write_shard(out: Path, run: list) -> tuple[int, int, str, int]:
    """run = [(tid, lots), ...] -> lots_bids_<first tid>.json with the participant names and currencies dictionary-encoded."""
    names, npos = _index([b[0] for _, lots in run for lot in lots for b in lot[5]])
    currencies, cpos = _index([lot[4] for _, lots in run for lot in lots])
    tenders = {}
    for tid, lots in run:
        tenders[str(tid)] = [[lot[0], lot[1], lot[2], lot[3], cpos.get(lot[4]), [[npos.get(b[0]), *b[1:]] for b in lot[5]]] for lot in lots]
    name = f"lots_bids_{run[0][0]:06d}.json"
    size = _dump(out / name, {"first": run[0][0], "last": run[-1][0], "lot_fields": list(LOT_FIELDS), "bid_fields": list(BID_FIELDS),
                              "names": names, "currencies": currencies, "tenders": tenders})
    return run[0][0], run[-1][0], name, size


def _shards(con, src: Path, out: Path) -> dict:
    top = con.execute(f"SELECT coalesce(max(tid), 0) FROM read_parquet('{src / 'tenders.parquet'}')").fetchone()[0]
    index, sizes, run, run_bytes = [], {}, [], 0

    def flush():
        nonlocal run, run_bytes
        if run:
            first, last, name, size = _write_shard(out, run)
            index.append([first, last, name]); sizes[name] = size
        run, run_bytes = [], 0

    for lo in range(0, int(top) + 1, WINDOW):
        for tid, lots in sorted(_window_entries(con, src, lo, lo + WINDOW).items()):
            size = len(json.dumps(lots, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if run and run_bytes + size > SHARD_TARGET_BYTES:
                flush()
            run.append((tid, lots)); run_bytes += size
    flush()
    _dump(out / INDEX, {"target_bytes": SHARD_TARGET_BYTES, "shards": index})
    return sizes


def build(processed_dir: str | Path, out_dir: str | Path = "site/data/explore", *,
          ids_file: str | Path | None = None, require_ids: bool = False) -> dict:
    """``site_data.main`` (the pages workflow) calls this with the committed ids file and ``require_ids=True``."""
    src, out = Path(processed_dir), Path(out_dir)
    con = duckdb.connect()
    try:
        bids = str(src / "bids.parquet").replace("'", "''")
        problems = privacy.check_bids(con, f"read_parquet('{bids}')", ids_file, require_ids=require_ids)
        if problems:
            raise ValueError("explorer data not built: " + "; ".join(problems))
        out.mkdir(parents=True, exist_ok=True)
        for old in list(out.glob("lots_bids_*.json")):   # shards of an earlier build must not stay published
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
    try:
        listed = json.loads((d / INDEX).read_text(encoding="utf-8"))["shards"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"{INDEX}: {e}")
        listed = []
    if not listed:
        problems.append("no shard listed in shards.json")
    on_disk = {p.name for p in d.glob("lots_bids_*.json")}
    if on_disk != {f for _, _, f in listed}:
        problems.append(f"shard files and {INDEX} differ: {sorted(on_disk ^ {f for _, _, f in listed})}")
    if any(a[0] > a[1] or (i and listed[i - 1][1] >= a[0]) for i, a in enumerate(listed)):
        problems.append(f"{INDEX}: tender id ranges are not ascending and disjoint")
    for first, last, name in listed:
        p = d / name
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            problems.append(f"{name}: {e}")
            continue
        if tuple(doc.get("lot_fields", ())) != LOT_FIELDS or tuple(doc.get("bid_fields", ())) != BID_FIELDS:
            problems.append(f"{name}: fields differ from the documented lot/bid fields")
        if p.stat().st_size > MAX_SHARD_BYTES and len(doc.get("tenders", {})) > 1:
            problems.append(f"{name}: {p.stat().st_size} bytes, above {MAX_SHARD_BYTES} with more than one tender")
        ids = [int(k) for k in doc.get("tenders", {})]
        if ids and (min(ids) < first or max(ids) > last):
            problems.append(f"{name}: tender ids outside its range in {INDEX}")
        bad = [n for n in doc.get("names", []) if privacy.mask_reason(n) == "entrepreneur"]
        if bad:
            problems.append(f"{name}: {len(bad)} participant names look like individual entrepreneurs and are not masked")
        bad = [n for n in doc.get("names", []) if privacy.mask_reason(n) == "no_legal_form"]
        if bad:
            problems.append(f"{name}: {len(bad)} participant names show no legal form and are not masked (strict rule)")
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
    sizes = list(res["shards"].values())
    print(f"tenders.json: {res['tenders']['tenders']} tenders, {res['tenders']['bytes'] / 1e6:.2f} MB; {len(sizes)} shards, "
          f"{min(sizes) / 1e6:.2f}-{max(sizes) / 1e6:.2f} MB each (median {sorted(sizes)[len(sizes) // 2] / 1e6:.2f} MB), {sum(sizes) / 1e6:.1f} MB in all")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
