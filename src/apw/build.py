"""Raw pages -> processed tables (Parquet): one parse of every page, kept up to date incrementally.

    python -m apw.build <raw dir> [<out dir, default data/processed>] [--full]

writes ``tenders.parquet``, ``lots.parquet``, ``bids.parquet`` and ``_build_report.json``. Schema = ``docs/data-model.md``
(the parser's fields, same names), plus ``tenders.fetched_at`` (UTC, from the raw index) and ``bids.row_no`` (order on the page).
Money is DECIMAL(38,8) (exact: the parser reads Decimals, the largest published value has 24 digits, at most 8 decimals; the fresh data has 6),
VAT percent DECIMAL(9,4). Masking (``apw.privacy``), applied to EVERY row on every build, so rows kept from an earlier build follow
the current rules too: individual entrepreneurs (marker in the name, or in the hy/ru name via the ids file) and private persons
(ids file) -> name replaced, supplier id empty; strict rule: a name without any legal form -> ``privacy.MASKED_UNNAMED``, no id.
The CLI refuses to build without the ids file (``config/masked_extra_ids.json``, hashed ids, key ``APW_IDS_KEY``) unless
``--allow-no-ids`` is given (local experiments only: the output must not be published).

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

from apw import privacy
from apw.collect import load_index
from apw.parse import MASKED_NAME, Bid, Lot, Tender, mask_individual_entrepreneurs, parse_file

MONEY = "DECIMAL(38,8)"
PCT = "DECIMAL(9,4)"
MONEY_FIELDS = {"estimated_price", "first_value", "first_price", "last_value", "last_price", "initial_price"}
PCT_FIELDS = {"first_vat_pct", "last_vat_pct"}
INT_FIELDS = {"tid", "lot_no", "place", "supplier_id", "procurer_id", "site_lot_id", "row_no"}
TIME_FIELDS = {"publish_time", "bid_end_time", "auction_time", "clarification_deadline", "start_time", "fetched_at"}
BOOL_FIELDS = {"is_archive", "has_changed_versions", "is_individual_entrepreneur", "is_test_participant", "rejected"}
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


IDS_FILE = "masked_extra_ids.json"   # default when build() is called without ids_file: in the output folder (the CLI uses config/)


def _extra_masking(con, out: Path, hy_raw, ru_raw, ids_file, require_ids: bool) -> tuple[set[int], set[int], list[dict], dict]:
    """-> (ie ids, person ids, review rows, info). Computed from the hy/ru stores when given (and saved, hashed, to the ids file),
    else read from the ids file of an earlier run, so that a build without the language stores never loses a mask."""
    from apw.lang_names import scan_masking

    path = Path(ids_file) if ids_file else out / IDS_FILE
    if hy_raw:
        m = scan_masking(hy_raw, ru_raw)
        privacy.save_ids(path, privacy.ids_key(), m.ie_ids, m.person_ids)
        return m.ie_ids, m.person_ids, m.review, {"lang_pages_read": m.pages, "suppliers_without_hy_name": m.suppliers_without_hy_name,
                                                   "ids_file": str(path)}
    if path.exists():
        sids = [s for (s,) in con.execute("SELECT DISTINCT supplier_id FROM bids WHERE supplier_id IS NOT NULL").fetchall()]
        ie, person = privacy.resolve_ids(privacy.load_ids(path), privacy.ids_key(), sids)
        return ie, person, [], {"ids_from_file": str(path)}
    if require_ids:
        raise SystemExit(f"masked-ids file {path} is missing: refusing to build data for publication without it "
                         "(make it with --hy-raw, or pass --allow-no-ids for a local experiment)")
    return set(), set(), [], {}


def _mask_names(con, names: list[str], new_name: str, ie: bool) -> int:
    if not names:
        return 0
    con.execute("CREATE OR REPLACE TEMP TABLE xnames (n VARCHAR)")
    con.executemany("INSERT INTO xnames VALUES (?)", [(n,) for n in names])
    n = con.execute("SELECT count(*) FROM bids WHERE supplier_name IN (SELECT n FROM xnames)").fetchone()[0]
    con.execute("UPDATE bids SET supplier_name = ?, supplier_id = NULL" + (", is_individual_entrepreneur = TRUE" if ie else "")
                + " WHERE supplier_name IN (SELECT n FROM xnames)", [new_name])
    return n


def _mask_in_db(con, ie_ids: set[int], person_ids: set[int], review: list[dict], review_csv, strict: bool = privacy.STRICT_NO_LEGAL_FORM) -> dict:
    """Mask the loaded table (rebuilt tids and tids kept from an earlier build alike): marker in the name, ids, strict rule."""
    stats = {"masked_bids_name_marker": 0, "masked_bids_translation_marker": 0, "masked_bids_person_rule": 0, "masked_bids_no_legal_form": 0}
    names = [n for (n,) in con.execute("SELECT DISTINCT supplier_name FROM bids WHERE supplier_name IS NOT NULL").fetchall()]
    stats["masked_bids_name_marker"] = _mask_names(con, [n for n in names if privacy.mask_reason(n, strict) == "entrepreneur"], MASKED_NAME, True)
    for name, ids in (("translation_marker", ie_ids), ("person_rule", person_ids)):
        if not ids:
            continue
        con.execute("CREATE OR REPLACE TEMP TABLE xids (id BIGINT)")
        con.executemany("INSERT INTO xids VALUES (?)", [(i,) for i in sorted(ids)])
        if name == "person_rule" and review_csv is not None and review:
            en = dict(con.execute("SELECT supplier_id, arg_max(supplier_name, tid) FROM bids WHERE supplier_id IN (SELECT id FROM xids) GROUP BY 1").fetchall())
            Path(review_csv).parent.mkdir(parents=True, exist_ok=True)
            with Path(review_csv).open("w", newline="", encoding="utf-8") as fh:
                wr = csv.DictWriter(fh, fieldnames=["supplier_id", "hy_name", "ru_name", "en_name", "n_bids", "n_tenders"])
                wr.writeheader()
                for r in review:
                    wr.writerow({**r, "en_name": en.get(r["supplier_id"], "")})
        n = con.execute("SELECT count(*) FROM bids WHERE supplier_id IN (SELECT id FROM xids)").fetchone()[0]
        con.execute("UPDATE bids SET supplier_name = ?, supplier_id = NULL, is_individual_entrepreneur = TRUE WHERE supplier_id IN (SELECT id FROM xids)",
                    [MASKED_NAME])
        stats[f"masked_bids_{name}"] = n
    if strict:
        names = [n for (n,) in con.execute("SELECT DISTINCT supplier_name FROM bids WHERE supplier_name IS NOT NULL").fetchall()]
        stats["masked_bids_no_legal_form"] = _mask_names(con, [n for n in names if privacy.mask_reason(n, strict) == "no_legal_form"],
                                                         privacy.MASKED_UNNAMED, False)
    return stats


def build(raw_dir: str | Path, out_dir: str | Path = "data/processed", full: bool = False, *, hy_raw: str | Path | None = None,
          ru_raw: str | Path | None = None, ids_file: str | Path | None = None, person_review: str | Path | None = None,
          require_ids: bool = False, strict: bool = privacy.STRICT_NO_LEGAL_FORM) -> dict:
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
    ie_ids, person_ids, review, info = _extra_masking(con, out, hy_raw, ru_raw, ids_file, require_ids)
    mstats = _mask_in_db(con, ie_ids, person_ids, review, person_review, strict)
    stats.update(info)
    stats.update(mstats)
    if todo or sum(mstats.values()) or not all(p.exists() for p in paths.values()):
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
    import argparse

    p = argparse.ArgumentParser(prog="python -m apw.build", description="Raw pages -> Parquet tables (incremental)")
    p.add_argument("raw")
    p.add_argument("out", nargs="?", default="data/processed")
    p.add_argument("--full", action="store_true")
    p.add_argument("--hy-raw", help="store of the Armenian pages: also mask entrepreneurs named in hy/ru and private persons (no legal form in the hy name)")
    p.add_argument("--ru-raw", help="store of the Russian pages (used with --hy-raw)")
    p.add_argument("--ids-file", default=str(privacy.DEFAULT_IDS_FILE),
                   help=f"hashed supplier ids to mask (default {privacy.DEFAULT_IDS_FILE}, needs {privacy.KEY_ENV}): written when --hy-raw is given, read otherwise")
    p.add_argument("--allow-no-ids", action="store_true", help="build without the ids file (local experiments only: never publish the result)")
    p.add_argument("--person-review", default=None, help="CSV of the private-person cases for a human check (default reports/person_review.csv with --hy-raw)")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    review = a.person_review or ("reports/person_review.csv" if a.hy_raw else None)
    s = build(a.raw, a.out, a.full, hy_raw=a.hy_raw, ru_raw=a.ru_raw, ids_file=a.ids_file, person_review=review, require_ids=not a.allow_no_ids)
    print(f"rebuilt {s['rebuilt']} tids ({s['new']} new) of {s['tids_in_index']} in the index; rows: tenders {s['rows_tenders']}, "
          f"lots {s['rows_lots']}, bids {s['rows_bids']}; parse warnings {s['parse_warnings']}; "
          f"pages missing {s['pages_missing_on_disk']}; kept although not 200 now {s['stored_tids_not_200_now']}")
    if s.get("masked_bids_person_rule") or s.get("masked_bids_translation_marker"):
        print(f"masked beyond the English page: {s.get('masked_bids_translation_marker', 0)} bids (entrepreneur marker in hy/ru), "
              f"{s.get('masked_bids_person_rule', 0)} bids (no legal form in the hy name)"
              + (f"; review list: {review}" if a.hy_raw else ""))
    print(f"masked in this run: {s.get('masked_bids_name_marker', 0)} bids (marker in the name), "
          f"{s.get('masked_bids_no_legal_form', 0)} bids (strict rule: no legal form)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
