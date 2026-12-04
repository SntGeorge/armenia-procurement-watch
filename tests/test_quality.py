from __future__ import annotations

import json
import shutil
from pathlib import Path

from apw.quality import analyse, to_markdown

FIXTURES = Path(__file__).parent / "fixtures"


def make_raw(tmp_path, tids):
    rows = []
    for tid in tids:
        (src,) = FIXTURES.glob(f"tid_{tid}_*.html.gz")
        shutil.copy(src, tmp_path / f"{tid}.html.gz")
        rows.append({"tid": tid, "status": 200, "url": f"https://x/tender_details/by_title/1/tid/{tid}/", "bytes": 1, "fetched_at": "t"})
    rows.append({"tid": 9, "status": 404, "url": "u", "bytes": 0, "fetched_at": "t"})
    (tmp_path / "_index.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_counts_match_known_fixtures(tmp_path):
    make_raw(tmp_path, [40000, 39432, 49000])
    s = analyse(tmp_path)
    assert s["http_status"] == {"200": 3, "404": 1}
    assert s["pages_200"] == s["parsed_without_crash"] == 3 and s["parsed_clean_pct"] == 100.0
    assert (s["tenders"], s["bids"]) == (3, 286 + 20)
    # 39432: four implausible first bids (>= 10x estimate, all by one supplier) are counted, not named
    assert s["odd_values"]["bid_first_value_ge_implausible_ratio"] >= 4
    assert s["empty_tender_fields"] == {}
    assert sum(s["bids_per_lot"].values()) == s["lots_with_bids"]
    md = to_markdown(s)
    assert "[name removed]" not in md and "risk signal, not proof" in md


def test_non_200_pages_are_not_parsed(tmp_path):
    make_raw(tmp_path, [49000])
    s = analyse(tmp_path)
    assert s["fetched_tids"] == 2 and s["pages_200"] == 1 and s["bids"] == 0


def test_tid_is_taken_from_collector_file_names(tmp_path):
    from apw.parse import parse_file

    make_raw(tmp_path, [40000])
    r = parse_file(tmp_path / "40000.html.gz")
    assert r.tender.tid == 40000 and {b.tid for b in r.bids} == {40000}
    assert analyse(tmp_path)["odd_values"]["duplicate_place_among_non_rejected"] == 0


def test_readme_findings_are_generated_and_replaced_in_place(tmp_path):
    from apw.quality import README_END, README_START, update_readme

    raw = tmp_path / "raw"; raw.mkdir()
    make_raw(raw, [40000, 49000])
    s = analyse(raw)
    readme = tmp_path / "README.md"
    readme.write_text("# t\n\nintro\n", encoding="utf-8")
    update_readme(s, readme); update_readme(s, readme)  # idempotent
    text = readme.read_text(encoding="utf-8")
    assert text.count(README_START) == 1 and text.count(README_END) == 1
    assert f"{s['tenders']} tenders" in text and "intro" in text and "not proof" in text


def test_completeness_against_site_totals(tmp_path):
    from apw.quality import completeness
    make_raw(tmp_path, [40000, 39432])
    cfg = {"site_totals": {"tenders": 10, "lots": 1000}}
    s = analyse(tmp_path, config=cfg)
    c = s["completeness_vs_site"]
    assert c["tenders"] == {"ours": 2, "theirs": 10, "difference": -8, "ours_pct_of_theirs": 20.0}
    assert c["lots"]["ours"] == s["lots"] and c["lots"]["difference"] == s["lots"] - 1000
    md = to_markdown(s)
    assert "Completeness against the site totals" in md and "-8" in md
    assert completeness(1, 1, None) is None
    by = {"Finished": {"tenders": 7, "lots": 9, "distinct_codes": 7}, "Changed": {"tenders": 2, "lots": 0, "distinct_codes": 1},
          "Canceled": {"tenders": 1, "lots": 0, "distinct_codes": 1}}
    h = completeness(10, 9, {"tenders": 6, "lots": 9}, by)["hypothesis"]
    assert (h["tenders_left_out"], h["ours_without_them"], h["difference_vs_site"]) == (3, 7, 1)
    assert sum(v["tenders"] for v in s["completeness_vs_site"]["by_status"].values()) == 2
    assert "Our tenders by status" in md and "Hypothesis (not confirmed" in md
    assert analyse(tmp_path, config={})["completeness_vs_site"] is None
    # the real config carries the totals the site shows
    from apw.flags_config import load_config
    assert load_config(None)["site_totals"] == {"tenders": 31739, "lots": 370239}


def test_final_status_transitions_and_test_bidders_are_counted(tmp_path):
    make_raw(tmp_path, [40000])
    log = [
        {"tid": 1, "old_status": "Published", "new_status": "Finished", "seen_at": "2026-12-01T00:00:00"},  # normal
        {"tid": 2, "old_status": "Finished", "new_status": "Changed", "seen_at": "2026-12-01T00:00:00"},  # final left: counted
        {"tid": 3, "old_status": "Award", "new_status": "Finished", "old_auction_time": "2026-11-25T10:00:00",
         "seen_at": "2026-12-01T00:00:00"},  # recent Award: expected
        {"tid": 4, "old_status": "Award", "new_status": "Failed", "old_auction_time": "2026-01-25T10:00:00",
         "seen_at": "2026-12-01T00:00:00"},  # old Award: counted
    ]
    (tmp_path / "_status_log.jsonl").write_text("\n".join(json.dumps(r) for r in log) + "\n", encoding="utf-8")
    s = analyse(tmp_path)
    assert s["transitions_out_of_final_status"] == 2
    assert s["transitions_out_of_final_status_detail"] == {"Finished -> Changed": 1, "Award -> Failed": 1}
    assert "Warning" in to_markdown(s) and "Test participants" in to_markdown(s)
    assert s["test_participant_bids"] == 0
    (tmp_path / "_status_log.jsonl").write_text(json.dumps(log[0]) + "\n", encoding="utf-8")
    s = analyse(tmp_path)
    assert s["transitions_out_of_final_status"] == 0 and "Warning" not in to_markdown(s)
