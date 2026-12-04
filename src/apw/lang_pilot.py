"""Pilot report for the hy/ru crawl: parser warnings, English -> hy -> ru examples, individual-entrepreneur masking check.

    python -m apw.lang_pilot <English raw dir> <hy dir> <ru dir> <report.md> [<tids file>]

Reads only pages already saved (no requests). The report contains company names: it is git-ignored (``reports/lang_pilot*``).
"""
from __future__ import annotations

import sys
from pathlib import Path

import json

from apw.lang_names import entrepreneur_supplier_ids, mask_names, parse_names_file
from apw.parse import _INDIVIDUAL, MASKED_NAME, parse_file


def _tids(d: Path) -> set[int]:
    return {int(p.name.split(".")[0]) for p in d.glob("*.html.gz")}


def _index(d: Path) -> dict[int, int]:
    f = d / "_index.jsonl"
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []
    return {r["tid"]: r["status"] for r in rows}


def report(en_dir: Path, hy_dir: Path, ru_dir: Path, wanted: list[int] | None = None) -> str:
    tids = sorted(_tids(hy_dir) & _tids(ru_dir) & _tids(en_dir))
    out = [f"# Language pilot: {len(tids)} tids with an English, an Armenian and a Russian page", ""]
    if wanted is not None:
        en_i, hy_i, ru_i = _index(en_dir), _index(hy_dir), _index(ru_dir)
        lost = [t for t in wanted if t not in tids]
        out += [f"## Coverage: {len(wanted)} tids asked for, {len(tids)} complete", ""]
        out += [f"- {t}: English index {en_i.get(t, 'absent')}, hy {hy_i.get(t, 'not requested')}, ru {ru_i.get(t, 'not requested')}"
                f"{'' if (en_dir / f'{t}.html.gz').exists() else ', English page file missing'}" for t in lost] or ["all complete"]
        out.append("")
    rows = []
    for tid in tids:
        en = parse_file(en_dir / f"{tid}.html.gz")
        hy = parse_names_file(hy_dir / f"{tid}.html.gz", "hy")
        ru = parse_names_file(ru_dir / f"{tid}.html.gz", "ru")
        rows.append((tid, en, hy, ru))
    out += ["## Parser warnings", ""]
    n_warn = 0
    for tid, en, hy, ru in rows:
        for lang, r in (("hy", hy), ("ru", ru)):
            for w in r.warnings:
                n_warn += 1
                out.append(f"- {tid} {lang}: {w}")
    out += [] if n_warn else ["none"]
    out += ["", "## Checks against the English page", ""]
    bad = 0
    for tid, en, hy, ru in rows:
        for lang, r in (("hy", hy), ("ru", ru)):
            miss = [k for k in ("code", "title", "buyer") if not getattr(r, k)]
            en_ids = {(b.lot_no, b.supplier_id) for b in en.bids}
            ids = {(p.lot_no, p.supplier_id) for p in r.participants}
            same_code = r.code == en.tender.code
            if miss or en_ids != ids or not same_code:
                bad += 1
                out.append(f"- {tid} {lang}: missing {miss}; participants only in English {sorted(en_ids - ids)[:3]}; only in {lang} {sorted(ids - en_ids)[:3]}; code equals English: {same_code}")
    out += [] if bad else ["every page: code equals the English code, title/buyer found, participants = the English bids (lot, supplier id)"]
    out += ["", "## Examples: English -> hy -> ru", ""]
    ex = 0
    for tid, en, hy, ru in rows:
        if ex >= 5:
            break
        if not (hy.title and ru.title and en.tender.title):
            continue
        ex += 1
        out += [f"### {tid}",
                f"- title: {en.tender.title} -> {hy.title} -> {ru.title}",
                f"- buyer: {en.tender.procurer} -> {hy.buyer} -> {ru.buyer}"]
        hyp = {(p.lot_no, p.supplier_id): p for p in hy.participants}
        rup = {(p.lot_no, p.supplier_id): p for p in ru.participants}
        shown = 0
        for b in en.bids:
            k = (b.lot_no, b.supplier_id)
            if k in hyp and k in rup and not b.is_individual_entrepreneur and shown < 3:
                out.append(f"- participant (lot {b.lot_no}): {b.supplier_name} -> {hyp[k].name} -> {rup[k].name}")
                shown += 1
    out += ["", "## Individual entrepreneurs", ""]
    tot = {"en": 0, "hy": 0, "ru": 0}
    leaks, odd = [], []
    for tid, en, hy, ru in rows:
        tot["en"] += sum(b.is_individual_entrepreneur for b in en.bids)
        for lang, r in (("hy", hy), ("ru", ru)):
            flagged = [p for p in r.participants if p.is_individual_entrepreneur]
            tot[lang] += len(flagged)
            m = mask_names(r)
            for p in m.participants:
                if p.is_individual_entrepreneur and (p.name != MASKED_NAME or p.supplier_id is not None):
                    leaks.append((tid, lang, p.name))
                if not p.is_individual_entrepreneur and _INDIVIDUAL.search(p.name):
                    leaks.append((tid, lang, p.name))
            en_ie = {(b.lot_no, b.supplier_id) for b in en.bids if b.is_individual_entrepreneur}
            lang_ie = {(p.lot_no, p.supplier_id) for p in flagged}
            if en_ie != lang_ie:   # English says individual entrepreneur, the translation does not (or the reverse)
                odd.append((tid, lang, sorted(en_ie ^ lang_ie), [p.name for p in r.participants if (p.lot_no, p.supplier_id) in (en_ie ^ lang_ie)]))
    extra = set()
    for tid, en, hy, ru in rows:
        found = entrepreneur_supplier_ids(hy, ru)
        late = {b.supplier_id for b in en.bids if b.supplier_id in found and not b.is_individual_entrepreneur}
        extra |= late
        if late:
            out.append(f"- {tid}: English name has no marker but hy/ru do: " + "; ".join(
                f"{b.supplier_name!r}" for b in en.bids if b.supplier_id in late and not b.is_individual_entrepreneur))
    out += [f"- suppliers that only the hy/ru pages reveal as entrepreneurs (English name has no marker): {len(extra)} -> `entrepreneur_supplier_ids` + `mask_individual_entrepreneurs(extra_ids=...)`", ""]
    out += [f"- bids marked as individual entrepreneurs: English {tot['en']}, hy {tot['hy']}, ru {tot['ru']} (all masked by `mask_names`)",
            f"- unmasked after masking: {len(leaks)}" + "".join(f"\n  - {t} {l}: {n}" for t, l, n in leaks),
            f"- English and translation disagree on who is an entrepreneur: {len(odd)}" + "".join(f"\n  - {t} {l}: {k} {n}" for t, l, k, n in odd)]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if len(a) not in (4, 5):
        print(__doc__)
        return 2
    wanted = [int(x) for x in Path(a[4]).read_text(encoding="utf-8").split()] if len(a) == 5 else None
    Path(a[3]).write_text(report(Path(a[0]), Path(a[1]), Path(a[2]), wanted), encoding="utf-8")
    print(f"report written to {a[3]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
