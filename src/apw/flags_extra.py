"""Red flags, second batch: implausible bids (information), cheaper bid rejected, small price drop, repeat winner, co-bidding.

Every flag is a RISK INDICATOR, not proof. Thresholds come from ``config/flags.json`` (see ``apw.flags_config``);
formulas and caveats are in ``docs/flags.md``. Functions here are pure: they take parsed bids and a config dict.
Individual entrepreneurs never get a supplier id in any output (no profiles of private persons).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations

from apw.buyers import normalize
from apw.outcomes import lot_outcome, lots_of
from apw.parse import Bid, ParseResult
from apw.statuses import status_group

MAX_PARTICIPANTS_FOR_PAIRS = 50  # a tender with more participants is skipped for co-bidding (pairs grow quadratically)


def _same_currency(b: Bid) -> bool:
    return (b.estimated_currency or "AMD") == (b.last_currency or "AMD")


def _comparable(b: Bid) -> bool:
    return b.estimated_price is not None and b.estimated_price > 0 and b.last_price is not None and _same_currency(b)


def winner_of(bids: list[Bid]) -> Bid | None:
    """The place-1 bid that was not rejected (lot outcome ``won``); None otherwise."""
    for b in bids:
        if b.place == 1 and not b.rejected:
            return b
    return None


# --------------------------------------------------------------------------- implausible bids
# Price basis (checked on the data, see docs/flags.md): the ESTIMATE is compared with the bid's price INCLUDING VAT
# (`last_price`; no winner with VAT is above the estimate); the PLACES on the site are ranked by the value WITHOUT VAT
# (`last_value`; 100% of multi-bid lots). So "above the estimate" uses last_price, "cheaper than" uses last_value.
def is_implausible(b: Bid, cfg: dict) -> bool:
    """Implausible bid: last price (incl. VAT) at least ``implausible_bid.ratio`` times the estimate, same currency. Not a participant."""
    return _comparable(b) and b.last_price >= Decimal(str(cfg["implausible_bid"]["ratio"])) * b.estimated_price


def split_implausible(bids: list[Bid], cfg: dict) -> tuple[list[Bid], list[Bid]]:
    """-> (real participants, implausible bids). Test participants are in neither list: they are not participants at all."""
    real = [b for b in bids if not b.is_test_participant and not is_implausible(b, cfg)]
    return real, [b for b in bids if not b.is_test_participant and is_implausible(b, cfg)]


def best_valid(bids: list[Bid]) -> Bid | None:
    """The valid (not rejected) bid with the lowest place: the winner, or the likely one when place 1 was rejected."""
    valid = [b for b in bids if not b.rejected]
    return min(valid, key=lambda b: (b.place is None, b.place or 0), default=None)


def lot_cheaper_rejected(bids: list[Bid]) -> int:
    """Rejected bids that are cheaper than the best valid bid (by the value without VAT, the site's own ranking)
    and not above the estimate (price incl. VAT). Such a bid was removed for a reason other than the price."""
    ref = best_valid(bids)
    if ref is None or ref.last_value is None:
        return 0
    n = 0
    for b in bids:
        if (b.rejected and b.last_value is not None and b.last_value < ref.last_value and _comparable(b)
                and b.last_price <= b.estimated_price and (b.last_currency or "AMD") == (ref.last_currency or "AMD")):
            n += 1
    return n


# --------------------------------------------------------------------------- price drop
def winner_drop(bids: list[Bid]) -> float | None:
    """Winner's reduction from the estimate, % (price incl. VAT vs estimate). None: no winner or not comparable."""
    w = winner_of(bids)
    if w is None or not _comparable(w):
        return None
    return float((w.estimated_price - w.last_price) / w.estimated_price * 100)


def lot_price_drop(bids: list[Bid], cfg: dict) -> dict | None:
    """Population of ``low_price_drop``: lots with a comparable winner and at least ``min_valid_bids`` valid bids."""
    d = winner_drop(bids)
    n_valid = sum(not b.rejected for b in bids)
    if d is None or n_valid < int(cfg["low_price_drop"]["min_valid_bids"]):
        return None
    return {"drop_pct": d, "low_price_drop": d < float(cfg["low_price_drop"]["max_drop_pct"]), "n_valid": n_valid}


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, max(0, round(p / 100 * (len(sorted_vals) - 1))))
    return round(sorted_vals[i], 2)


# --------------------------------------------------------------------------- short submission window
def submission_days(t) -> float | None:
    """Days from publish_time to bid_end_time (site-local times), None if either is missing."""
    if t.publish_time is None or t.bid_end_time is None:
        return None
    return (t.bid_end_time - t.publish_time).total_seconds() / 86400


