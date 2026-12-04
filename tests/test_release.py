from __future__ import annotations

import csv
import gzip
import hashlib

import duckdb
import pytest

from apw import release


def test_release_build(fixture_processed, tmp_path):
    processed, _ = fixture_processed
    out = tmp_path / "rel"
    res = release.build(processed, out, "data-v1", ids_file=None, require_ids=False)
    for t in release.TABLES:
        assert (out / f"{t}.csv.gz").exists() and (out / f"{t}.parquet").exists()
        with gzip.open(out / f"{t}.csv.gz", "rt", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
        assert rows[0] == release.COLUMNS[t]
        assert len(rows) - 1 == res["counts"][t]
    text = (out / "README.md").read_text(encoding="utf-8")
    assert "CC BY 4.0" in text and all(c in text for c in release.COLUMNS["bids"])
    for line in (out / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ")
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


def test_release_has_no_flag_columns_and_masks_entrepreneurs(fixture_processed, tmp_path):
    processed, _ = fixture_processed
    out = tmp_path / "rel2"
    release.build(processed, out, ids_file=None, require_ids=False)
    cols = [r[0] for r in duckdb.sql(f"DESCRIBE SELECT * FROM read_parquet('{out / 'bids.parquet'}')").fetchall()]
    assert not [c for c in cols if "flag" in c or "implausible" in c or "single" in c]
    bad = duckdb.sql(f"SELECT count(*) FROM read_parquet('{out / 'bids.parquet'}') WHERE is_individual_entrepreneur AND supplier_id IS NOT NULL").fetchone()[0]
    assert bad == 0


def test_release_refuses_unmasked(fixture_processed, tmp_path):
    processed, _ = fixture_processed
    bad = tmp_path / "bad"
    bad.mkdir()
    for t in release.TABLES:
        duckdb.sql(f"COPY (SELECT * FROM read_parquet('{processed / (t + '.parquet')}')) TO '{bad / (t + '.parquet')}' (FORMAT PARQUET)")
    duckdb.sql(f"COPY (SELECT * REPLACE (true AS is_individual_entrepreneur, 'ООО X' AS supplier_name) FROM read_parquet('{processed / 'bids.parquet'}')) TO '{bad / 'bids.parquet'}' (FORMAT PARQUET)")
    with pytest.raises(ValueError):
        release.build(bad, tmp_path / "o", ids_file=None, require_ids=False)


def copy_tables(processed, dst, bids_sql=None):
    dst.mkdir()
    for t in release.TABLES:
        src = f"read_parquet('{processed / (t + '.parquet')}')"
        sel = bids_sql.format(src=src) if (t == "bids" and bids_sql) else f"SELECT * FROM {src}"
        duckdb.sql(f"COPY ({sel}) TO '{dst / (t + '.parquet')}' (FORMAT PARQUET)")
    return dst


def test_release_refuses_a_name_the_current_rules_would_mask(fixture_processed, tmp_path):
    processed, _ = fixture_processed
    sid = duckdb.sql(f"SELECT supplier_id FROM read_parquet('{processed / 'bids.parquet'}') WHERE supplier_id IS NOT NULL LIMIT 1").fetchone()[0]
    for i, name in enumerate(["PЕ Sample Person", "Sample Person"]):          # a Cyrillic-Е marker the flag missed; a name with no legal form
        bad = copy_tables(processed, tmp_path / f"b{i}", f"SELECT * REPLACE (CASE WHEN supplier_id = {sid} THEN '{name}' ELSE supplier_name END "
                                                         "AS supplier_name) FROM {src}")
        with pytest.raises(ValueError) as e:
            release.build(bad, tmp_path / f"o{i}", ids_file=None, require_ids=False)
        assert "Sample" not in str(e.value)                                   # counts only: CI logs are public


def test_release_needs_the_ids_file_and_refuses_an_id_from_it(fixture_processed, tmp_path):
    from apw import privacy
    processed, _ = fixture_processed
    with pytest.raises(ValueError):
        release.build(processed, tmp_path / "o1", ids_file=tmp_path / "missing.json", require_ids=True)
    sid = duckdb.sql(f"SELECT supplier_id FROM read_parquet('{processed / 'bids.parquet'}') WHERE supplier_id IS NOT NULL LIMIT 1").fetchone()[0]
    ids = tmp_path / "ids.json"
    privacy.save_ids(ids, privacy.ids_key(), [], [sid])
    with pytest.raises(ValueError):
        release.build(processed, tmp_path / "o2", ids_file=ids, require_ids=True)
    privacy.save_ids(ids, privacy.ids_key(), [], [])
    assert release.build(processed, tmp_path / "o3", ids_file=ids, require_ids=True)["counts"]["bids"] > 0
