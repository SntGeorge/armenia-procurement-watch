"""Explorer data: facts only, no flag columns, individual entrepreneurs masked, size limit, numbers equal the Parquet tables."""
from __future__ import annotations

import json
import re

import duckdb
import pytest

from apw import explore_data as E
from apw.parse import MASKED_NAME


@pytest.fixture(scope="module")
def built(fixture_processed, tmp_path_factory):
    out = tmp_path_factory.mktemp("explore")
    res = E.build(fixture_processed[0], out)
    return out, res


def shard_docs(out):
    listed = json.loads((out / "shards.json").read_text(encoding="utf-8"))["shards"]
    return [json.loads((out / f).read_text(encoding="utf-8")) for _, _, f in listed]


def q(processed, sql):
    return duckdb.sql(sql.replace("{p}", str(processed))).fetchall()


def test_files_and_check(built):
    out, res = built
    assert (out / "tenders.json").exists() and (out / "shards.json").exists() and list(out.glob("lots_bids_*.json"))
    assert E.check(out) == []
    assert (out / "tenders.json").stat().st_size <= E.MAX_TENDERS_BYTES


def test_tender_columns_are_the_documented_facts(built):
    doc = json.loads((built[0] / "tenders.json").read_text(encoding="utf-8"))
    assert tuple(doc["columns"]) == E.TENDER_COLUMNS == ("tid", "code", "buyer", "title", "type", "status", "published", "n_lots", "currency", "sum_estimate", "n_lots_one_valid_bid")
    assert set(doc["data"]) == set(E.TENDER_COLUMNS) and len({len(v) for v in doc["data"].values()}) == 1


def test_no_flag_or_judgement_columns_anywhere(built):
    out, _ = built
    names = set(E.TENDER_COLUMNS) | set(E.BID_FIELDS) | set(E.LOT_FIELDS)
    for p in out.glob("*.json"):
        doc = json.loads(p.read_text(encoding="utf-8"))
        names |= set(doc.get("columns", [])) | set(doc.get("lot_fields", [])) | set(doc.get("bid_fields", [])) | set(doc.get("data", {}))
    for w in E.JUDGEMENT_WORDS:
        assert not [n for n in names if w in n], w
    text = "".join(p.read_text(encoding="utf-8") for p in out.glob("*.json"))
    assert not re.search(r'"(flags?|risk\w*|implausible\w*|single_bid\w*)"\s*:', text)


def test_counts_equal_the_parquet_tables(built, fixture_processed):
    out, res = built
    processed = fixture_processed[0]
    doc = json.loads((out / "tenders.json").read_text(encoding="utf-8"))
    assert doc["n"] == q(processed, "select count(*) from read_parquet('{p}/tenders.parquet')")[0][0]
    assert sum(doc["data"]["n_lots"]) == q(processed, "select count(*) from read_parquet('{p}/lots.parquet')")[0][0]
    lots = bids = 0
    for shard in shard_docs(out):
        for tender in shard["tenders"].values():
            lots += len(tender)
            bids += sum(len(lot[5]) for lot in tender)
    assert lots == sum(doc["data"]["n_lots"])
    assert bids == q(processed, "select count(*) from read_parquet('{p}/bids.parquet')")[0][0]


def test_lots_with_one_valid_bid_counts_not_rejected_bids(built, fixture_processed):
    out, _ = built
    doc = json.loads((out / "tenders.json").read_text(encoding="utf-8"))
    ref = dict(q(fixture_processed[0], """select tid, count(*) from (select tid, lot_no from read_parquet('{p}/bids.parquet') where not rejected
                                           group by tid, lot_no having count(*) = 1) group by tid"""))
    got = {tid: n for tid, n in zip(doc["data"]["tid"], doc["data"]["n_lots_one_valid_bid"]) if n}
    assert got == ref


def test_individual_entrepreneurs_are_masked_in_every_shard(built):
    out, _ = built
    for shard in shard_docs(out):
        for name in shard["names"]:
            assert not (E._INDIVIDUAL.search(name) and name != MASKED_NAME), name


