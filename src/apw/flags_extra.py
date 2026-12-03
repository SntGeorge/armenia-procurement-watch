"""Red flags, second batch: decoy bids, small price drop, repeat winner, co-bidding.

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


# --------------------------------------------------------------------------- decoy
def lot_decoy(bids: list[Bid], cfg: dict) -> dict:
    """Bids whose LAST price (incl. VAT) is at least ``ratio`` times the lot's estimated price (same currency)."""
    ratio = Decimal(str(cfg["decoy"]["ratio"]))
    hits = [b for b in bids if _comparable(b) and b.last_price >= ratio * b.estimated_price]
    return {"decoy": len(hits) >= max(1, int(cfg["decoy"]["min_decoy_bids"])), "n_decoy_bids": len(hits),
            "decoy_rejected": sum(b.rejected for b in hits),
            "max_ratio": float(max((b.last_price / b.estimated_price for b in hits), default=0))}


# --------------------------------------------------------------------------- low price drop
def lot_price_drop(bids: list[Bid], cfg: dict) -> dict | None:
    """Winner's reduction from the estimate, %. None when the lot is not in the population
    (no winner, no comparable price, fewer valid bids than ``min_valid_bids``)."""
    w = winner_of(bids)
    n_valid = sum(not b.rejected for b in bids)
    if w is None or not _comparable(w) or n_valid < int(cfg["low_price_drop"]["min_valid_bids"]):
        return None
    drop = float((w.estimated_price - w.last_price) / w.estimated_price * 100)
    return {"drop_pct": drop, "low_price_drop": drop < float(cfg["low_price_drop"]["max_drop_pct"]), "n_valid": n_valid}


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, max(0, round(p / 100 * (len(sorted_vals) - 1))))
    return round(sorted_vals[i], 2)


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
            w = winner_of(bids)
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
        parts = frozenset(b.supplier_id for b in r.bids if b.supplier_id is not None and not b.is_individual_entrepreneur)
        for b in r.bids:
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
