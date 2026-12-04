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
    res = release.build(processed, out, "data-v1")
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
    release.build(processed, out)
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
        release.build(bad, tmp_path / "o")
