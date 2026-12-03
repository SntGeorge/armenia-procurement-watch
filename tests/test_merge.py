import gzip
import json

import pytest

from apw.merge import merge_stores


def store(path, rows, bodies=None):
    path.mkdir(parents=True)
    with (path / "_index.jsonl").open("w") as f:
        for tid, status, at in rows:
            f.write(json.dumps({"tid": tid, "status": status, "url": "u", "bytes": 1, "fetched_at": at}) + "\n")
            if status == 200:
                (path / f"{tid}.html.gz").write_bytes(gzip.compress((bodies or {}).get(tid, f"page {tid}").encode()))
    return path


def test_merge_takes_fresher_duplicate_and_unions_the_rest(tmp_path):
    a = store(tmp_path / "release", [(1, 200, "2026-12-01T10:00:00"), (2, 404, "2026-12-01T10:00:01"), (3, 200, "2026-12-01T10:00:02")], {3: "old 3"})
    b = store(tmp_path / "mac", [(3, 200, "2026-12-03T10:00:00"), (4, 200, "2026-12-03T10:00:01")], {3: "new 3"})
    r = merge_stores([a, b], tmp_path / "out")
    assert r["merged_index_rows"] == 4 and r["merged_pages"] == 3 and r["duplicates"] == 1 and r["duplicates_replaced_by_fresher"] == 1
    assert gzip.decompress((tmp_path / "out" / "3.html.gz").read_bytes()) == b"new 3"
    assert r["complete"] is True and (tmp_path / "out" / "_full_done").exists()  # tids 1..4 all present
    assert r["max_source_pages"] == 2 and not r["problems"]


def test_older_duplicate_does_not_replace_newer(tmp_path):
    a = store(tmp_path / "a", [(5, 200, "2026-12-03T10:00:00")], {5: "newer"})
    b = store(tmp_path / "b", [(5, 200, "2026-12-01T10:00:00")], {5: "older"})
    merge_stores([a, b], tmp_path / "out")
    assert gzip.decompress((tmp_path / "out" / "5.html.gz").read_bytes()) == b"newer"


def test_gaps_mean_not_complete_and_no_marker(tmp_path):
    a = store(tmp_path / "a", [(1, 200, "2026-12-01T10:00:00"), (5, 200, "2026-12-01T10:00:01")])
    r = merge_stores([a], tmp_path / "out")
    assert not r["complete"] and r["tids_missing_from_index"] == 3 and not (tmp_path / "out" / "_full_done").exists()


def test_missing_or_broken_page_fails_and_sources_are_untouched(tmp_path):
    a = store(tmp_path / "a", [(1, 200, "2026-12-01T10:00:00")])
    (a / "1.html.gz").write_bytes(b"not gzip")
    with pytest.raises(Exception):
        merge_stores([a], tmp_path / "out")
    assert (a / "1.html.gz").read_bytes() == b"not gzip"
    b = store(tmp_path / "b", [(1, 200, "2026-12-01T10:00:00")])
    (b / "1.html.gz").unlink()
    with pytest.raises(SystemExit, match="missing"):
        merge_stores([b], tmp_path / "out2")


def test_refuses_nonempty_output(tmp_path):
    a = store(tmp_path / "a", [(1, 200, "2026-12-01T10:00:00")])
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "x").write_text("x")
    with pytest.raises(SystemExit, match="not empty"):
        merge_stores([a], tmp_path / "out")
