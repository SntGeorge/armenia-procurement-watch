"""apw.site_data: the JSON behind the static site."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

pytest.importorskip("duckdb")

from apw import flags_sql, site_data  # noqa: E402
from apw.flags_config import load_config  # noqa: E402

SYN = "data/buyer_synonyms.csv"


@pytest.fixture(scope="module")
def out(fixture_processed, tmp_path_factory, monkeypatch_module=None):
    d = tmp_path_factory.mktemp("site") / "data"
    site_data.build(fixture_processed[0], d, SYN, load_config(None), datetime(2026, 12, 4, tzinfo=timezone.utc))
    return d


def load(d, name):
    return json.loads((d / name).read_text(encoding="utf-8"))


def test_all_files_written_and_numbers_equal_the_flags_summary(fixture_processed, out):
    assert sorted(p.name for p in out.glob("*.json")) == sorted(site_data.FILES + (site_data.RELEASE_FILE,))
    s = load(out, "summary.json")
    ref = flags_sql.analyse(fixture_processed[0], SYN, load_config(None))["groups"]["awarded"]
    assert s["generated_on"] == "2026-12-04"
    assert s["headline"]["lots"] == ref["lots_with_valid_bid"]
    assert s["flags"]["single_bid"] == ref["single_bid"] and s["flags"]["eliminated_to_one"] == ref["eliminated_to_one"]
    assert s["flags"]["single_bid_no_drop"] == ref["single_bid_no_drop"] and s["flags"]["cheaper_rejected"] == ref["cheaper_rejected"]
    h = s["headline"]
    assert h["one_valid_bid_pct"] == round(100 * (ref["single_bid"] + ref["eliminated_to_one"]) / ref["lots_with_valid_bid"], 2)


def test_years_and_types_add_up_to_the_total(out):
    s = load(out, "summary.json")
    for name, key in (("by_year.json", "year"), ("by_type.json", "type")):
        d = load(out, name)
        shown = sum(r["lots"] for r in d["rows"]) + sum(r["lots"] for r in d["not_shown_too_few_lots"])
        assert shown == s["headline"]["lots"], name
        assert all(r["lots"] >= d["min_lots_per_row"] and key in r for r in d["rows"])
        for r in d["rows"]:
            assert r["one_valid_bid_pct"] == pytest.approx(r["single_bid_pct"] + r["eliminated_to_one_pct"], abs=0.011)


def test_price_drop_bins_and_completeness(out):
    d = load(out, "price_drop.json")
    assert len(d["bins"]) == len(d["single_bid"]["counts"]) == len(d["competitive"]["counts"])
    for g in ("single_bid", "competitive"):
        assert sum(d[g]["counts"]) == d[g]["lots"] and (d[g]["lots"] == 0 or abs(sum(d[g]["pct"]) - 100) < 0.1)
    c = load(out, "completeness.json")
    assert c["tenders"]["theirs"] == 31739 and c["lots"]["theirs"] == 370239
    assert c["tenders"]["difference"] == c["tenders"]["ours"] - 31739
    assert sum(v["tenders"] for v in c["by_status"].values()) == c["tenders"]["ours"]


def test_no_names_codes_or_supplier_ids_in_the_json(fixture_processed, out):
    import duckdb
    con = duckdb.connect()
    p = fixture_processed[0]
    words = {n for (n,) in con.execute(f"SELECT DISTINCT procurer FROM '{p}/tenders.parquet'").fetchall() if n}
    words |= {n for (n,) in con.execute(f"SELECT DISTINCT supplier_name FROM '{p}/bids.parquet'").fetchall() if n}
    words |= {n for (n,) in con.execute(f"SELECT DISTINCT code FROM '{p}/tenders.parquet'").fetchall() if n}
    words = {w for w in words if len(w) >= 6}  # skip placeholders such as '-'
    text = "".join((out / f).read_text(encoding="utf-8") for f in site_data.FILES)
    assert words and not [w for w in words if w in text]


def test_cli_usage_and_run(fixture_processed, tmp_path, capsys, monkeypatch):
    assert site_data.main([]) == 2 and "usage" in capsys.readouterr().out.lower()
    monkeypatch.chdir(__import__("pathlib").Path(__file__).parent.parent)
    assert site_data.main([str(fixture_processed[0]), str(tmp_path / "o")]) == 0
    assert (tmp_path / "o" / "summary.json").exists()


def test_check_accepts_the_output_and_rejects_names(out, tmp_path, capsys):
    assert site_data.check(out) == [] and site_data.main(["--check", str(out)]) == 0
    bad = tmp_path / "d"
    bad.mkdir()
    for f in site_data.FILES:
        (bad / f).write_text((out / f).read_text(encoding="utf-8"), encoding="utf-8")
    (bad / "by_year.json").write_text(json.dumps({"rows": [{"buyer": "X"}]}), encoding="utf-8")
    (bad / "price_drop.json").unlink()
    problems = site_data.check(bad)
    assert any("buyer" in p for p in problems) and any("price_drop.json" in p for p in problems)
    assert site_data.main(["--check", str(bad)]) == 1


def test_implausible_profile_is_local_and_has_the_expected_shape(fixture_processed, tmp_path):
    from apw import implausible_profile
    cfg = load_config(None)
    cfg["implausible_profile"] = {"min_firm_tenders": 1, "serial_min_tenders": 1, "min_joint_tenders": 1, "top_n": 5}
    s = implausible_profile.analyse(fixture_processed[0], SYN, cfg)
    assert s["firms"] >= 1 and s["implausible_bids_by_companies"] >= 4 and s["tenders_with_implausible_bid"] >= 1   # tid 39432: four implausible bids of one firm
    assert all(r["supplier_id"] is not None for r in s["_firms"]) and s["_firms"][0]["name"]
    assert all(r["implausible_bidder_id"] != r["winner_id"] for r in s["_pairs"])
    assert all(r["lift"] > 0 and 0 < r["share_of_implausible_bidder_tenders"] <= 1 for r in s["_pairs"])
    md = implausible_profile.to_markdown(s)
    assert "Do not publish" in md and s["_firms"][0]["name"] in md and "Most joint tenders" in md
    import os
    os.chdir(__import__("pathlib").Path(__file__).parent.parent)
    assert implausible_profile.main([]) == 2
    assert implausible_profile.main([str(fixture_processed[0]), str(tmp_path / "j" / "implausible")]) == 0
    assert (tmp_path / "j" / "implausible.md").exists() and (tmp_path / "j" / "implausible_firms.csv").exists() and (tmp_path / "j" / "implausible_pairs.csv").exists()
