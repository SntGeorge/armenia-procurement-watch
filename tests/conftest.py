"""Shared fixture: every saved sample page, built into Parquet once per test session."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def ids_key(monkeypatch):
    """A test key for the hashed masked-ids file (apw.privacy); the real one is the secret APW_IDS_KEY."""
    monkeypatch.setenv("APW_IDS_KEY", "test-key-not-a-secret")


@pytest.fixture(scope="session")
def fixture_processed(tmp_path_factory):
    """(processed dir, raw dir) built from tests/fixtures/*.html.gz and tests/fixtures/pilot/*.html.gz."""
    pytest.importorskip("duckdb")
    from apw.build import build
    tmp = tmp_path_factory.mktemp("fx")
    raw = tmp / "raw"
    raw.mkdir()
    pages = {int(f.name.split("_")[1]): f for f in FIXTURES.glob("tid_*_*.html.gz")}
    pages.update({int(f.name.split(".")[0]): f for f in (FIXTURES / "pilot").glob("*.html.gz")})
    rows = []
    for tid, f in sorted(pages.items()):
        shutil.copy(f, raw / f"{tid}.html.gz")
        rows.append({"tid": tid, "status": 200, "url": f"https://x/tender_details/by_title/1/tid/{tid}/", "bytes": 1,
                     "fetched_at": "2026-12-03T10:00:00+00:00"})
    (raw / "_index.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    out = tmp / "processed"
    import os
    os.environ.setdefault("APW_IDS_KEY", "test-key-not-a-secret")   # session fixture: the autouse monkeypatch is not active yet
    build(raw, out)
    return out, raw
