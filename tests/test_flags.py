from apw.flags import analyse_results, lot_flags
from apw.parse import Bid, ParseResult, Tender


def bid(lot, place, rejected=False, supplier=1, ie=False):
    return Bid(tid=1, lot_no=lot, place=place, supplier_id=supplier, supplier_name="S", is_individual_entrepreneur=ie,
               participant_status="Rejected" if rejected else "", rejected=rejected)


def result(tid, status, buyer, lots):
    t = Tender(tid=tid, source_url="u", code=f"C-{tid}", status=status, procurer=buyer)
    bids = [bid(ln, p, rej, sup, ie) for ln, items in lots.items() for p, rej, sup, ie in items]
    return ParseResult(tender=t, lots=[], bids=bids, warnings=[])


def test_lot_flags_definitions():
    assert lot_flags([bid(1, 1)])["single_bid"] is True
    f = lot_flags([bid(1, 1), bid(1, 2, True), bid(1, 3, True)])
    assert f["eliminated_to_one"] and not f["single_bid"] and f["n_submitted"] == 3 and f["n_valid"] == 1
    assert not lot_flags([bid(1, 1), bid(1, 2)])["eliminated_to_one"]  # two valid bids: competition
    f = lot_flags([bid(1, 1, True)])  # the only bid was rejected: the lot failed, nothing to flag
    assert not f["single_bid"] and not f["eliminated_to_one"] and f["outcome"] == "no_valid_bid"
    f = lot_flags([bid(1, 1, True), bid(1, 2)])  # place 1 rejected, one valid left
    assert f["eliminated_to_one"] and f["outcome"] == "winner_unclear"


def test_analyse_counts_awarded_only_and_keeps_evaluation_apart():
    awarded = result(1, "Finished", "Buyer A", {
        1: [(1, False, 10, False)],                                   # single bid
        2: [(1, False, 11, False), (2, True, 12, False)],             # eliminated to one
        3: [(1, False, 13, False), (2, False, 14, False)],            # real competition
        4: [(1, True, 15, False)],                                    # failed lot: no valid bid
        5: [(1, False, 16, True)],                                    # single bid by an individual entrepreneur
    })
    evaluation = result(2, "Accept rating", "Buyer A", {1: [(1, False, 10, False)]})
    failed = result(3, "Failed", "Buyer A", {1: [(1, False, 10, False)]})
    s = analyse_results([awarded, evaluation, failed])
    g = s["groups"]["awarded"]
    assert (g["lots_with_bids"], g["lots_with_valid_bid"], g["lots_no_valid_bid"]) == (5, 4, 1)
    assert (g["single_bid"], g["eliminated_to_one"]) == (2, 1) and g["single_bid_pct"] == 50.0 and g["exactly_one_valid_pct"] == 75.0
    assert s["groups"]["evaluation"]["single_bid"] == 1 and s["groups"]["evaluation"]["tenders"] == 1
    rows = {(r["lot_no"], r["flag"]): r for r in s["_lots"]}
    assert set(rows) == {(1, "single_bid"), (2, "eliminated_to_one"), (5, "single_bid")}
    assert rows[(1, "single_bid")]["valid_supplier_id"] == 10
    assert rows[(5, "single_bid")]["valid_supplier_id"] == ""  # no profiles of private persons
    assert s["_buyers"][0]["lots_with_valid_bid"] == 4 and s["buyers_ranked"] == 0  # below the 20-lot ranking threshold


def test_buyer_ranking_needs_enough_lots():
    big = result(1, "Finished", "Big Buyer", {i: [(1, False, 1, False)] for i in range(1, 21)})  # 20 single-bid lots
    small = result(2, "Finished", "Small Buyer", {1: [(1, False, 1, False)]})
    s = analyse_results([big, small])
    assert s["buyers_ranked"] == 1 and s["top_buyers_single_bid"][0]["buyer"] == "Big Buyer"


def test_public_summary_has_no_names_or_ids_and_counts_affected_buyers():
    import json

    from apw.flags import public_summary, to_markdown_public
    a = result(1, "Finished", "Secret Buyer Ltd", {i: [(1, False, 424242, False)] for i in range(1, 21)})
    b = result(2, "Award", "Other Buyer", {1: [(1, False, 7, False), (2, True, 8, False)], 2: [(1, False, 7, False), (2, False, 9, False)]})
    s = analyse_results([a, b])
    pub = public_summary(s)
    text = json.dumps(pub, ensure_ascii=False) + to_markdown_public(s)
    assert "Secret Buyer" not in text and "Other Buyer" not in text and "424242" not in text
    assert s["by_tender_status"]["Finished"]["single_bid"] == 20 and s["by_tender_status"]["Award"]["eliminated_to_one"] == 1
    o = pub["buyers_overview"]
    assert o["buyers_with_lots_in_awarded_tenders"] == 2 and o["buyers_with_a_single_bid_lot"] == 1
    assert o["buyers_with_an_all_but_one_eliminated_lot"] == 1 and o["ranked_buyers"] == 1
    assert o["ranked_buyers_by_single_bid_share"]["75% and over"] == 1
    assert "top_buyers_single_bid" not in pub and "_lots" not in pub
