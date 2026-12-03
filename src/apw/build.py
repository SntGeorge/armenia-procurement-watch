"""Raw pages -> processed tables (Parquet): one parse of every page, kept up to date incrementally.

    python -m apw.build <raw dir> [<out dir, default data/processed>] [--full]

writes ``tenders.parquet``, ``lots.parquet``, ``bids.parquet`` and ``_build_report.json``. Schema = ``docs/data-model.md``
(the parser's fields, same names), plus ``tenders.fetched_at`` (UTC, from the raw index) and ``bids.row_no`` (order on the page).
Money is DECIMAL(38,8) (exact: the parser reads Decimals, the largest published value has 24 digits, at most 8 decimals; the fresh data has 6),
VAT percent DECIMAL(9,4). Individual entrepreneurs are masked exactly as in the ``apw.parse`` output (name replaced, supplier id empty).

Incremental: a tid is parsed again only if it is new or its ``fetched_at`` in the raw index differs from the one stored in
``tenders.parquet``. A tid whose page later stops answering 200 keeps its stored rows (reported, never deleted silently).
Parquet files are replaced atomically (written to a temp file, then renamed). ``data/processed/`` is git-ignored.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import duckdb

from apw.collect import load_index
from apw.parse import Bid, Lot, Tender, mask_individual_entrepreneurs, parse_file

MONEY = "DECIMAL(38,8)"
PCT = "DECIMAL(9,4)"
MONEY_FIELDS = {"estimated_price", "first_value", "first_price", "last_value", "last_price", "initial_price"}
PCT_FIELDS = {"first_vat_pct", "last_vat_pct"}
INT_FIELDS = {"tid", "lot_no", "place", "supplier_id", "procurer_id", "site_lot_id", "row_no"}
TIME_FIELDS = {"publish_time", "bid_end_time", "auction_time", "clarification_deadline", "start_time", "fetched_at"}
BOOL_FIELDS = {"is_archive", "has_changed_versions", "is_individual_entrepreneur", "rejected"}
MAX_SCALE = 8
NULL = "\\N"
CSV_OPTS = 'FORMAT CSV, HEADER true, DELIMITER \',\', QUOTE \'"\', ESCAPE \'"\', NULL \'' + NULL + '\', AUTO_DETECT false'


def _type(name: str) -> str:
    if name in MONEY_FIELDS:
        return MONEY
    if name in PCT_FIELDS:
        return PCT
    if name in INT_FIELDS:
        return "BIGINT"
    if name in TIME_FIELDS:
        return "TIMESTAMP"
    if name in BOOL_FIELDS:
        return "BOOLEAN"
    return "VARCHAR"


COLUMNS: dict[str, list[str]] = {
    "tenders": list(Tender.model_fields) + ["fetched_at"],
    "lots": list(Lot.model_fields),
    "bids": list(Bid.model_fields) + ["row_no"],
}
ORDER = {"tenders": "tid", "lots": "tid, lot_no", "bids": "tid, lot_no, row_no"}


def schema() -> dict[str, list[tuple[str, str]]]:
    return {t: [(c, _type(c)) for c in cols] for t, cols in COLUMNS.items()}


def _cell(name: str, v) -> str:
    if v is None:
        return NULL
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if v.as_tuple().exponent < -MAX_SCALE:
            raise ValueError(f"{name}={v}: more than {MAX_SCALE} decimals, the schema would round it")
        return format(v, "f")
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    return str(v)


def _utc(text: str) -> datetime:
    d = datetime.fromisoformat(text)
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _q(path: Path | str) -> str:
    return str(path).replace("'", "''")


def _create(con: duckdb.DuckDBPyConnection) -> None:
    for t, cols in schema().items():
        con.execute(f"CREATE TABLE {t} (" + ", ".join(f"{c} {ty}" for c, ty in cols) + ")")


def build(raw_dir: str | Path, out_dir: str | Path = "data/processed", full: bool = False) -> dict:
    raw, out = Path(raw_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    index = load_index(raw)
    paths = {t: out / f"{t}.parquet" for t in COLUMNS}
    con = duckdb.connect()
    _create(con)
    stored: dict[int, datetime] = {}
    if not full and all(p.exists() for p in paths.values()):
        for t, p in paths.items():
            con.execute(f"INSERT INTO {t} BY NAME SELECT * FROM read_parquet('{_q(p)}')")
        stored = {tid: fa for tid, fa in con.execute("SELECT tid, fetched_at FROM tenders").fetchall()}
    todo, missing = [], []
    for tid, row in sorted(index.items()):
        if row["status"] != 200:
            continue
        if not (raw / f"{tid}.html.gz").exists():
            missing.append(tid)
            continue
        fa = _utc(row["fetched_at"])
        if stored.get(tid) != fa:
            todo.append((tid, row, fa))
    kept_not_200 = sum(1 for tid in stored if index.get(tid, {}).get("status") != 200)
    stats = {"tids_in_index": len(index), "rebuilt": len(todo), "new": sum(t[0] not in stored for t in todo),
             "pages_missing_on_disk": len(missing), "stored_tids_not_200_now": kept_not_200, "parse_warnings": 0, "full": full}
    if todo:
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            files = {t: Path(tmp) / f"{t}.csv" for t in COLUMNS}
            fh = {t: files[t].open("w", newline="", encoding="utf-8") for t in COLUMNS}
            w = {t: csv.writer(fh[t]) for t in COLUMNS}
            for t in COLUMNS:
                w[t].writerow(COLUMNS[t])
            try:
                for tid, row, fa in todo:
                    r = parse_file(raw / f"{tid}.html.gz", source_url=row["url"])
                    stats["parse_warnings"] += len(r.warnings)
                    t = r.tender.model_dump()
                    t["tid"] = tid
                    t["fetched_at"] = fa
                    w["tenders"].writerow([_cell(c, t.get(c)) for c in COLUMNS["tenders"]])
                    for lot in r.lots:
                        d = lot.model_dump()
                        d["tid"] = tid
                        w["lots"].writerow([_cell(c, d.get(c)) for c in COLUMNS["lots"]])
                    for n, b in enumerate(mask_individual_entrepreneurs(r.bids), 1):
                        d = b.model_dump()
                        d["tid"] = tid
                        d["row_no"] = n
                        w["bids"].writerow([_cell(c, d.get(c)) for c in COLUMNS["bids"]])
            finally:
                for f in fh.values():
                    f.close()
            con.execute("CREATE TEMP TABLE changed (tid BIGINT)")
            changed = Path(tmp) / "changed.csv"
            changed.write_text("tid\n" + "\n".join(str(t[0]) for t in todo) + "\n", encoding="utf-8")
            con.execute(f"COPY changed FROM '{_q(changed)}' (FORMAT CSV, HEADER true, AUTO_DETECT false)")
            for t in COLUMNS:
                con.execute(f"DELETE FROM {t} WHERE tid IN (SELECT tid FROM changed)")
                con.execute(f"COPY {t} FROM '{_q(files[t])}' ({CSV_OPTS})")
    if todo or not all(p.exists() for p in paths.values()):
        for t, p in paths.items():
            tmpf = p.with_suffix(".parquet.tmp")
            con.execute(f"COPY (SELECT * FROM {t} ORDER BY {ORDER[t]}) TO '{_q(tmpf)}' (FORMAT PARQUET, COMPRESSION ZSTD)")
            os.replace(tmpf, p)
    for t in COLUMNS:
        stats[f"rows_{t}"] = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    stats["built_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (out / "_build_report.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    con.close()
    return stats


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    full = "--full" in args
    args = [a for a in args if a != "--full"]
    if len(args) not in (1, 2):
        print("usage: python -m apw.build <raw dir> [<out dir, default data/processed>] [--full]")
        return 2
    s = build(args[0], args[1] if len(args) == 2 else "data/processed", full)
    print(f"rebuilt {s['rebuilt']} tids ({s['new']} new) of {s['tids_in_index']} in the index; rows: tenders {s['rows_tenders']}, "
          f"lots {s['rows_lots']}, bids {s['rows_bids']}; parse warnings {s['parse_warnings']}; "
          f"pages missing {s['pages_missing_on_disk']}; kept although not 200 now {s['stored_tids_not_200_now']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
