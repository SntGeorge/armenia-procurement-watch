"""Lot outcomes, lot-level competition metrics and candidates for a future "re-launch" flag.

A lot has its own outcome, independent of the tender status: inside one tender some lots get a winner
and others fail. The site shows no explicit "winner" column, so the outcome is derived from the bids table:

- ``won``              a bid that was NOT rejected has place 1
- ``winner_unclear``   valid (not rejected) bids exist, but the place-1 bid was rejected or there is no place 1;
                       the site does not say who got the lot (hypothesis: the next valid bid is considered)
- ``no_valid_bid``     the lot has no bids, or every bid was rejected (the lot failed)

All of this is a risk-analysis input, not a legal fact. See docs/statuses.md.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

from apw.parse import Bid, ParseResult
from apw.statuses import status_group


def lot_outcome(bids: Iterable[Bid]) -> str:
    valid = [b for b in bids if not b.rejected]
    if not valid:
        return "no_valid_bid"
    if any(b.place == 1 for b in valid):
        return "won"
    return "winner_unclear"


def lots_of(result: ParseResult) -> dict[int, list[Bid]]:
    lots: dict[int, list[Bid]] = defaultdict(list)
    for b in result.bids:
        lots[b.lot_no].append(b)
    return dict(lots)


def competition(results: Iterable[ParseResult], groups: set[str], cfg: dict | None = None) -> dict:
    """Competition metrics over the lots (with at least one bid) of tenders in ``groups`` (tender status groups).

    ``single_valid_pct`` = lots with exactly one valid bid / lots with at least one valid bid.
    The tender status only selects the population; every lot is judged by its own bids.
    Implausible bids (>= implausible_bid.ratio x estimate) are not participants: they are left out of every count.
    """
    from apw.flags_config import load_config  # local imports: flags_extra imports this module
    from apw.flags_extra import split_implausible
    cfg = cfg or load_config(None)
    outcomes: Counter[str] = Counter()
    valid_dist: Counter[int] = Counter()
    single_submitted = 0
    tenders = 0
    for r in results:
        if status_group(r.tender.status) not in groups:
            continue
        tenders += 1
        for all_bids in lots_of(r).values():
            bids = split_implausible(all_bids, cfg)[0]
            o = lot_outcome(bids)
            outcomes[o] += 1
            n_valid = sum(not b.rejected for b in bids)
            if n_valid:
                valid_dist[min(n_valid, 5)] += 1
            single_submitted += len(bids) == 1
    lots = sum(outcomes.values())
    with_valid = outcomes["won"] + outcomes["winner_unclear"]
    single_valid = valid_dist[1]
    return {
        "tenders": tenders,
        "lots_with_bids": lots,
        "lots_won": outcomes["won"],
        "lots_winner_unclear": outcomes["winner_unclear"],
        "lots_no_valid_bid": outcomes["no_valid_bid"],
        "lots_with_valid_bid": with_valid,
        "single_valid_lots": single_valid,
        "single_valid_pct": round(100 * single_valid / with_valid, 2) if with_valid else 0.0,
        "single_submitted_lots": single_submitted,
        "single_submitted_pct": round(100 * single_submitted / lots, 2) if lots else 0.0,
        "valid_bids_per_lot": {("5+" if k == 5 else str(k)): v for k, v in sorted(valid_dist.items())},
    }


def mixed_outcome_examples(results: Iterable[ParseResult], n: int = 3, groups: set[str] | None = None) -> list[dict]:
    """Tenders whose lots ended differently (some won, some failed), smallest first so they are readable."""
    found = []
    for r in results:
        if groups is not None and status_group(r.tender.status) not in groups:
            continue
        lots = lots_of(r)
        outs = {ln: lot_outcome(b) for ln, b in lots.items()}
        if len(set(outs.values())) >= 2:
            found.append({"tid": r.tender.tid, "code": r.tender.code, "status": r.tender.status, "lots": len(outs),
                          "outcomes": dict(Counter(outs.values())),
                          "sample": {ln: [(b.place, "rejected" if b.rejected else "valid")
                                          for b in sorted(lots[ln], key=lambda b: (b.place is None, b.place))][:4]
                                     for ln in sorted(outs)[:4]}})
    return sorted(found, key=lambda x: (x["lots"], x["tid"]))[:n]


RELAUNCH_FIELDS = ["tid", "code", "status", "reason", "related_tid", "buyer"]


def relaunch_candidates(results: Iterable[ParseResult]) -> list[dict]:
    """Rows for a future "re-launch" flag (this is only a marker for later work, not a flag yet).

    - ``failed_with_valid_bids``: status Failed although some lot had a not-rejected bid
    - ``changed_replaced``:      status Changed; ``related_tid`` = next tender with the same code (empty = not in data)
    - ``failed_relaunched``:     Failed tender with a later tender of the same code (related_tid)
    A tid with a later same-code tender is also what the daily update will see when the replacement is published.
    """
    results = list(results)
    by_code: dict[str, list[int]] = defaultdict(list)
    for r in results:
        if r.tender.code:
            by_code[r.tender.code].append(r.tender.tid)
    rows = []
    for r in results:
        t = r.tender
        later = sorted(x for x in by_code.get(t.code or "", []) if x > t.tid)
        related = later[0] if later else ""
        if t.status == "Changed":
            rows.append(_row(t, "changed_replaced", related))
        elif t.status == "Failed":
            if any(lot_outcome(b) != "no_valid_bid" for b in lots_of(r).values()):
                rows.append(_row(t, "failed_with_valid_bids", related))
            if related:
                rows.append(_row(t, "failed_relaunched", related))
    return sorted(rows, key=lambda x: (x["tid"], x["reason"]))


def _row(t, reason: str, related) -> dict:
    return {"tid": t.tid, "code": t.code, "status": t.status, "reason": reason, "related_tid": related, "buyer": t.procurer}