def test_build_refuses_unmasked_entrepreneur(fixture_processed, tmp_path):
    src = tmp_path / "bad"
    src.mkdir()
    for t in ("tenders", "lots", "bids"):
        duckdb.sql(f"COPY (SELECT * FROM read_parquet('{fixture_processed[0] / (t + '.parquet')}')) TO '{src / (t + '.parquet')}' (FORMAT PARQUET)")
    duckdb.sql(f"COPY (SELECT * REPLACE (true AS is_individual_entrepreneur, 'ИП Иванов' AS supplier_name) FROM read_parquet('{fixture_processed[0] / 'bids.parquet'}')) TO '{src / 'bids.parquet'}' (FORMAT PARQUET)")
    with pytest.raises(ValueError):
        E.build(src, tmp_path / "o")


def test_check_finds_an_unmasked_name_a_flag_field_and_an_oversized_file(built, tmp_path):
    out, _ = built
    copy = tmp_path / "copy"
    copy.mkdir()
    for p in out.glob("*.json"):
        (copy / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    shard = sorted(copy.glob("lots_bids_*.json"))[-1]
    doc = json.loads(shard.read_text(encoding="utf-8"))
    doc["names"].append("ИП Петров")
    shard.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert any("individual entrepreneurs" in p for p in E.check(copy))
    doc["names"].append("Sample Person")                                   # no legal form: the strict rule masks it
    shard.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert any("no legal form" in p for p in E.check(copy))
    tj = json.loads((copy / "tenders.json").read_text(encoding="utf-8"))
    tj["columns"].append("single_bid_flag"); tj["data"]["single_bid_flag"] = [0] * tj["n"]
    (copy / "tenders.json").write_text(json.dumps(tj), encoding="utf-8")
    assert any("differ from the documented" in p for p in E.check(copy))


def test_tenders_file_size_limit_is_enforced(fixture_processed, tmp_path, monkeypatch):
    monkeypatch.setattr(E, "MAX_TENDERS_BYTES", 100)
    with pytest.raises(ValueError):
        E.build(fixture_processed[0], tmp_path / "o")


def test_site_data_main_builds_the_explorer_files(fixture_processed, tmp_path):
    from apw import site_data
    out = tmp_path / "site" / "data"
    assert site_data.main([str(fixture_processed[0]), str(out)]) == 0
    assert (out / "explore" / "tenders.json").exists() and site_data.check(out) == []


def test_shards_are_small_ranges_of_tender_ids(fixture_processed, tmp_path, monkeypatch):
    monkeypatch.setattr(E, "SHARD_TARGET_BYTES", 3000)   # tiny target: the fixture then needs several shards
    out = tmp_path / "o"
    E.build(fixture_processed[0], out)
    listed = json.loads((out / "shards.json").read_text(encoding="utf-8"))["shards"]
    assert len(listed) > 1 and E.check(out) == []
    seen = set()
    for first, last, name in listed:
        doc = json.loads((out / name).read_text(encoding="utf-8"))
        ids = [int(k) for k in doc["tenders"]]
        assert ids and min(ids) == first and max(ids) == last and not (set(ids) & seen), name
        seen |= set(ids)
        assert (out / name).stat().st_size <= 3000 * 3 or len(ids) == 1     # about the target, one big tender may exceed it
    assert [a[1] < b[0] for a, b in zip(listed, listed[1:])] == [True] * (len(listed) - 1)
    lot_tids = {r[0] for r in q(fixture_processed[0], "select distinct tid from read_parquet('{p}/lots.parquet')")}
    assert seen == lot_tids        # every tender with lots is in exactly one shard


def test_check_rejects_an_oversized_shard_and_a_stray_file(built, tmp_path, monkeypatch):
    out, _ = built
    copy = tmp_path / "c"
    copy.mkdir()
    for p in out.glob("*.json"):
        (copy / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    (copy / "lots_bids_999999.json").write_text("{}", encoding="utf-8")
    assert any("differ" in p for p in E.check(copy))
    (copy / "lots_bids_999999.json").unlink()
    monkeypatch.setattr(E, "MAX_SHARD_BYTES", 10)
    first = json.loads((copy / "shards.json").read_text(encoding="utf-8"))["shards"][0][2]
    doc = json.loads((copy / first).read_text(encoding="utf-8"))
    if len(doc["tenders"]) > 1:
        assert any("above" in p for p in E.check(copy))


def test_build_for_the_page_needs_the_ids_file(fixture_processed, tmp_path):
    with pytest.raises(ValueError):
        E.build(fixture_processed[0], tmp_path / "o", ids_file=tmp_path / "missing.json", require_ids=True)
