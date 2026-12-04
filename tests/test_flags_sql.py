"""The SQL flags (``apw.flags_sql``, DuckDB over the Parquet tables) must give exactly what the Python flags give.

Built without the strict "no legal form" mask: that mask drops supplier ids of published rows, the Python flags read raw pages."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from apw import flags, flags_sql  # noqa: E402
from apw.build import build  # noqa: E402
from apw.buyers import load_synonyms  # noqa: E402
from apw.flags_config import load_config  # noqa: E402
from apw.parse import parse_file  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
SYN = Path(__file__).parent.parent / "data" / "buyer_synonyms.csv"

LOW = {"min_lots_for_buyer_ranking": 1,
       "repeat_winner": {"min_share": 0.2, "min_won_lots": 2, "min_tenders": 1},
       "co_bidding": {"min_joint_tenders": 2, "min_conditional_share": 0.3, "min_lift": 1.0, "min_distinct_buyers": 1},
       "low_price_drop": {"max_drop_pct": 60.0, "min_valid_bids": 2},
       "single_bid_no_drop": {"max_drop_pct": 60.0},
       "short_submission": {"min_days": 10.0, "floor_days": 7.0, "buyer_min_tenders": 1, "buyer_min_share": 0.3},
       "implausible_bid": {"ratio": 5.0}}


def make_raw(tmp_path: Path) -> tuple[Path, list]:
    """A raw dir from every saved fixture page; returns (dir, parsed results)."""
    raw = tmp_path / "raw"
    raw.mkdir()
    pages = {}
    for f in list(FIXTURES.glob("tid_*_*.html.gz")):
        pages[int(f.name.split("_")[1])] = f
    for f in (FIXTURES / "pilot").glob("*.html.gz"):
        pages[int(f.name.split(".")[0])] = f
    rows, results = [], []
    for tid, f in sorted(pages.items()):
        shutil.copy(f, raw / f"{tid}.html.gz")
        url = f"https://x/tender_details/by_title/1/tid/{tid}/"
        rows.append({"tid": tid, "status": 200, "url": url, "bytes": 1, "fetched_at": "2026-12-03T10:00:00+00:00"})
        results.append(parse_file(raw / f"{tid}.html.gz", source_url=url))
    (raw / "_index.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return raw, results


def norm(x):
    return json.loads(json.dumps(x, default=str, sort_keys=True))


def assert_same(a: dict, b: dict) -> None:
    assert set(a) == set(b)
    for k in a:
        x, y = norm(a[k]), norm(b[k])
        if k.startswith("_"):  # private row lists: order of ties is not part of the contract
            x, y = (sorted(v, key=lambda r: json.dumps(r, sort_keys=True)) for v in (x, y))
        assert x == y, k


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sqlflags")
    raw, results = make_raw(tmp)
    out = tmp / "processed"
    build(raw, out, strict=False)
    return out, sorted(results, key=lambda r: r.tender.tid)


@pytest.mark.parametrize("override", [None, LOW], ids=["default thresholds", "low thresholds"])
def test_sql_flags_equal_python_flags(data, tmp_path, override):
    out, results = data
    if override is None:
        cfg = load_config(None)
    else:
        f = tmp_path / "c.json"
        f.write_text(json.dumps(override))
        cfg = load_config(f)
    py = flags.analyse_results(results, load_synonyms(SYN), cfg)
    sql = flags_sql.analyse(out, SYN, cfg)
    assert_same(py, sql)
    g = sql["groups"]["awarded"]
    assert g["lots_with_valid_bid"] > 50 and sql["_lots"]                       # the fixtures give the comparison something to compare
    if override is not None:                                                    # the low thresholds exercise every flag
        e = sql["extra_flags"]
        assert e["repeat_winner"]["pairs_flagged"] > 0 and e["co_bidding"]["pairs_flagged"] > 0
        assert e["low_price_drop"]["flagged"] > 0 and e["short_submission"]["flagged"] > 0 and e["implausible_bid"]["implausible_bids"] > 0


def test_sql_main_writes_the_same_files_as_python_main(data, tmp_path, monkeypatch):
    out, results = data
    monkeypatch.chdir(Path(__file__).parent.parent)  # config/flags.json and data/buyer_synonyms.csv are read relative to the repo
    assert flags_sql.main([str(out), str(tmp_path / "r" / "flags")]) == 0
    summary = json.loads((tmp_path / "r" / "flags_summary.json").read_text(encoding="utf-8"))
    text = (tmp_path / "r" / "flags_summary.md").read_text(encoding="utf-8")
    assert summary["groups"]["awarded"]["lots_with_valid_bid"] > 0 and "Short bidding window" in text
    assert (tmp_path / "r" / "flags_lots.csv").exists() and (tmp_path / "r" / "flags_short_submission_buyers.csv").exists()


def test_usage_on_bad_arguments(capsys):
    assert flags_sql.main([]) == 2 and "usage" in capsys.readouterr().out.lower()
