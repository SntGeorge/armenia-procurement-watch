import gzip
import json
from datetime import datetime

from apw import collect as C
from apw.outcomes import competition, lot_outcome, mixed_outcome_examples, relaunch_candidates
from apw.parse import Bid, ParseResult, Tender


def bid(lot, place, rejected=False):
    return Bid(tid=1, lot_no=lot, place=place, supplier_name="S", participant_status="Rejected" if rejected else "", rejected=rejected)


def result(tid, status, code, lots):
    t = Tender(tid=tid, source_url="u", code=code, status=status, procurer="Buyer")
    bids = [bid(ln, p, rej) for ln, items in lots.items() for p, rej in items]
    return ParseResult(tender=t, lots=[], bids=bids, warnings=[])


def test_lot_outcome_kinds():
    assert lot_outcome([bid(1, 1), bid(1, 2, True)]) == "won"
    assert lot_outcome([bid(1, 1, True), bid(1, 2)]) == "winner_unclear"  # place 1 rejected, others valid
    assert lot_outcome([bid(1, 1, True)]) == "no_valid_bid"
    assert lot_outcome([]) == "no_valid_bid"


def test_competition_uses_lot_outcome_not_tender_status():
    awarded = result(1, "Finished", "A-1", {1: [(1, False)], 2: [(1, True)], 3: [(1, False), (2, False)], 4: [(1, True), (2, False)]})
    failed = result(2, "Failed", "A-2", {1: [(1, False)]})
    c = competition([awarded, failed], {"awarded"})
    assert (c["lots_with_bids"], c["lots_won"], c["lots_no_valid_bid"], c["lots_winner_unclear"]) == (4, 2, 1, 1)
    assert c["lots_with_valid_bid"] == 3 and c["single_valid_lots"] == 2  # lots 1 and 4
    assert c["single_submitted_lots"] == 2  # lots 1 and 2 (the rejected one still counts as submitted)
    assert competition([awarded, failed], {"failed"})["lots_won"] == 1  # a Failed tender can contain a lot with a winner
    assert competition([awarded], {"evaluation"})["tenders"] == 0


def test_mixed_examples_and_relaunch_candidates():
    mixed = result(5, "Award", "B-1", {1: [(1, False)], 2: [(1, True)]})
    same = result(6, "Award", "B-2", {1: [(1, False)]})
    assert [e["tid"] for e in mixed_outcome_examples([mixed, same], 3)] == [5]
    changed = result(10, "Changed", "C-1", {})
    new = result(12, "Finished", "C-1", {1: [(1, False)]})
    failed = result(20, "Failed", "D-1", {1: [(1, True)], 2: [(1, False), (2, False)]})
    failed_all_rejected = result(21, "Failed", "D-2", {1: [(1, True)]})
    rows = relaunch_candidates([changed, new, failed, failed_all_rejected])
    reasons = {(r["tid"], r["reason"]): r["related_tid"] for r in rows}
    assert reasons[(10, "changed_replaced")] == 12
    assert (20, "failed_with_valid_bids") in reasons and not any(t == 21 for t, _ in reasons)
    assert not any(t == 12 for t, _ in reasons)


def test_status_transition_is_logged(tmp_path):
    def page(status):
        return (f"<html><body><div class='de_g'><div class='de_t'>Code</div><div class='de_v'>X-1</div></div>"
                f"<div class='de_g'><div class='de_t'>Status</div><div class='de_v'>{status}</div></div></body></html>").encode()

    (tmp_path / "7.html.gz").write_bytes(gzip.compress(page("Award")))
    import threading
    lock = threading.Lock()
    C._log_status_change(tmp_path, 7, page("Award"), lock, lambda m: None)
    assert not (tmp_path / C.STATUS_LOG).exists()  # unchanged: nothing logged
    C._log_status_change(tmp_path, 7, page("Finished"), lock, lambda m: None)
    row = json.loads((tmp_path / C.STATUS_LOG).read_text().splitlines()[0])
    assert (row["tid"], row["old_status"], row["new_status"]) == (7, "Award", "Finished") and row["seen_at"]
    C._log_status_change(tmp_path, 99, page("Finished"), lock, lambda m: None)  # no old file: nothing to compare
    assert len((tmp_path / C.STATUS_LOG).read_text().splitlines()) == 1