def short_submission(rows: list[dict], cfg: dict) -> tuple[dict, list[dict], list[dict]]:
    """Flag = the window for bids is shorter than ``short_submission.min_days``.

    ``rows``: one dict per awarded tender with both times: tid, code, buyer_key, buyer, ambiguous, publish_time, bid_end_time, days.
    Returns (public summary, flagged tenders, per-buyer rows). Buyers are evaluated from ``buyer_min_tenders`` tenders on;
    ``buyer_min_share`` is the share of a buyer's tenders with a short window that counts as "typically short".
    """
    c = cfg["short_submission"]
    lo, floor = float(c["min_days"]), float(c["floor_days"])
    rows = sorted(rows, key=lambda r: r["tid"])
    days = sorted(r["days"] for r in rows)
    n = len(rows)
    flagged = [r for r in rows if r["days"] < lo]
    edges = sorted({floor, lo, 8.0, 10.0, 15.0})
    labels = [f"< {edges[0]:g}"] + [f"{a:g} to < {b:g}" for a, b in zip(edges, edges[1:])] + [f"{edges[-1]:g} and over"]
    hist = dict.fromkeys(labels, 0)
    for d in days:
        i = sum(d >= e for e in edges)
        hist[labels[i]] += 1
    per: dict[str, dict] = defaultdict(lambda: {"name": "", "n": 0, "short": 0})
    for r in rows:
        if r["ambiguous"]:
            continue
        b = per[r["buyer_key"]]
        b["name"] = r["buyer"]
        b["n"] += 1
        b["short"] += r["days"] < lo
    evaluated = {k: b for k, b in per.items() if b["n"] >= int(c["buyer_min_tenders"])}
    typical = [b for b in evaluated.values() if b["short"] / b["n"] >= float(c["buyer_min_share"])]
    buyer_rows = sorted(({"buyer": b["name"], "tenders_with_times": b["n"], "short": b["short"],
                          "short_pct": round(100 * b["short"] / b["n"], 1)} for b in evaluated.values()),
                        key=lambda x: (-x["short_pct"], -x["tenders_with_times"], x["buyer"]))
    summary = {"population": "awarded tenders with both times", "tenders_with_times": n, "flagged": len(flagged),
               "flagged_pct": round(100 * len(flagged) / n, 2) if n else 0.0,
               "below_floor": sum(d < floor for d in days),
               "days_percentiles": {str(p): percentile(days, p) for p in (1, 5, 10, 25, 50, 75, 90, 99)},
               "days_histogram": hist,
               "buyers": {"min_tenders": int(c["buyer_min_tenders"]), "min_share_pct": round(100 * float(c["buyer_min_share"])),
                          "evaluated": len(evaluated), "typically_short": len(typical)}}
    out = [{"tid": r["tid"], "code": r["code"], "buyer": r["buyer"], "publish_time": str(r["publish_time"]),
            "bid_end_time": str(r["bid_end_time"]), "days": round(r["days"], 3)} for r in flagged]
    return summary, out, buyer_rows


# --------------------------------------------------------------------------- repeat winner
def repeat_winners(results: list[ParseResult], synonyms: dict[str, str] | None, cfg: dict) -> tuple[dict, list[dict]]:
    """Per buyer: share of its won lots (outcome ``won``) that went to one supplier.

    Share = supplier's won lots / ALL won lots of the buyer (including lots won by individual entrepreneurs,
    who are counted in the denominator but never listed). Buyers whose name was cut by the site are skipped.
    """
    c = cfg["repeat_winner"]
    per_buyer: dict[str, dict] = defaultdict(lambda: {"name": "", "won": 0, "sup": defaultdict(lambda: {"name": "", "lots": 0, "tids": set()})})
    skipped_ambiguous = 0
    for r in results:
        if status_group(r.tender.status) != "awarded":
            continue
        buyer = normalize(r.tender.procurer or "", synonyms)
        for bids in lots_of(r).values():
            w = winner_of(split_implausible(bids, cfg)[0])
            if w is None:
                continue
            if buyer.ambiguous:
                skipped_ambiguous += 1
                continue
            bk = per_buyer[buyer.key]
            bk["name"] = buyer.name
            bk["won"] += 1
            if w.is_individual_entrepreneur or w.supplier_id is None:
                continue
            s = bk["sup"][w.supplier_id]
            s["name"] = w.supplier_name
            s["lots"] += 1
            s["tids"].add(r.tender.tid)
    evaluated = {k: b for k, b in per_buyer.items() if b["won"] >= int(c["min_won_lots"])}
    pairs: list[dict] = []
    for k, b in evaluated.items():
        for sid, s in b["sup"].items():
            share = s["lots"] / b["won"]
            if share >= float(c["min_share"]) and len(s["tids"]) >= int(c["min_tenders"]):
                pairs.append({"buyer": b["name"], "supplier_id": sid, "supplier_name": s["name"], "won_lots": s["lots"],
                              "buyer_won_lots": b["won"], "share_pct": round(100 * share, 1), "tenders": len(s["tids"])})
    pairs.sort(key=lambda p: (-p["share_pct"], -p["won_lots"], p["buyer"]))
    total_won = sum(b["won"] for b in evaluated.values())
    summary = {"buyers_with_won_lots": len(per_buyer), "buyers_evaluated": len(evaluated),
               "buyers_flagged": len({p["buyer"] for p in pairs}), "pairs_flagged": len(pairs),
               "won_lots_in_evaluated_buyers": total_won, "won_lots_in_flagged_pairs": sum(p["won_lots"] for p in pairs),
               "won_lots_in_flagged_pairs_pct": round(100 * sum(p["won_lots"] for p in pairs) / total_won, 2) if total_won else 0.0,
               "lots_of_buyers_with_cut_names_skipped": skipped_ambiguous}
    return summary, pairs


