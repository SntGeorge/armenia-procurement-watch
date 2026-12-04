"""Red flags: lot-level competition indicators (single bid, all but one eliminated), implausible bids (information),
cheaper bid rejected, small price drop, one bidder without a drop, repeat winner per buyer and co-bidding pairs.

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
from apw.flags_extra import (co_bidding, lot_cheaper_rejected, lot_price_drop, percentile, repeat_winners, short_submission,
                             split_implausible, submission_days, winner_drop)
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
    "implausible_bid": {
        "title": "Implausible bid (information, not a risk flag)",
        "formula": "a bid whose last price (incl. VAT) is at least `ratio` times the lot's estimated price (same currency)",
        "threshold": "last_price >= implausible_bid.ratio * estimated_price (default 10)",
        "caveat": "Implausible bids are not counted as participants: `n_submitted_real` excludes them and single_bid / eliminated_to_one use the real bids. "
                  "A bid with an extra zero typed by mistake looks the same. Estimates of 0 or in another currency are not comparable, so such bids stay real.",
    },
    "low_price_drop": {
        "title": "Small price drop with several bidders",
        "formula": "the winner's last price is less than `max_drop_pct` % below the estimated price, with at least `min_valid_bids` valid bids",
        "threshold": "(estimate - winner price) / estimate < low_price_drop.max_drop_pct % and n_valid >= low_price_drop.min_valid_bids",
        "caveat": "In a well-estimated market several honest bidders may stay near the estimate. The estimate may be set from the "
                  "same prices. Winner = valid place-1 bid; lots with `winner_unclear` are not in the population.",
    },
    "cheaper_rejected": {
        "title": "Cheaper bid rejected",
        "formula": "a real bid was rejected although it was cheaper than the best valid bid (value without VAT, the site's ranking) and not above the estimate (price incl. VAT)",
        "threshold": "exists rejected real bid with last_value < best valid last_value and last_price <= estimate",
        "caveat": "The reason is in the protocol PDF (not collected): missing documents or a formal non-compliance are common reasons. "
                  "Possible only where place 1 was rejected, because places follow the value without VAT.",
    },
    "single_bid_no_drop": {
        "title": "One real bidder and no price drop",
        "formula": "exactly one real bid (valid) and the winner's price is less than `max_drop_pct` % below the estimate",
        "threshold": "single_bid and (estimate - price) / estimate < single_bid_no_drop.max_drop_pct %",
        "caveat": "A buyer may set the estimate close to the market price and a niche supplier bid exactly at it. Combination flag: both parts are weak alone.",
    },
    "short_submission": {
        "title": "Short bidding window",
        "formula": "fewer than `min_days` days between publish_time and bid_end_time of the tender",
        "threshold": "(bid_end_time - publish_time) < short_submission.min_days days (default 7.5), awarded tenders with both times",
        "caveat": "The window has a practical floor of about 7 days: very few tenders are shorter, so the flag marks the buyers who always use "
                  "the shortest window, not an anomaly. It is common (see the summary) and weak alone; the share per buyer is the signal. "
                  "Windows below `floor_days` are counted separately as a data check (a bid_end_time before publish_time is a data error).",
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
    """Facts and flags of one lot (``bids`` = the lot's Bid objects).

    Implausible bids (>= implausible_bid.ratio x estimate) are not participants: counts, outcome and flags use the real bids only.
    """
    cfg = cfg or load_config(None)
    real, implausible = split_implausible(list(bids), cfg)
    n_sub = len(real)
    n_valid = sum(not b.rejected for b in real)
    drop = winner_drop(real)
    price_drop = lot_price_drop(real, cfg)
    single = n_sub == 1 and n_valid == 1
    return {"n_submitted_raw": len(bids), "n_implausible": len(implausible), "n_implausible_not_rejected": sum(not b.rejected for b in implausible),
            "max_implausible_ratio": float(max((b.last_price / b.estimated_price for b in implausible), default=0)),
            "n_submitted": n_sub, "n_valid": n_valid, "outcome": lot_outcome(real),
            "single_bid": single, "eliminated_to_one": n_sub >= 2 and n_valid == 1,
            "drop_pct": drop, "low_price_drop": bool(price_drop and price_drop["low_price_drop"]),
            "in_low_drop_population": price_drop is not None,
            "single_bid_no_drop": bool(single and drop is not None and drop < float(cfg["single_bid_no_drop"]["max_drop_pct"])),
            "n_cheaper_rejected": lot_cheaper_rejected(real), "has_rejected": n_sub > n_valid}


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
    short_rows: list[dict] = []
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
            days = submission_days(r.tender) if gname == "awarded" else None
            if days is not None:
                short_rows.append({"tid": r.tender.tid, "code": r.tender.code, "buyer_key": buyer.key, "buyer": buyer.name,
                                   "ambiguous": buyer.ambiguous, "publish_time": r.tender.publish_time,
                                   "bid_end_time": r.tender.bid_end_time, "days": days})
            for lot_no, bids in lots_of(r).items():
                f = lot_flags(bids, cfg)
                c["lots_with_bids"] += 1
                c[f"outcome_{f['outcome']}"] += 1
                if f["n_submitted"] == 0:
                    c["lots_only_implausible_bids"] += 1
                if gname == "awarded":
                    extra["lots_with_bids"] += 1
                    extra["implausible_lots"] += f["n_implausible"] > 0
                    extra["implausible_bids"] += f["n_implausible"]
                    extra["implausible_bids_not_rejected"] += f["n_implausible_not_rejected"]
                    if f["n_implausible"]:
                        extra["implausible_lots_real_valid_" + ("0" if f["n_valid"] == 0 else "1" if f["n_valid"] == 1 else "2plus")] += 1
                    if f["in_low_drop_population"]:
                        extra["drop_population"] += 1
                        extra["low_price_drop"] += f["low_price_drop"]
                    if f["drop_pct"] is not None:
                        drops.append(f["drop_pct"])
                    if f["single_bid"] and f["drop_pct"] is not None:
                        extra["sbnd_population"] += 1
                    extra["sbnd"] += f["single_bid_no_drop"]
                    if f["has_rejected"] and f["n_valid"]:
                        extra["rejected_population"] += 1
                    names = [k for k in ("single_bid", "eliminated_to_one", "low_price_drop", "single_bid_no_drop") if f[k]]
                    if f["n_cheaper_rejected"]:
                        names.append("cheaper_rejected")
                    if names:
                        valid = next((b for b in bids if not b.rejected), None)
                        flagged[(r.tender.tid, lot_no)] = {
                            "tid": r.tender.tid, "code": r.tender.code, "lot_no": lot_no, "buyer": buyer.name,
                            "n_submitted_raw": f["n_submitted_raw"], "n_submitted_real": f["n_submitted"], "n_valid": f["n_valid"],
                            "outcome": f["outcome"], "flags": ";".join(names),
                            "drop_pct": "" if f["drop_pct"] is None else round(f["drop_pct"], 2),
                            "n_implausible_bids": f["n_implausible"], "n_cheaper_rejected": f["n_cheaper_rejected"],
                            # no profile of private persons: individual entrepreneurs keep no supplier id here
                            "valid_supplier_id": "" if valid is None or valid.is_individual_entrepreneur else (valid.supplier_id or ""),
                        }
                if f["n_valid"] == 0:
                    continue
                c["lots_with_valid_bid"] += 1
                c["single_bid"] += f["single_bid"]
                c["eliminated_to_one"] += f["eliminated_to_one"]
                c["single_bid_no_drop"] += f["single_bid_no_drop"]
                c["cheaper_rejected"] += f["n_cheaper_rejected"] > 0
                if gname == "awarded":
                    extra["cheaper_rejected"] += f["n_cheaper_rejected"] > 0
                    bk = buyers[buyer.key]
                    bk["display"], bk["ambiguous"] = buyer.name, buyer.ambiguous
                    bk["lots_with_valid_bid"] += 1
                    bk["single_bid"] += f["single_bid"]
                    bk["eliminated_to_one"] += f["eliminated_to_one"]
                    bk["tids"].add(r.tender.tid)
        summary["groups"][gname] = _group_summary(c)
    buyer_rows = []
    for key, b in buyers.items():
        n = b["lots_with_valid_bid"]
        buyer_rows.append({"buyer": b["display"], "ambiguous_name": b["ambiguous"], "tenders": len(b["tids"]),
                           "lots_with_valid_bid": n, "single_bid": b["single_bid"],
                           "single_bid_pct": round(100 * b["single_bid"] / n, 1),
                           "eliminated_to_one": b["eliminated_to_one"],
                           "eliminated_to_one_pct": round(100 * b["eliminated_to_one"] / n, 1)})
    buyer_sections(summary, buyer_rows, min_lots)
    summary["by_tender_status"] = _by_status(results, cfg)
    drops.sort()
    rw_summary, rw_pairs = repeat_winners(results, synonyms, cfg)
    cb_summary, cb_pairs = co_bidding(results, synonyms, cfg)
    sh_summary, sh_tenders, sh_buyers = short_submission(short_rows, cfg)
    summary["extra_flags"] = _extra_flags(extra, drops, summary["groups"]["awarded"], rw_summary, cb_summary, sh_summary)
    summary["_short_tenders"], summary["_short_buyers"] = sh_tenders, sh_buyers
    summary["_lots"] = sorted(flagged.values(), key=lambda x: (x["tid"], x["lot_no"]))
    summary["_repeat_pairs"] = rw_pairs
    summary["_co_pairs"] = cb_pairs
    summary["_buyers"] = buyer_rows
    return summary


def _group_summary(c: Counter) -> dict:
    """Group block of the summary from the raw counters (shared with ``apw.flags_sql``)."""
    base = c["lots_with_valid_bid"]

    def pct(x: int) -> float:
        return round(100 * x / base, 2) if base else 0.0

    return {"tenders": c["tenders"], "lots_with_bids": c["lots_with_bids"], "lots_with_valid_bid": base,
            "lots_no_valid_bid": c["outcome_no_valid_bid"], "lots_only_implausible_bids": c["lots_only_implausible_bids"],
            "single_bid": c["single_bid"], "single_bid_pct": pct(c["single_bid"]),
            "eliminated_to_one": c["eliminated_to_one"], "eliminated_to_one_pct": pct(c["eliminated_to_one"]),
            "single_bid_no_drop": c["single_bid_no_drop"], "single_bid_no_drop_pct": pct(c["single_bid_no_drop"]),
            "cheaper_rejected": c["cheaper_rejected"], "cheaper_rejected_pct": pct(c["cheaper_rejected"]),
            "exactly_one_valid_pct": pct(c["single_bid"] + c["eliminated_to_one"])}


def _extra_flags(extra: Counter, drops: list[float], g: dict, rw_summary: dict, cb_summary: dict, short_summary_: dict) -> dict:
    """The ``extra_flags`` block from raw counters (shared with ``apw.flags_sql``). ``drops`` must be sorted."""
    n_lots, n_drop = extra["lots_with_bids"], extra["drop_population"]
    return {
        "population": "awarded tenders",
        "implausible_bid": {"lots_with_bids": n_lots, "lots_with_implausible_bids": extra["implausible_lots"],
                     "lots_with_implausible_bids_pct": round(100 * extra["implausible_lots"] / n_lots, 2) if n_lots else 0.0,
                     "implausible_bids": extra["implausible_bids"], "implausible_bids_not_rejected": extra["implausible_bids_not_rejected"],
                     "implausible_lots_by_real_valid_bids": {"0": extra["implausible_lots_real_valid_0"], "1": extra["implausible_lots_real_valid_1"],
                                                      "2 or more": extra["implausible_lots_real_valid_2plus"]}},
        "cheaper_rejected": {"lots_with_valid_bid": g["lots_with_valid_bid"], "lots_with_a_rejected_real_bid": extra["rejected_population"],
                             "flagged": extra["cheaper_rejected"],
                             "flagged_pct_of_lots_with_valid_bid": g["cheaper_rejected_pct"],
                             "flagged_pct_of_lots_with_a_rejected_bid": round(100 * extra["cheaper_rejected"] / extra["rejected_population"], 2) if extra["rejected_population"] else 0.0},
        "single_bid_no_drop": {"single_bid_lots_with_comparable_price": extra["sbnd_population"], "flagged": extra["sbnd"],
                               "flagged_pct_of_those": round(100 * extra["sbnd"] / extra["sbnd_population"], 2) if extra["sbnd_population"] else 0.0},
        "low_price_drop": {"lots_in_population": n_drop, "flagged": extra["low_price_drop"],
                           "flagged_pct": round(100 * extra["low_price_drop"] / n_drop, 2) if n_drop else 0.0,
                           "winner_drop_percentiles_pct": {str(p): percentile(drops, p) for p in (1, 5, 10, 25, 50, 75, 90)}},
        "short_submission": short_summary_,
        "repeat_winner": rw_summary,
        "co_bidding": cb_summary,
    }


def buyer_sections(summary: dict, buyer_rows: list[dict], min_lots: int) -> None:
    """Rank buyers and add the buyer blocks to ``summary`` (shared with ``apw.flags_sql``)."""
    buyer_rows.sort(key=lambda x: (-x["lots_with_valid_bid"], x["buyer"]))
    summary["min_lots_for_buyer_ranking"] = min_lots
    ranked = [b for b in buyer_rows if b["lots_with_valid_bid"] >= min_lots and not b["ambiguous_name"]]
    summary["buyers_ranked"] = len(ranked)
    summary["top_buyers_single_bid"] = sorted(ranked, key=lambda x: (-x["single_bid_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["top_buyers_eliminated_to_one"] = sorted(ranked, key=lambda x: (-x["eliminated_to_one_pct"], -x["lots_with_valid_bid"]))[:10]
    summary["buyers_overview"] = _buyers_overview(buyer_rows, min_lots)


def _by_status(results: list[ParseResult], cfg: dict | None = None) -> dict:
    out: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        for bids in lots_of(r).values():
            f = lot_flags(bids, cfg)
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
    j, cr, sb, lp, rw, cb = e["implausible_bid"], e["cheaper_rejected"], e["single_bid_no_drop"], e["low_price_drop"], e["repeat_winner"], e["co_bidding"]
    ss = e["short_submission"]
    sp, sbk = ss["days_percentiles"], ss["buyers"]
    pc = lp["winner_drop_percentiles_pct"]
    jv = j["implausible_lots_by_real_valid_bids"]
    return ["## More flags (awarded tenders)", "",
            f"Thresholds used: `{json.dumps({k: t[k] for k in ('implausible_bid', 'repeat_winner', 'co_bidding', 'low_price_drop', 'single_bid_no_drop', 'short_submission')})}` (config/flags.json).", "",
            f"- **Implausible bids** (information, not a risk flag; last price >= {t['implausible_bid']['ratio']}x estimate, not counted as participants): "
            f"{j['lots_with_implausible_bids']} of {j['lots_with_bids']} lots with bids ({j['lots_with_implausible_bids_pct']}%); {j['implausible_bids']} such bids, "
            f"{j['implausible_bids_not_rejected']} of them not rejected. Lots with implausible bids by number of real valid bids: 0: {jv['0']}, 1: {jv['1']}, 2 or more: {jv['2 or more']}.",
            f"- **Cheaper bid rejected**: {cr['flagged']} lots ({cr['flagged_pct_of_lots_with_valid_bid']}% of lots with a valid bid; "
            f"{cr['flagged_pct_of_lots_with_a_rejected_bid']}% of the {cr['lots_with_a_rejected_real_bid']} lots that have a rejected real bid).",
            f"- **One real bidder, no price drop** (< {t['single_bid_no_drop']['max_drop_pct']}% below estimate): {sb['flagged']} of {sb['single_bid_lots_with_comparable_price']} "
            f"single-bid lots with a comparable price ({sb['flagged_pct_of_those']}%).",
            f"- **Small price drop** (winner < {t['low_price_drop']['max_drop_pct']}% below estimate, >= {t['low_price_drop']['min_valid_bids']} valid bids): "
            f"{lp['flagged']} of {lp['lots_in_population']} lots ({lp['flagged_pct']}%). Percentiles 1/5/10/25/50/75/90 of the winner's drop over all lots with a comparable winner: "
            f"{pc['1']} / {pc['5']} / {pc['10']} / {pc['25']} / {pc['50']} / {pc['75']} / {pc['90']} %.",
            f"- **Short bidding window** (< {t['short_submission']['min_days']} days from publication to the bid deadline): {ss['flagged']} of {ss['tenders_with_times']} tenders ({ss['flagged_pct']}%); "
            f"{ss['below_floor']} tenders below {t['short_submission']['floor_days']} days (data check). Days percentiles 1/5/10/25/50/75/90/99: "
            f"{sp['1']} / {sp['5']} / {sp['10']} / {sp['25']} / {sp['50']} / {sp['75']} / {sp['90']} / {sp['99']}. "
            f"Histogram: {', '.join(f'{k}: {v}' for k, v in ss['days_histogram'].items())}. "
            f"Buyers with at least {sbk['min_tenders']} tenders: {sbk['evaluated']}; {sbk['typically_short']} of them use a short window in {sbk['min_share_pct']}% or more of their tenders.",
            f"- **Repeat winner** (share >= {int(t['repeat_winner']['min_share'] * 100)}% of a buyer's won lots, buyer >= {t['repeat_winner']['min_won_lots']} won lots, >= {t['repeat_winner']['min_tenders']} tenders): "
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


def write_outputs(s: dict, prefix: Path) -> None:
    """Write the public summary and the private (git-ignored) detail files. ``s`` is consumed (private keys are popped)."""
    lots, buyers = s.pop("_lots"), s.pop("_buyers")
    rw_pairs, co_pairs = s.pop("_repeat_pairs"), s.pop("_co_pairs")
    sh_tenders, sh_buyers = s.pop("_short_tenders"), s.pop("_short_buyers")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    name = prefix.name
    prefix.with_name(name + "_summary.json").write_text(json.dumps(public_summary(s), ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_summary.md").write_text(to_markdown_public(s), encoding="utf-8")
    prefix.with_name(name + "_detail.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    prefix.with_name(name + "_detail.md").write_text(to_markdown({**s, "_repeat_pairs": rw_pairs, "_co_pairs": co_pairs}), encoding="utf-8")
    for suffix, rows in (("_lots.csv", lots), ("_buyers.csv", buyers), ("_repeat_winners.csv", rw_pairs), ("_co_bidding.csv", co_pairs),
                         ("_short_submission.csv", sh_tenders), ("_short_submission_buyers.csv", sh_buyers)):
        with prefix.with_name(prefix.name + suffix).open("w", encoding="utf-8", newline="") as f:
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    g = s["groups"]["awarded"]
    print(f"awarded: {g['lots_with_valid_bid']} lots with a valid bid; single bid {g['single_bid_pct']}%, "
          f"all but one eliminated {g['eliminated_to_one_pct']}% -> {prefix}_summary.md (public); names stay in {prefix}_detail.* and the other "
          f"{prefix}_*.csv files (git-ignored)")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3):
        print("usage: python -m apw.flags <raw dir> <output prefix, e.g. reports/flags> [config json, default config/flags.json]")
        return 2
    cfg = load_config(args[2] if len(args) == 3 else "config/flags.json")
    write_outputs(analyse(args[0], "data/buyer_synonyms.csv", cfg), Path(args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
