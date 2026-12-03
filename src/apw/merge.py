"""Merge raw stores (``_index.jsonl`` + ``<tid>.html.gz``) by tid. Standard library only.

    python -m apw.merge <out dir> <source dir> [<source dir> ...]

Rule: for every tid the index row with the newest ``fetched_at`` wins (a duplicate is replaced by the fresher
one) and the page file comes from that same source. Sources are never modified. Checks before success:
the merged store must have at least as many pages and index rows as every source, every 200 row must have a
readable gzip page, and the result is written to a NEW directory. ``_full_done`` is written only when the index
covers every tid from 1 to the highest one (so the daily update may start).
"""
from __future__ import annotations

import gzip
import json
import shutil
import sys
from pathlib import Path


def _rows(src: Path) -> dict[int, dict]:
    rows: dict[int, dict] = {}
    path = src / "_index.jsonl"
    if not path.exists():
        raise SystemExit(f"{src}: no _index.jsonl, not a raw store")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            old = rows.get(r["tid"])
            if old is None or r.get("fetched_at", "") >= old.get("fetched_at", ""):
                rows[r["tid"]] = r
    return rows


def _pages(src: Path) -> int:
    return sum(1 for _ in src.glob("*.html.gz"))


def merge_stores(sources: list[Path], out: Path) -> dict:
    """Build the merged store in ``out`` (must not exist or be empty). Returns a report dict; raises on failed checks."""
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty; merge writes into a new directory")
    out.mkdir(parents=True, exist_ok=True)
    per_source = [(s, _rows(s)) for s in sources]
    best: dict[int, tuple[Path, dict]] = {}
    duplicates = replaced = 0
    for src, rows in per_source:
        for tid, row in rows.items():
            cur = best.get(tid)
            if cur is None:
                best[tid] = (src, row)
                continue
            duplicates += 1
            if row.get("fetched_at", "") > cur[1].get("fetched_at", ""):
                best[tid] = (src, row)
                replaced += 1
    # page files: from the source whose row won
    for tid, (src, row) in sorted(best.items()):
        if row["status"] == 200:
            page = src / f"{tid}.html.gz"
            if not page.exists():
                raise SystemExit(f"tid {tid}: index says 200 but {page} is missing")
            with gzip.open(page, "rb") as f:  # must be readable
                f.read(1)
            shutil.copyfile(page, out / f"{tid}.html.gz")
    with (out / "_index.jsonl").open("w", encoding="utf-8") as f:
        for tid in sorted(best):
            f.write(json.dumps(best[tid][1], ensure_ascii=False) + "\n")
    # status transition logs: union of lines
    seen: list[str] = []
    for src, _ in per_source:
        log = src / "_status_log.jsonl"
        if log.exists():
            for line in log.read_text(encoding="utf-8").splitlines():
                if line.strip() and line not in seen:
                    seen.append(line)
    if seen:
        (out / "_status_log.jsonl").write_text("\n".join(seen) + "\n", encoding="utf-8")

    merged_pages, merged_rows = _pages(out), len(best)
    problems = []
    for src, rows in per_source:
        if merged_pages < _pages(src):
            problems.append(f"merged has {merged_pages} pages, fewer than {src} ({_pages(src)})")
        if merged_rows < len(rows):
            problems.append(f"merged has {merged_rows} index rows, fewer than {src} ({len(rows)})")
    ok_rows = sum(1 for _, r in best.values() if r["status"] == 200)
    if merged_pages != ok_rows:
        problems.append(f"{ok_rows} rows with HTTP 200 but {merged_pages} page files")
    tids = sorted(best)
    missing = (tids[-1] - len(tids)) if tids else 0  # tids 1..max without any index row
    complete = bool(tids) and tids[0] == 1 and missing == 0
    if complete:
        (out / "_full_done").write_text("every tid from 1 to the highest was fetched\n", encoding="utf-8")
    report = {"sources": {str(s): {"index_rows": len(r), "pages": _pages(s)} for s, r in per_source},
              "merged_index_rows": merged_rows, "merged_pages": merged_pages, "duplicates": duplicates,
              "duplicates_replaced_by_fresher": replaced, "min_tid": tids[0] if tids else None,
              "max_tid": tids[-1] if tids else None, "tids_missing_from_index": missing, "complete": complete,
              "max_source_pages": max((_pages(s) for s, _ in per_source), default=0), "problems": problems}
    (out.parent / (out.name + "_report.json")).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if problems:
        raise SystemExit("merge checks FAILED:\n- " + "\n- ".join(problems))
    return report


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 3:
        print(__doc__)
        return 2
    report = merge_stores([Path(a) for a in args[1:]], Path(args[0]))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