# --------------------------------------------------------------------------- co-bidding
def co_bidding(results: list[ParseResult], synonyms: dict[str, str] | None, cfg: dict) -> tuple[dict, list[dict]]:
    """Pairs of suppliers that take part in the same tenders more often than independence would predict.

    Unit = tender (lots of one tender are not independent). Participant = any bid in the tender, rejected or not.
    For a pair: ``joint`` = tenders with both, ``share`` = joint / min(n_a, n_b), ``lift`` = joint * N / (n_a * n_b)
    where N = awarded tenders with at least one company bidder. A pair is flagged when joint, share, lift and the
    number of distinct buyers all reach the thresholds. Individual entrepreneurs are ignored.
    """
    c = cfg["co_bidding"]
    tenders: list[tuple[frozenset, str]] = []
    names: dict[int, str] = {}
    skipped = 0
    for r in results:
        if status_group(r.tender.status) != "awarded":
            continue
        real = split_implausible(r.bids, cfg)[0]  # implausible bids are not participants
        parts = frozenset(b.supplier_id for b in real if b.supplier_id is not None and not b.is_individual_entrepreneur)
        for b in real:
            if b.supplier_id is not None and not b.is_individual_entrepreneur:
                names.setdefault(b.supplier_id, b.supplier_name)
        if not parts:
            continue
        if len(parts) > MAX_PARTICIPANTS_FOR_PAIRS:
            skipped += 1
            continue
        tenders.append((parts, normalize(r.tender.procurer or "", synonyms).key))
    n_total = len(tenders)
    n_of: Counter = Counter()
    for parts, _ in tenders:
        n_of.update(parts)
    min_joint = int(c["min_joint_tenders"])
    candidates = {s for s, n in n_of.items() if n >= min_joint}
    joint: Counter = Counter()
    buyers: dict[tuple[int, int], set] = defaultdict(set)
    for parts, buyer in tenders:
        for pair in combinations(sorted(parts & candidates), 2):
            joint[pair] += 1
            buyers[pair].add(buyer)
    rows: list[dict] = []
    for (a, b), j in joint.items():
        if j < min_joint:
            continue
        share = j / min(n_of[a], n_of[b])
        lift = j * n_total / (n_of[a] * n_of[b])
        if share >= float(c["min_conditional_share"]) and lift >= float(c["min_lift"]) and len(buyers[(a, b)]) >= int(c["min_distinct_buyers"]):
            rows.append({"supplier_a": a, "name_a": names[a], "supplier_b": b, "name_b": names[b], "joint_tenders": j,
                         "tenders_a": n_of[a], "tenders_b": n_of[b], "share_pct": round(100 * share, 1),
                         "lift": round(lift, 1), "distinct_buyers": len(buyers[(a, b)])})
    rows.sort(key=lambda p: (-p["joint_tenders"], -p["share_pct"], p["supplier_a"], p["supplier_b"]))
    summary = {"tenders_considered": n_total, "tenders_skipped_too_many_participants": skipped,
               "suppliers_with_enough_tenders": len(candidates), "pairs_with_enough_joint_tenders": sum(v >= min_joint for v in joint.values()),
               "pairs_flagged": len(rows), "suppliers_in_flagged_pairs": len({r["supplier_a"] for r in rows} | {r["supplier_b"] for r in rows})}
    return summary, rows
