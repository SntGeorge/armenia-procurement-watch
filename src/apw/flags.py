"""Red flags, first batch: lot-level competition indicators.

Every flag is a RISK INDICATOR, not proof of anything. A flagged lot can be perfectly ordinary
(a niche product, a small buyer, a short deadline). Formulas, thresholds and caveats: ``docs/flags.md``.

    python -m apw.flags <raw dir> <output prefix, e.g. reports/flags>

writes the PUBLIC aggregate summary <prefix>_summary.md / .json (no buyer names, no ids) and the PRIVATE detail files
<prefix>_detail.md / .json (buyer names), <prefix>_lots.csv (one row per flagged lot) and <prefix>_buyers.csv.
The private files are git-ignored: they are not published before Stage 6.
Population: lots of tenders whose status group is ``awarded`` (headline); ``evaluation`` is reported separately.
The lot is judged by its OWN bids (see ``apw.outcomes.lot_outcome``), not by the tender status.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from apw.buyers import load_synonyms, normalize
from apw.collect import load_index
from apw.outcomes import lot_outcome, lots_of
from apw.parse import ParseResult, parse_file
from apw.statuses import status_group

MIN_LOTS_FOR_BUYER_RANKING = 20  # a buyer with fewer lots is listed in the CSV but not ranked: shares are too noisy

FLAGS: dict[str, dict[str, str]] = {
    "single_bid": {
        "title": "Single bid",
        "formula": "exactly 1 bid submitted in the lot AND it was not rejected (lot outcome `won`)",
        "threshold": "n_submitted == 1 and n_valid == 1",
        "caveat": "Niche goods, tiny lots, regional buyers or a short deadline give single bids without any wrongdoing. "
                  "The lot-level share is the signal; one lot proves nothing.",
    },
    "eliminated_to_one": {
        "title": "All but one eliminated",
        "formula": "2 or more bids submitted, exactly 1 not rejected (rejected = removed from the evaluation after the auction)",
        "threshold": "n_submitted >= 2 and n_valid == 1",
        "caveat": "Rejection is normal when bidders miss documents or bid above the estimate. The site does not show the reason "
                  "(it is in the protocol PDF, out of scope for now). Look at WHICH bids were rejected before reading anything into it.",
    },
}


def lot_flags(bids) -> dict:
    """Facts and flags of one lot (``bids`` = the lot's Bid objects)."""
    n_sub = len(bids)
    n_valid = sum(not b.rejected for b in bids)
    outcome = lot_outcome(bids)
    return {"n_submitted": n_sub, "n_valid": n_valid, "outcome": outcome,
            "single_bid": n_sub == 1 and n_valid == 1,
            "eliminated_to_one": n_sub >= 2 and n_valid == 1}


def analyse(raw_dir: str | Path, synonyms_path: str | Path | None = None) -> dict:
    raw = Path(raw_dir)
    syn = load_synonyms(synonyms_path)
    results: list[ParseResult] = []
    for tid, row in sorted(load_index(raw).items()):
        if row["status"] == 200:
            results.append(parse_file(raw / f"{tid}.html.gz", source_url=row["url"]))
    return analyse_results(results, syn)


def analyse_results(results: list[ParseResult], synonyms: dict[str, str] | None = None) -> dict:
    groups = {"awarded": "awarded", "evaluation": "evaluation"}
    summary: dict = {"flag_definitions": FLAGS, "groups": {}}
    flagged_rows: list[dict] = []
    buyers: dict[str, dict] = defaultdict(lambda: {"display": "", "ambiguous": False, "lots_with_valid_bid": 0,
                                                    "single_bid": 0, "eliminated_to_one": 0, "tids": set()})
    for gname in groups:
        c: Counter = Counter()
        for r in results:
            if status_group(r.tender.status) != gname:
                continue
            c["tenders"] += 1
            buyer = normalize(r.tender.procurer or "", synonyms)
            for lot_no, bids in lots_of(r).items():
                f = lot_flags(bids)
                c["lots_with_bids"] += 1
                c[f"outcome_{f['outcome']}"] += 1
                if f["n_valid"] == 0:
                    continue
                c["lots_with_valid_bid"] += 1
                c["single_bid"] += f["single_bid"]
                c["eliminated_to_one"] += f["eliminated_to_one"]
                if gname == "awarded":
                    bk = buyers[buyer.key]
                    bk["display"], bk["ambiguous"] = buyer.name, buyer.ambiguous
                    bk["lots_with_valid_bid"] += 1
                    bk["single_bid"] += f["single_bid"]
                    bk["eliminated_to_one"] += f["eliminated_to_one"]
                    bk["tids"].add(r.tender.tid)
                    if f["single_bid"] or f["eliminated_to_one"]:
                        valid = [b for b in bids if not b.rejected][0]
                        flagged_rows.append({
                            "tid": r.tender.tid, "code": r.tender.code, "lot_no": lot_no, "buyer": buyer.name,
                            "n_submitted": f["n_submitted"], "n_valid": f["n_valid"], "outcome": f["outcome"],
                            "flag": "single_bid" if f["single_bid"] else "eliminated_to_one",
                            # no profile of private persons: individual entrepreneurs keep no supplier id here
                            "valid_supplier_id": "" if valid.is_individual_entrepreneur else (valid.supplier_id or ""),
                        })
        base = c["lots_with_valid_bid"]
        summary["groups"][gname] = {
            "tenders": c["tenders"], "lots_with_bids": c["lots_with_bids"], "lots_with_valid_bid": base,
            "lots_no_valid_bid": c["outcome_no_valid_bid"],
            "single_bid": c["single_bid"], "single_bid_pct": round(100 * c["single_bid"] / base, 2) if base else 0.0,
            "eliminated_to_one": c["eliminated_to_one"],
            "eliminated_to_one_pct": round(100 * c["eliminated_to_one"] / base, 2) if base else 0.0,
            "exactly_one_valid_pct": round(100 * (c["single_bid"] + c["eliminated_to_one"]) / base, 2) if base else 0.0,
        }
    buyer_rows = []
    for key, b in buyers.items():
        n = b["lots_with_valid_bid"]
        buyer_rows.append({"buyer": b["display"], "ambiguous_name": b["ambiguous"], "tenders": len(b["tids"]),
                           "lots_with_valid_bid": n, "single_bid": b["single_bid"],
                           "single_bid_pct": round(100 * b["single_bid"] / n, 1),
                           "eliminated_to_one": b["eliminated_to_one"],
                           "eliminated_to_one_pct": round(100 * b["eliminated_to_one"] / n, 1)})
    buyer_rows.sort(key=lambda x: (-x["lots_with_valid_bid"], x["buyer"]))
    summary["min_lots_for_buyer_ranking"] = MIN_LOTS_FOR_BUYER_RANKING
    ranked = [b for b in buyer_rows if b["lots_with_valid_bid"] >= MIN_LOTS_FOR_BUYER_RANKING and not b["ambiguous_name"]]
    summary["buyers_ranked"] = len(ranked)
    summary["top_buyers_single_bid"] = sorted(ranked, key=lambda x: (-x["single_bid_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["top_buyers_eliminated_to_one"] = sorted(ranked, key=lambda x: (-x["eliminated_to_one_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["by_tender_status"] = _by_status(results)
    summary["buyers_overview"] = _buyers_overview(buyer_rows)
    summary["_lots"] = sorted(flagged_rows, key=lambda x: (x["tid"], x["lot_no"]))
    summary["_buyers"] = buyer_rows
    return summary


def _by_status(results: list[ParseResult]) -> dict:
    out: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        for bids in lots_of(r).values():
            f = lot_flags(bids)
            if f["n_valid"] == 0:
                continue
            c = out[str(r.tender.status)]
            c["lots_with_valid_bid"] += 1
            c["single_bid"] += f["single_bid"]
            c["eliminated_to_one"] += f["eliminated_to_one"]
    rows = {}
    for st, c in sorted(out.items(), key=lambda kv: -kv[1]["lots_with_valid_bid"]):
        n = c["lots_with_valid_bid"]
        rows[st] = {"group": status_group(st), "lots_with_valid_bid": n, "single_bid": c["single_bid"],
                    "single_bid_pct": round(100 * c["single_bid"] / n, 1), "eliminated_to_one": c["eliminated_to_one"],
                    "eliminated_to_one_pct": round(100 * c["eliminated_to_one"] / n, 1)}
    return rows


_BINS = [("under 10%", 0, 10), ("10-25%", 10, 25), ("25-50%", 25, 50), ("50-75%", 50, 75), ("75% and over", 75, 101)]


def _buyers_overview(buyer_rows: list[dict]) -> dict:
    """Counts only: no buyer names, no ids (awarded tenders; names cut by the site are left out)."""
    named = [b for b in buyer_rows if not b["ambiguous_name"]]
    ranked = [b for b in named if b["lots_with_valid_bid"] >= MIN_LOTS_FOR_BUYER_RANKING]

    def bins(field: str) -> dict:
        return {label: sum(lo <= b[field] < hi for b in ranked) for label, lo, hi in _BINS}

    return {"buyers_with_lots_in_awarded_tenders": len(named),
            "buyers_with_a_single_bid_lot": sum(b["single_bid"] > 0 for b in named),
            "buyers_with_an_all_but_one_eliminated_lot": sum(b["eliminated_to_one"] > 0 for b in named),
            "ranked_buyers_min_lots": MIN_LOTS_FOR_BUYER_RANKING, "ranked_buyers": len(ranked),
            "ranked_buyers_by_single_bid_share": bins("single_bid_pct"),
            "ranked_buyers_by_all_but_one_eliminated_share": bins("eliminated_to_one_pct"),
            "buyer_names_cut_by_the_site_left_out": len(buyer_rows) - len(named)}


def public_summary(s: dict) -> dict:
    """The part of the summary that is safe to publish: aggregates only."""
    return {k: s[k] for k in ("flag_definitions", "groups", "by_tender_status", "buyers_overview")}


def to_markdown_public(s: dict) -> str:
    def table(rows, head):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])

    p = public_summary(s)
    L = ["# Red flags, first batch: aggregate summary", "",
         "_Generated by `python -m apw.flags`. Aggregates only: no buyer names, no supplier ids. Every flag is a risk indicator, not proof; see `docs/flags.md`._", ""]
    for k, d in p["flag_definitions"].items():
        L.append(f"- **{d['title']}** (`{k}`): {d['formula']}. Caveat: {d['caveat']}")
    L += ["", "## Share of lots by tender group", "",
          "Denominator = lots with at least one valid (not rejected) bid. Headline group: `awarded`; `evaluation` tenders are not final and are shown separately.", "",
          table([(g, v["tenders"], v["lots_with_bids"], v["lots_no_valid_bid"], v["lots_with_valid_bid"],
                  f"{v['single_bid']} ({v['single_bid_pct']}%)", f"{v['eliminated_to_one']} ({v['eliminated_to_one_pct']}%)",
                  f"{v['exactly_one_valid_pct']}%") for g, v in p["groups"].items()],
                ("tender group", "tenders", "lots with bids", "no valid bid", "lots with valid bid", "single bid", "all but one eliminated", "exactly 1 valid bid (sum)")), "",
          "## Share of lots by tender status (site's own status; meaning of the labels is a hypothesis, see `statuses.md`)", "",
          table([(st, v["group"], v["lots_with_valid_bid"], f"{v['single_bid']} ({v['single_bid_pct']}%)",
                  f"{v['eliminated_to_one']} ({v['eliminated_to_one_pct']}%)") for st, v in p["by_tender_status"].items()],
                ("status", "group", "lots with valid bid", "single bid", "all but one eliminated")), ""]
    b = p["buyers_overview"]
    L += ["## Buyers affected (counts only, awarded tenders)", "",
          table([("buyers with lots in awarded tenders", b["buyers_with_lots_in_awarded_tenders"]),
                 ("... with at least one single-bid lot", b["buyers_with_a_single_bid_lot"]),
                 ("... with at least one 'all but one eliminated' lot", b["buyers_with_an_all_but_one_eliminated_lot"]),
                 (f"buyers with at least {b['ranked_buyers_min_lots']} lots (ranked)", b["ranked_buyers"]),
                 ("buyer names cut by the site (left out)", b["buyer_names_cut_by_the_site_left_out"])], ("metric", "buyers")), "",
          "Ranked buyers by their share of flagged lots:", "",
          table([(label, b["ranked_buyers_by_single_bid_share"][label], b["ranked_buyers_by_all_but_one_eliminated_share"][label])
                 for label, _, _ in _BINS], ("share of the buyer's lots", "buyers: single bid", "buyers: all but one eliminated")), ""]
    return "\n".join(L)


def to_markdown(s: dict) -> str:
    def table(rows, head):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])

    L = ["# Red flags, first batch: DETAIL WITH BUYER NAMES (private, git-ignored)", "",
         "_Generated by `python -m apw.flags`. Every flag is a risk indicator, not proof; see `docs/flags.md`._", ""]
    for k, d in s["flag_definitions"].items():
        L += [f"- **{d['title']}** (`{k}`): {d['formula']}. Caveat: {d['caveat']}"]
    L += ["", "## Shares of lots", "",
          "Denominator = lots with at least one valid (not rejected) bid. The headline group is `awarded`; `evaluation` tenders are not final and are shown separately.", "",
          table([(g, v["tenders"], v["lots_with_bids"], v["lots_no_valid_bid"], v["lots_with_valid_bid"],
                  f"{v['single_bid']} ({v['single_bid_pct']}%)", f"{v['eliminated_to_one']} ({v['eliminated_to_one_pct']}%)",
                  f"{v['exactly_one_valid_pct']}%") for g, v in s["groups"].items()],
                ("tender group", "tenders", "lots with bids", "no valid bid", "lots with valid bid", "single bid", "all but one eliminated", "exactly 1 valid bid (sum)")), ""]
    n = s["min_lots_for_buyer_ranking"]
    for key, title in (("top_buyers_single_bid", "single-bid share"), ("top_buyers_eliminated_to_one", "'all but one eliminated' share")):
        L += [f"## Buyers with the highest {title}", "",
              f"Only buyers with at least {n} lots in awarded tenders (names cut by the site excluded). Risk indicator, not proof; check the lots before drawing any conclusion.", "",
              table([(b["buyer"], b["tenders"], b["lots_with_valid_bid"], f"{b['single_bid']} ({b['single_bid_pct']}%)",
                      f"{b['eliminated_to_one']} ({b['eliminated_to_one_pct']}%)") for b in s[key]],
                    ("buyer", "tenders", "lots with valid bid", "single bid", "all but one eliminated")), ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m apw.flags <raw dir> <output prefix, e.g. reports/flags>")
        return 2
    s = analyse(args[0], "data/buyer_synonyms.csv")
    lots, buyers = s.pop("_lots"), s.pop("_buyers")
    prefix = Path(args[1])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    name = prefix.name
    prefix.with_name(name + "_summary.json").write_text(json.dumps(public_summary(s), ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_summary.md").write_text(to_markdown_public(s), encoding="utf-8")
    prefix.with_name(name + "_detail.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_detail.md").write_text(to_markdown(s), encoding="utf-8")
    for suffix, rows in (("_lots.csv", lots), ("_buyers.csv", buyers)):
        with prefix.with_name(prefix.name + suffix).open("w", encoding="utf-8", newline="") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    g = s["groups"]["awarded"]
    print(f"awarded: {g['lots_with_valid_bid']} lots with a valid bid; single bid {g['single_bid_pct']}%, "
          f"all but one eliminated {g['eliminated_to_one_pct']}% -> {prefix}_summary.md (public); names stay in {prefix}_detail.* / _lots.csv / _buyers.csv (git-ignored)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
