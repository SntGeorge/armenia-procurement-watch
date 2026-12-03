"""Red flags: lot-level competition indicators (single bid, all but one eliminated), decoy bids, small price drop,
repeat winner per buyer and co-bidding pairs.

Every flag is a RISK INDICATOR, not proof of anything. A flagged lot can be perfectly ordinary
(a niche product, a small buyer, a short deadline). Formulas, thresholds and caveats: ``docs/flags.md``.

    python -m apw.flags <raw dir> <output prefix, e.g. reports/flags>

writes the PUBLIC aggregate summary <prefix>_summary.md / .json (no buyer names, no ids) and the PRIVATE detail files
<prefix>_detail.md / .json (buyer names), <prefix>_lots.csv (one row per flagged lot, ``flags`` = ";"-joined),
<prefix>_buyers.csv, <prefix>_repeat_winners.csv and <prefix>_co_bidding.csv. Thresholds: ``config/flags.json``
(defaults in ``apw.flags_config``); optional third argument = another config file.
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
from apw.flags_config import DEFAULTS, load_config
from apw.flags_extra import co_bidding, lot_decoy, lot_price_drop, percentile, repeat_winners
from apw.outcomes import lot_outcome, lots_of
from apw.parse import ParseResult, parse_file
from apw.statuses import status_group

MIN_LOTS_FOR_BUYER_RANKING = DEFAULTS["min_lots_for_buyer_ranking"]  # default; a buyer with fewer lots is listed in the CSV but not ranked: shares are too noisy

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
                  "(it is in the protocol PDF, out of scope for now). Look at WHICH bids were rejected before reading anything into it. "
                  "Most rejected bids are above the estimate, so this flag largely reflects an automatic price check.",
    },
    "decoy": {
        "title": "Decoy bid",
        "formula": "a bid whose last price (incl. VAT) is at least `ratio` times the lot's estimated price (same currency)",
        "threshold": "last_price >= decoy.ratio * estimated_price (default 10), at least decoy.min_decoy_bids such bids",
        "caveat": "A typing error (an extra zero) looks the same. Estimates of 0 or in another currency are skipped. "
                  "Population: all lots with bids, including lots where every bid was rejected.",
    },
    "low_price_drop": {
        "title": "Small price drop with several bidders",
        "formula": "the winner's last price is less than `max_drop_pct` % below the estimated price, with at least `min_valid_bids` valid bids",
        "threshold": "(estimate - winner price) / estimate < low_price_drop.max_drop_pct % and n_valid >= low_price_drop.min_valid_bids",
        "caveat": "In a well-estimated market several honest bidders may stay near the estimate. The estimate may be set from the "
                  "same prices. Winner = valid place-1 bid; lots with `winner_unclear` are not in the population.",
    },
    "repeat_winner": {
        "title": "Repeat winner at a buyer",
        "formula": "one company won at least `min_share` of all the lots the buyer awarded",
        "threshold": "buyer won lots >= repeat_winner.min_won_lots, supplier share >= repeat_winner.min_share, "
                     "supplier tenders >= repeat_winner.min_tenders",
        "caveat": "A specialised buyer may have one capable supplier (a hospital and its only reagent distributor). Several lots of one "
                  "tender are correlated, hence the minimum on tenders. Individual entrepreneurs are never listed.",
    },
    "co_bidding": {
        "title": "Co-bidding pair",
        "formula": "two companies take part in the same tenders far more often than independence predicts",
        "threshold": "joint tenders >= co_bidding.min_joint_tenders, joint / min(own tenders) >= co_bidding.min_conditional_share, "
                     "lift >= co_bidding.min_lift, at least co_bidding.min_distinct_buyers buyers",
        "caveat": "Two small firms in one niche or one region meet often by chance. Co-bidding is also normal for a consortium or "
                  "related legal entities; it is a hint to look at the pair, not a finding.",
    },
}


def lot_flags(bids, cfg: dict | None = None) -> dict:
    """Facts and flags of one lot (``bids`` = the lot's Bid objects). With ``cfg`` the price flags are added too."""
    n_sub = len(bids)
    n_valid = sum(not b.rejected for b in bids)
    outcome = lot_outcome(bids)
    out = {"n_submitted": n_sub, "n_valid": n_valid, "outcome": outcome,
           "single_bid": n_sub == 1 and n_valid == 1,
           "eliminated_to_one": n_sub >= 2 and n_valid == 1}
    if cfg is not None:
        out.update(lot_decoy(bids, cfg))
        d = lot_price_drop(bids, cfg)
        out["drop_pct"] = None if d is None else d["drop_pct"]
        out["low_price_drop"] = bool(d and d["low_price_drop"])
    return out


def analyse(raw_dir: str | Path, synonyms_path: str | Path | None = None, config: dict | None = None) -> dict:
    raw = Path(raw_dir)
    syn = load_synonyms(synonyms_path)
    results: list[ParseResult] = []
    for tid, row in sorted(load_index(raw).items()):
        if row["status"] == 200:
            results.append(parse_file(raw / f"{tid}.html.gz", source_url=row["url"]))
    return analyse_results(results, syn, config)


def analyse_results(results: list[ParseResult], synonyms: dict[str, str] | None = None, config: dict | None = None) -> dict:
    cfg = config or load_config(None)
    min_lots = int(cfg["min_lots_for_buyer_ranking"])
    groups = {"awarded": "awarded", "evaluation": "evaluation"}
    summary: dict = {"flag_definitions": FLAGS, "thresholds": cfg, "groups": {}}
    flagged: dict[tuple, dict] = {}
    extra = Counter()
    drops: list[float] = []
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
                f = lot_flags(bids, cfg)
                c["lots_with_bids"] += 1
                c[f"outcome_{f['outcome']}"] += 1
                if gname == "awarded":
                    extra["lots_with_bids"] += 1
                    extra["decoy_lots"] += f["decoy"]
                    extra["decoy_bids"] += f["n_decoy_bids"]
                    extra["decoy_bids_rejected"] += f["decoy_rejected"]
                    if f["decoy"]:
                        extra["decoy_lots_valid_" + ("0" if f["n_valid"] == 0 else "1" if f["n_valid"] == 1 else "2plus")] += 1
                    if f["drop_pct"] is not None:
                        extra["drop_population"] += 1
                        extra["low_price_drop"] += f["low_price_drop"]
                        drops.append(f["drop_pct"])
                    names = [k for k in ("single_bid", "eliminated_to_one", "decoy", "low_price_drop") if f[k]]
                    if names:
                        valid = next((b for b in bids if not b.rejected), None)
                        flagged[(r.tender.tid, lot_no)] = {
                            "tid": r.tender.tid, "code": r.tender.code, "lot_no": lot_no, "buyer": buyer.name,
                            "n_submitted": f["n_submitted"], "n_valid": f["n_valid"], "outcome": f["outcome"],
                            "flags": ";".join(names),
                            "drop_pct": "" if f["drop_pct"] is None else round(f["drop_pct"], 2),
                            "max_decoy_ratio": round(f["max_ratio"], 1) if f["decoy"] else "",
                            # no profile of private persons: individual entrepreneurs keep no supplier id here
                            "valid_supplier_id": "" if valid is None or valid.is_individual_entrepreneur else (valid.supplier_id or ""),
                        }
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
    summary["min_lots_for_buyer_ranking"] = min_lots
    ranked = [b for b in buyer_rows if b["lots_with_valid_bid"] >= min_lots and not b["ambiguous_name"]]
    summary["buyers_ranked"] = len(ranked)
    summary["top_buyers_single_bid"] = sorted(ranked, key=lambda x: (-x["single_bid_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["top_buyers_eliminated_to_one"] = sorted(ranked, key=lambda x: (-x["eliminated_to_one_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["by_tender_status"] = _by_status(results)
    summary["buyers_overview"] = _buyers_overview(buyer_rows, min_lots)
    drops.sort()
    n_lots, n_drop = extra["lots_with_bids"], extra["drop_population"]
    rw_summary, rw_pairs = repeat_winners(results, synonyms, cfg)
    cb_summary, cb_pairs = co_bidding(results, synonyms, cfg)
    summary["extra_flags"] = {
        "population": "awarded tenders",
        "decoy": {"lots_with_bids": n_lots, "decoy_lots": extra["decoy_lots"],
                  "decoy_lots_pct": round(100 * extra["decoy_lots"] / n_lots, 2) if n_lots else 0.0,
                  "decoy_bids": extra["decoy_bids"], "decoy_bids_rejected": extra["decoy_bids_rejected"],
                  "decoy_lots_by_valid_bids": {"0": extra["decoy_lots_valid_0"], "1": extra["decoy_lots_valid_1"],
                                               "2 or more": extra["decoy_lots_valid_2plus"]}},
        "low_price_drop": {"lots_in_population": n_drop, "flagged": extra["low_price_drop"],
                           "flagged_pct": round(100 * extra["low_price_drop"] / n_drop, 2) if n_drop else 0.0,
                           "winner_drop_percentiles_pct": {str(p): percentile(drops, p) for p in (1, 5, 10, 25, 50, 75, 90)}},
        "repeat_winner": rw_summary,
        "co_bidding": cb_summary,
    }
    summary["_lots"] = sorted(flagged.values(), key=lambda x: (x["tid"], x["lot_no"]))
    summary["_repeat_pairs"] = rw_pairs
    summary["_co_pairs"] = cb_pairs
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


def _buyers_overview(buyer_rows: list[dict], min_lots: int = MIN_LOTS_FOR_BUYER_RANKING) -> dict:
    """Counts only: no buyer names, no ids (awarded tenders; names cut by the site are left out)."""
    named = [b for b in buyer_rows if not b["ambiguous_name"]]
    ranked = [b for b in named if b["lots_with_valid_bid"] >= min_lots]

    def bins(field: str) -> dict:
        return {label: sum(lo <= b[field] < hi for b in ranked) for label, lo, hi in _BINS}

    return {"buyers_with_lots_in_awarded_tenders": len(named),
            "buyers_with_a_single_bid_lot": sum(b["single_bid"] > 0 for b in named),
            "buyers_with_an_all_but_one_eliminated_lot": sum(b["eliminated_to_one"] > 0 for b in named),
            "ranked_buyers_min_lots": min_lots, "ranked_buyers": len(ranked),
            "ranked_buyers_by_single_bid_share": bins("single_bid_pct"),
            "ranked_buyers_by_all_but_one_eliminated_share": bins("eliminated_to_one_pct"),
            "buyer_names_cut_by_the_site_left_out": len(buyer_rows) - len(named)}


def public_summary(s: dict) -> dict:
    """The part of the summary that is safe to publish: aggregates only."""
    return {k: s[k] for k in ("flag_definitions", "thresholds", "groups", "by_tender_status", "buyers_overview", "extra_flags")}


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
    L += _extra_markdown(p)
    return "\n".join(L)


def _extra_markdown(p: dict) -> list[str]:
    """Aggregate numbers of the second batch (no names, no ids)."""
    e, t = p["extra_flags"], p["thresholds"]
    d, lp, rw, cb = e["decoy"], e["low_price_drop"], e["repeat_winner"], e["co_bidding"]
    pc = lp["winner_drop_percentiles_pct"]
    return ["## Second batch (awarded tenders)", "",
            f"Thresholds used: `{json.dumps({k: t[k] for k in ('decoy', 'repeat_winner', 'co_bidding', 'low_price_drop')})}` (config/flags.json).", "",
            f"- **Decoy bids** (last price >= {t['decoy']['ratio']}x estimate): {d['decoy_lots']} of {d['lots_with_bids']} lots with bids ({d['decoy_lots_pct']}%); "
            f"{d['decoy_bids']} such bids, {d['decoy_bids_rejected']} of them rejected. Decoy lots by number of valid bids left: "
            f"0: {d['decoy_lots_by_valid_bids']['0']}, 1: {d['decoy_lots_by_valid_bids']['1']}, 2 or more: {d['decoy_lots_by_valid_bids']['2 or more']}.",
            f"- **Small price drop** (winner < {t['low_price_drop']['max_drop_pct']}% below estimate, >= {t['low_price_drop']['min_valid_bids']} valid bids): "
            f"{lp['flagged']} of {lp['lots_in_population']} lots ({lp['flagged_pct']}%). Winner's drop percentiles 1/5/10/25/50/75/90: "
            f"{pc['1']} / {pc['5']} / {pc['10']} / {pc['25']} / {pc['50']} / {pc['75']} / {pc['90']} %.",
            f"- **Repeat winner** (share >= {int(t['repeat_winner']['min_share'] * 100)}% of a buyer's won lots, buyer >= {t['repeat_winner']['min_won_lots']} won lots): "
            f"{rw['buyers_evaluated']} buyers evaluated, {rw['buyers_flagged']} with a flagged supplier, {rw['pairs_flagged']} buyer-supplier pairs; "
            f"they cover {rw['won_lots_in_flagged_pairs_pct']}% of the won lots of evaluated buyers.",
            f"- **Co-bidding pairs** (>= {t['co_bidding']['min_joint_tenders']} joint tenders, share >= {int(t['co_bidding']['min_conditional_share'] * 100)}%, lift >= {t['co_bidding']['min_lift']}): "
            f"{cb['pairs_flagged']} pairs among {cb['suppliers_with_enough_tenders']} suppliers with enough tenders ({cb['tenders_considered']} tenders considered), "
            f"{cb['suppliers_in_flagged_pairs']} suppliers involved.", ""]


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
    L += _extra_markdown(s)
    if s.get("_repeat_pairs"):
        L += ["## Repeat winner: top 15 buyer-supplier pairs (private)", "",
              table([(p["buyer"], p["supplier_id"], p["supplier_name"], f"{p['won_lots']}/{p['buyer_won_lots']}", f"{p['share_pct']}%", p["tenders"])
                     for p in s["_repeat_pairs"][:15]], ("buyer", "supplier id", "supplier", "won / buyer's won", "share", "tenders")), ""]
    if s.get("_co_pairs"):
        L += ["## Co-bidding: top 15 pairs (private)", "",
              table([(p["supplier_a"], p["name_a"], p["supplier_b"], p["name_b"], p["joint_tenders"], f"{p['share_pct']}%", p["lift"], p["distinct_buyers"])
                     for p in s["_co_pairs"][:15]], ("id A", "A", "id B", "B", "joint tenders", "share", "lift", "buyers")), ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print("usage: python -m apw.flags <raw dir> <output prefix, e.g. reports/flags> [config json, default config/flags.json]")
        return 2
    cfg = load_config(args[2] if len(args) == 3 else "config/flags.json")
    s = analyse(args[0], "data/buyer_synonyms.csv", cfg)
    lots, buyers = s.pop("_lots"), s.pop("_buyers")
    rw_pairs, co_pairs = s.pop("_repeat_pairs"), s.pop("_co_pairs")
    prefix = Path(args[1])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    name = prefix.name
    prefix.with_name(name + "_summary.json").write_text(json.dumps(public_summary(s), ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_summary.md").write_text(to_markdown_public(s), encoding="utf-8")
    prefix.with_name(name + "_detail.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_detail.md").write_text(to_markdown({**s, "_repeat_pairs": rw_pairs, "_co_pairs": co_pairs}), encoding="utf-8")
    for suffix, rows in (("_lots.csv", lots), ("_buyers.csv", buyers), ("_repeat_winners.csv", rw_pairs), ("_co_bidding.csv", co_pairs)):
        with prefix.with_name(prefix.name + suffix).open("w", encoding="utf-8", newline="") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    g = s["groups"]["awarded"]
    print(f"awarded: {g['lots_with_valid_bid']} lots with a valid bid; single bid {g['single_bid_pct']}%, "
          f"all but one eliminated {g['eliminated_to_one_pct']}% -> {prefix}_summary.md (public); names stay in {prefix}_detail.* / _lots.csv / _buyers.csv / _repeat_winners.csv / _co_bidding.csv (git-ignored)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
