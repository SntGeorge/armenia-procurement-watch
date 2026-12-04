"""apw.build: raw pages -> Parquet tables, incrementally."""
from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from apw.build import COLUMNS, build, main, schema  # noqa: E402
from apw.parse import parse_file  # noqa: E402
from apw.parse import MASKED_NAME  # noqa: E402
from apw import privacy  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def make_raw(tmp_path: Path, tids, fetched="2026-12-03T10:00:00+00:00") -> Path:
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    rows = []
    for tid in tids:
        (src,) = FIXTURES.glob(f"tid_{tid}_*.html.gz")
        shutil.copy(src, raw / f"{tid}.html.gz")
        rows.append({"tid": tid, "status": 200, "url": f"https://x/tender_details/by_title/1/tid/{tid}/", "bytes": 1, "fetched_at": fetched})
    rows.append({"tid": 9, "status": 404, "url": "u", "bytes": 0, "fetched_at": fetched})
    write_index(raw, rows)
    return raw


def write_index(raw: Path, rows) -> None:
    (raw / "_index.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def q(out: Path, sql: str):
    con = duckdb.connect()
    try:
        return con.execute(sql.replace("{out}", str(out))).fetchall()
    finally:
        con.close()


def test_tables_have_the_documented_columns_and_types(tmp_path):
    raw = make_raw(tmp_path, [34000, 39432])
    out = tmp_path / "p"
    s = build(raw, out)
    assert s["rebuilt"] == 2 and s["rows_tenders"] == 2 and s["pages_missing_on_disk"] == 0
    for t, cols in COLUMNS.items():
        got = q(out, f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM '{{out}}/{t}.parquet')")
        assert [c for c, _ in got] == cols
        assert dict(got) == dict(schema()[t])
    types = dict(q(out, "SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM '{out}/bids.parquet')"))
    assert types["last_price"] == "DECIMAL(38,8)" and types["rejected"] == "BOOLEAN" and types["supplier_id"] == "BIGINT"


def test_rows_match_the_parser_and_money_is_exact(tmp_path):
    raw = make_raw(tmp_path, [34000, 39432])
    out = tmp_path / "p"
    build(raw, out)
    r = parse_file(raw / "39432.html.gz")
    assert q(out, "SELECT count(*) FROM '{out}/bids.parquet' WHERE tid = 39432")[0][0] == len(r.bids)
    assert q(out, "SELECT count(*) FROM '{out}/lots.parquet' WHERE tid = 39432")[0][0] == len(r.lots)
    # the absurd 34-billion decoy bid keeps every digit (decimal, not float)
    biggest = max(b.last_price for b in r.bids if b.last_price is not None)
    got = q(out, "SELECT max(last_price) FROM '{out}/bids.parquet' WHERE tid = 39432")[0][0]
    assert isinstance(got, Decimal) and got == biggest
    t = q(out, "SELECT code, status, publish_time, bid_end_time FROM '{out}/tenders.parquet' WHERE tid = 39432")[0]
    assert (t[0], t[1], t[2], t[3]) == (r.tender.code, r.tender.status, r.tender.publish_time, r.tender.bid_end_time)
    # sorted by key
    keys = q(out, "SELECT tid, lot_no, row_no FROM '{out}/bids.parquet'")
    assert keys == sorted(keys)


def test_individual_entrepreneurs_are_masked(tmp_path):
    raw = make_raw(tmp_path, [34000])
    out = tmp_path / "p"
    build(raw, out)
    rows = q(out, "SELECT supplier_name, supplier_id FROM '{out}/bids.parquet' WHERE is_individual_entrepreneur")
    assert rows and all(n == MASKED_NAME and i is None for n, i in rows)
    rows = q(out, "SELECT supplier_name, supplier_id FROM '{out}/bids.parquet' WHERE NOT is_individual_entrepreneur")
    companies = [(n, i) for n, i in rows if n != privacy.MASKED_UNNAMED]
    assert companies and all(privacy.has_legal_form(n) and i is not None for n, i in companies)
    assert all(i is None for n, i in rows if n == privacy.MASKED_UNNAMED)      # strict rule: no legal form -> no name, no id
    assert q(out, "SELECT count(*) FROM '{out}/bids.parquet' WHERE supplier_name LIKE '%ԱՁ%'")[0][0] == 0


def test_rows_kept_from_an_earlier_build_are_masked_by_the_current_rules(tmp_path):
    raw = make_raw(tmp_path, [34000, 39432])
    out = tmp_path / "p"
    build(raw, out, strict=False)                                         # an older rule set: no strict rule
    con = duckdb.connect()
    sid = con.execute(f"SELECT supplier_id FROM '{out}/bids.parquet' WHERE supplier_id IS NOT NULL LIMIT 1").fetchone()[0]
    # a stored row whose marker an older regex missed (Cyrillic Е in "I/Е")
    con.execute(f"COPY (SELECT * REPLACE (CASE WHEN supplier_id = {sid} THEN 'I/Е Sample Person' ELSE supplier_name END AS supplier_name) "
                f"FROM '{out}/bids.parquet') TO '{out}/b2.parquet' (FORMAT PARQUET)")
    con.close()
    (out / "b2.parquet").replace(out / "bids.parquet")
    s = build(raw, out)                                                   # nothing to re-parse, but every row is checked again
    assert s["rebuilt"] == 0 and s["masked_bids_name_marker"] >= 1 and s["masked_bids_no_legal_form"] >= 1
    assert q(out, f"SELECT count(*) FROM '{{out}}/bids.parquet' WHERE supplier_id = {sid} OR supplier_name LIKE '%Sample Person%'")[0][0] == 0
    assert build(raw, out)["masked_bids_no_legal_form"] == 0              # and stays masked


def test_a_public_build_refuses_to_run_without_the_ids_file(tmp_path):
    raw = make_raw(tmp_path, [34000])
    with pytest.raises(SystemExit):
        build(raw, tmp_path / "p", ids_file=tmp_path / "none.json", require_ids=True)


def test_incremental_rebuilds_only_new_and_changed_tids(tmp_path):
    raw = make_raw(tmp_path, [34000, 39432])
    out = tmp_path / "p"
    assert build(raw, out)["rebuilt"] == 2
    before = (out / "bids.parquet").stat().st_mtime_ns
    s = build(raw, out)                                                   # nothing changed: nothing parsed, files untouched
    assert s["rebuilt"] == 0 and (out / "bids.parquet").stat().st_mtime_ns == before and s["rows_tenders"] == 2
    # a new tid is added
    (src,) = FIXTURES.glob("tid_40000_*.html.gz")
    shutil.copy(src, raw / "40000.html.gz")
    rows = [json.loads(x) for x in (raw / "_index.jsonl").read_text().splitlines()]
    rows.append({"tid": 40000, "status": 200, "url": "https://x/tender_details/by_title/1/tid/40000/", "bytes": 1, "fetched_at": "2026-12-03T10:00:00+00:00"})
    write_index(raw, rows)
    s = build(raw, out)
    assert (s["rebuilt"], s["new"], s["rows_tenders"]) == (1, 1, 3)
    # one tid fetched again later: only that one is rebuilt, and its rows are replaced, not duplicated
    n_bids = s["rows_bids"]
    for r in rows:
        if r["tid"] == 39432:
            r["fetched_at"] = "2026-12-04T10:00:00+00:00"
    write_index(raw, rows)
    s = build(raw, out)
    assert (s["rebuilt"], s["new"], s["rows_bids"]) == (1, 0, n_bids)
    assert q(out, "SELECT fetched_at FROM '{out}/tenders.parquet' WHERE tid = 39432")[0][0].isoformat() == "2026-12-04T10:00:00"
    assert q(out, "SELECT count(*) FROM (SELECT tid, lot_no, row_no FROM '{out}/bids.parquet' GROUP BY ALL HAVING count(*) > 1)")[0][0] == 0
    # --full ignores the stored state
    assert build(raw, out, full=True)["rebuilt"] == 3


def test_a_tid_that_stops_answering_keeps_its_rows(tmp_path):
    raw = make_raw(tmp_path, [34000, 39432])
    out = tmp_path / "p"
    build(raw, out)
    rows = [json.loads(x) for x in (raw / "_index.jsonl").read_text().splitlines()]
    for r in rows:
        if r["tid"] == 34000:
            r["status"] = 404
    write_index(raw, rows)
    s = build(raw, out)
    assert s["rebuilt"] == 0 and s["rows_tenders"] == 2 and s["stored_tids_not_200_now"] == 1


def test_cli_usage_and_run(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2 and "usage" in capsys.readouterr().err.lower()
    raw = make_raw(tmp_path, [34000])
    assert main([str(raw), str(tmp_path / "p"), "--allow-no-ids"]) == 0
    assert "rebuilt 1 tids" in capsys.readouterr().out
    assert json.loads((tmp_path / "p" / "_build_report.json").read_text())["rows_tenders"] == 1


# ---------------------------------------------------------------- masking from the hy/ru pages


def lang_store(tmp_path, name, lang, tid, rename):
    """A hy/ru store with the page of ``tid``: the English page re-labelled, participant names replaced via ``rename`` {english: translated}."""
    import gzip
    from apw.lang_names import LABELS

    html = gzip.open(next(FIXTURES.glob(f"tid_{tid}_*.html.gz")), "rt", encoding="utf-8").read()
    for en, key in (("Code", "code"), ("Title", "title"), ("Procurer", "buyer")):
        html = html.replace(f'<div class="de_t">{en}</div>', f'<div class="de_t">{LABELS[lang][key]}</div>', 1)
    for old, new in rename.items():
        html = html.replace(old, new)
    d = tmp_path / name
    d.mkdir()
    (d / f"{tid}.html.gz").write_bytes(gzip.compress(html.encode()))
    return d


def two_suppliers(raw):
    bids = [b for b in parse_file(raw / "34000.html.gz").bids
            if b.supplier_id is not None and not b.is_individual_entrepreneur and privacy.has_legal_form(b.supplier_name)]
    ids = []
    for b in bids:
        if b.supplier_id not in ids:
            ids.append(b.supplier_id)
    assert len(ids) >= 2
    return {b.supplier_id: b.supplier_name for b in bids if b.supplier_id in ids[:2]}


def test_translation_marker_and_person_rule_mask_in_build_and_write_the_review_csv(tmp_path):
    raw = make_raw(tmp_path, [34000])
    names = two_suppliers(raw)
    (sid_ie, n_ie), (sid_person, n_person) = list(names.items())[:2]
    hy = lang_store(tmp_path, "raw-hy", "hy", 34000, {n_ie: "ԱՁ Հայկ Մինասյան", n_person: "Գոռ Պետրոսյան Արամի"})
    out, review = tmp_path / "p", tmp_path / "person_review.csv"
    s = build(raw, out, hy_raw=hy, person_review=review)
    assert s["masked_bids_translation_marker"] >= 1 and s["masked_bids_person_rule"] >= 1
    rows = q(out, "SELECT supplier_id, supplier_name, is_individual_entrepreneur FROM '{out}/bids.parquet' WHERE tid = 34000")
    assert not any(r[0] in (sid_ie, sid_person) for r in rows)   # their ids are gone
    assert all(r[1] == MASKED_NAME and r[2] for r in rows if r[0] is None)
    assert not any(n_ie in r[1] or n_person in r[1] for r in rows)
    text = review.read_text(encoding="utf-8")
    assert "Գոռ Պետրոսյան Արամի" in text and str(sid_person) in text and "ԱՁ" not in text   # the marker case is certain: not in the review
    assert text.splitlines()[0] == "supplier_id,hy_name,ru_name,en_name,n_bids,n_tenders" and n_person in text
    text = (out / "masked_extra_ids.json").read_text()
    ids, key = privacy.load_ids(out / "masked_extra_ids.json"), privacy.ids_key()
    assert privacy.id_hash(key, sid_ie) in ids["ie"] and privacy.id_hash(key, sid_person) in ids["person"]
    assert str(sid_ie) not in text and str(sid_person) not in text            # hashed: no plain ids in the committed file


def test_an_organisation_name_in_hy_is_not_masked_and_a_later_build_keeps_the_masks(tmp_path):
    raw = make_raw(tmp_path, [34000])
    names = two_suppliers(raw)
    (sid_org, n_org), (sid_person, n_person) = list(names.items())[:2]
    hy = lang_store(tmp_path, "raw-hy", "hy", 34000, {n_org: "«Ալֆա» ՍՊԸ", n_person: "Գոռ Պետրոսյան Արամի"})
    out = tmp_path / "p"
    build(raw, out, hy_raw=hy, person_review=tmp_path / "r.csv")
    assert q(out, f"SELECT count(*) FROM '{{out}}/bids.parquet' WHERE supplier_id = {sid_org}")[0][0] > 0   # the company stays
    # later build without the language store (a daily update): the saved ids file keeps the mask, also after a full rebuild
    s = build(raw, out, full=True)
    assert s["masked_bids_person_rule"] > 0
    assert q(out, f"SELECT count(*) FROM '{{out}}/bids.parquet' WHERE supplier_id = {sid_person}")[0][0] == 0


def test_cli_hy_raw_prints_what_was_masked(tmp_path, capsys):
    raw = make_raw(tmp_path, [34000])
    n = list(two_suppliers(raw).values())[0]
    hy = lang_store(tmp_path, "raw-hy", "hy", 34000, {n: "Գոռ Պետրոսյան Արամի"})
    assert main([str(raw), str(tmp_path / "p"), "--hy-raw", str(hy), "--person-review", str(tmp_path / "pr.csv"),
                 "--ids-file", str(tmp_path / "ids.json")]) == 0
    assert "masked beyond the English page" in capsys.readouterr().out
