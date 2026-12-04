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
    rows = {(r["lot_no"], r["flags"]): r for r in s["_lots"]}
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


# ---------------------------------------------------------------- second batch
from decimal import Decimal as D  # noqa: E402

from apw.flags_config import DEFAULTS, load_config  # noqa: E402
from apw.flags_extra import co_bidding, lot_price_drop, repeat_winners  # noqa: E402
from apw.outcomes import lots_of  # noqa: E402


def pbid(lot, place, last, est, rejected=False, supplier=1, ie=False, cur="AMD"):
    return Bid(tid=1, lot_no=lot, place=place, supplier_id=supplier, supplier_name=f"S{supplier}", is_individual_entrepreneur=ie,
               estimated_price=D(est), last_price=D(last), estimated_currency=cur, last_currency=cur,
               participant_status="Rejected" if rejected else "", rejected=rejected)


def vbid(place, value, vat, est, rejected=False, supplier=1):
    """Bid with value without VAT and price incl. VAT, as on the site."""
    return Bid(tid=1, lot_no=20, place=place, supplier_id=supplier, supplier_name=f"S{supplier}", estimated_price=D(est),
               last_value=D(value), last_vat_pct=D(vat), last_price=D(value) * (1 + D(vat) / 100),
               estimated_currency="AMD", last_currency="AMD", participant_status="Rejected" if rejected else "", rejected=rejected)


def test_implausible_bid_is_not_a_participant():
    cfg = load_config(None)
    from apw.flags_extra import is_implausible
    assert is_implausible(pbid(1, 1, 1000, 100), cfg) is True and not is_implausible(pbid(1, 1, 999, 100), cfg)       # exactly 10x
    assert not is_implausible(pbid(1, 1, 5000, 0), cfg)                                                           # estimate 0: not comparable
    b = pbid(1, 1, 5000, 100)
    b.last_currency = "USD"
    assert not is_implausible(b, cfg)
    # tid 37603 lot 7: estimate 60000, winner 60000, two rejected bids of 8e8 and 5.76e11 -> ONE real participant
    f = lot_flags([pbid(7, 1, 60000, 60000), pbid(7, 2, 800000000, 60000, True), pbid(7, 3, 576000000000, 60000, True)])
    assert f["n_submitted_raw"] == 3 and f["n_implausible"] == 2 and f["n_submitted"] == 1
    assert f["single_bid"] and not f["eliminated_to_one"] and f["outcome"] == "won"
    # a real rejected bid keeps eliminated_to_one
    f = lot_flags([pbid(7, 1, 60000, 60000), pbid(7, 2, 70000, 60000, True)])
    assert f["eliminated_to_one"] and not f["single_bid"]
    # only implausible bids: nobody real took part
    f = lot_flags([pbid(7, 1, 900000, 60000, True)])
    assert f["n_submitted"] == 0 and f["outcome"] == "no_valid_bid" and not f["single_bid"]


def test_tid_16951_lot_20_cheaper_rejected_places_follow_value_without_vat():
    # place 1 rejected: 150000 without VAT (180000 with VAT 20%); place 2 valid: 170000, no VAT; place 3 rejected: 260000; estimate 250000
    bids = [vbid(1, 150000, 20, 250000, True, 1), vbid(2, 170000, 0, 250000, False, 2), vbid(3, 260000, 0, 250000, True, 3)]
    # the site ranks by value without VAT: ascending values, but NOT ascending prices incl. VAT
    assert [b.last_value for b in bids] == sorted(b.last_value for b in bids)
    assert bids[0].last_price > bids[1].last_price
    f = lot_flags(bids)
    assert f["outcome"] == "winner_unclear" and f["n_submitted"] == 3 and f["n_valid"] == 1
    assert f["eliminated_to_one"] and f["n_cheaper_rejected"] == 1 and f["n_implausible"] == 0
    # the estimate is compared with the price incl. VAT: 260000 > 250000 so place 3 is not a "cheaper" rejection by definition
    assert vbid(3, 260000, 0, 250000).last_price > D(250000)
    # a rejected bid above the estimate (incl. VAT) is not flagged even if its value without VAT is below the winner's
    pricey = [vbid(1, 210000, 20, 250000, True, 1), vbid(2, 220000, 0, 250000, False, 2)]  # 252000 incl. VAT > estimate
    assert lot_flags(pricey)["n_cheaper_rejected"] == 0
    # normal lot: winner is place 1, nothing is cheaper
    assert lot_flags([vbid(1, 100000, 0, 250000), vbid(2, 120000, 0, 250000, True)])["n_cheaper_rejected"] == 0


def test_single_bid_no_drop_combination():
    cfg = load_config(None)
    assert lot_flags([pbid(1, 1, 995, 1000)], cfg)["single_bid_no_drop"] is True       # 0.5 % below the estimate
    assert lot_flags([pbid(1, 1, 990, 1000)], cfg)["single_bid_no_drop"] is False      # exactly 1 %: not below the threshold
    assert lot_flags([pbid(1, 1, 1000, 1000), pbid(1, 2, 1000, 1000)], cfg)["single_bid_no_drop"] is False  # two real bidders
    assert lot_flags([pbid(1, 1, 80, 0)], cfg)["single_bid_no_drop"] is False          # no comparable estimate
    # implausible bids do not make it a competition: one real bidder remains
    assert lot_flags([pbid(1, 1, 1000, 1000), pbid(1, 2, 50000, 1000, True)], cfg)["single_bid_no_drop"] is True


def test_low_price_drop_needs_winner_and_enough_valid_bids():
    cfg = load_config(None)  # < 1 %, at least 3 valid bids
    three = [pbid(1, 1, 995, 1000, supplier=1), pbid(1, 2, 999, 1000, supplier=2), pbid(1, 3, 1000, 1000, supplier=3)]
    assert lot_price_drop(three, cfg)["low_price_drop"] is True
    assert lot_price_drop(three[:2], cfg) is None                                        # two valid bids: out of the population
    assert lot_price_drop([pbid(1, 1, 900, 1000), *three[1:]], cfg)["low_price_drop"] is False
    unclear = [pbid(1, 1, 995, 1000, True), *three[1:]]
    assert lot_price_drop(unclear, cfg) is None                                          # place 1 rejected: no winner


def test_config_defaults_override_and_validation(tmp_path):
    assert load_config(tmp_path / "missing.json") == DEFAULTS
    f = tmp_path / "c.json"
    f.write_text('{"implausible_bid": {"ratio": 5}}')
    c = load_config(f)
    assert c["implausible_bid"]["ratio"] == 5 and c["low_price_drop"] == DEFAULTS["low_price_drop"]
    f.write_text('{"implausible_bid": {"ratioo": 5}}')
    import pytest
    with pytest.raises(ValueError):
        load_config(f)
    f.write_text('{"implausible_bid": {"ratio": -1}}')
    with pytest.raises(ValueError):
        load_config(f)


def _won(tid, buyer, supplier, lots=1, ie=False):
    t = Tender(tid=tid, source_url="u", code=f"C-{tid}", status="Finished", procurer=buyer)
    bids = [pbid(n, 1, 90, 100, supplier=supplier, ie=ie) for n in range(1, lots + 1)]
    return ParseResult(tender=t, lots=[], bids=bids, warnings=[])


def test_repeat_winner_share_thresholds_and_entrepreneurs():
    cfg = load_config(None)  # share >= 0.5, buyer >= 20 won lots, supplier >= 5 tenders
    rs = [_won(i, "Buyer A", 7) for i in range(1, 13)] + [_won(100 + i, "Buyer A", 100 + i) for i in range(10)]  # 12 of 22
    summ, pairs = repeat_winners(rs, None, cfg)
    assert summ["buyers_evaluated"] == 1 and len(pairs) == 1 and pairs[0]["supplier_id"] == 7 and pairs[0]["share_pct"] == 54.5
    few = [_won(i, "Buyer B", 7) for i in range(1, 4)] + [_won(100 + i, "Buyer B", 100 + i) for i in range(30)]
    assert repeat_winners(few, None, cfg)[1] == []                                       # share and tenders below threshold
    small = [_won(i, "Buyer C", 7) for i in range(1, 10)]
    assert repeat_winners(small, None, cfg)[0]["buyers_evaluated"] == 0                 # fewer than 20 lots: not evaluated
    ie = [_won(i, "Buyer D", 8, ie=True) for i in range(1, 25)]
    summ, pairs = repeat_winners(ie, None, cfg)
    assert summ["buyers_evaluated"] == 1 and pairs == []                                 # entrepreneur never listed


def _tender(tid, buyer, suppliers):
    t = Tender(tid=tid, source_url="u", code=f"C-{tid}", status="Finished", procurer=buyer)
    return ParseResult(tender=t, lots=[], bids=[pbid(1, i + 1, 90, 100, supplier=s) for i, s in enumerate(suppliers)], warnings=[])


def test_co_bidding_pairs_need_lift_share_and_distinct_buyers():
    cfg = load_config(None)  # joint >= 8, share >= .7, lift >= 3, >= 2 buyers
    rs = [_tender(i, f"Buyer {i % 2}", [1, 2]) for i in range(10)]                       # 1 and 2 always together
    rs += [_tender(100 + i, "Buyer 9", [3, 4 + i]) for i in range(40)]                   # noise
    summ, pairs = co_bidding(rs, None, cfg)
    assert [(p["supplier_a"], p["supplier_b"], p["joint_tenders"]) for p in pairs] == [(1, 2, 10)]
    assert pairs[0]["share_pct"] == 100.0 and pairs[0]["distinct_buyers"] == 2
    same_buyer = [_tender(i, "Buyer 0", [1, 2]) for i in range(10)] + [_tender(100 + i, "Buyer 9", [3, 4 + i]) for i in range(40)]
    assert co_bidding(same_buyer, None, cfg)[1] == []                                    # one buyer only
    everywhere = [_tender(i, f"Buyer {i % 3}", [1, 2]) for i in range(20)]               # everyone bids everywhere: lift 1
    assert co_bidding(everywhere, None, cfg)[1] == []


def test_summary_extra_section_has_no_names_or_ids():
    import json

    from apw.flags import public_summary, to_markdown_public
    rs = [_won(i, "Secret Buyer Ltd", 424242) for i in range(1, 26)]
    s = analyse_results(rs)
    text = json.dumps(public_summary(s), ensure_ascii=False) + to_markdown_public(s)
    assert "Secret Buyer" not in text and "424242" not in text and "S424242" not in text
    assert s["extra_flags"]["repeat_winner"]["pairs_flagged"] == 1 and "thresholds" in public_summary(s)
    assert s["_lots"] == [] or all("flags" in r for r in s["_lots"])


def test_real_page_tid_16951_lot_20():
    """The saved page itself (tests/fixtures/tid_16951_Finished.html.gz), not hand-made bids."""
    from pathlib import Path

    from apw.parse import parse_file
    r = parse_file(Path(__file__).parent / "fixtures" / "tid_16951_Finished.html.gz")
    bids = sorted(lots_of(r)[20], key=lambda b: b.place)
    assert [(b.place, b.rejected, float(b.last_value), float(b.last_price)) for b in bids] == [
        (1, True, 150000.0, 180000.0), (2, False, 170000.0, 170000.0), (3, True, 260000.0, 260000.0)]
    assert all(float(b.estimated_price) == 250000.0 for b in bids)
    # places follow the value without VAT, the estimate is compared with the price incl. VAT
    assert [b.last_value for b in bids] == sorted(b.last_value for b in bids) and bids[0].last_price > bids[1].last_price
    f = lot_flags(bids)
    assert f["outcome"] == "winner_unclear" and f["eliminated_to_one"] and f["n_cheaper_rejected"] == 1 and f["n_implausible"] == 0
    s = analyse_results([r])
    row = [x for x in s["_lots"] if x["lot_no"] == 20][0]
    assert row["flags"] == "eliminated_to_one;cheaper_rejected" and row["n_cheaper_rejected"] == 1


def test_short_submission_flag_floor_histogram_and_buyers():
    from datetime import datetime, timedelta
    from apw.flags_extra import short_submission
    cfg = {"short_submission": {"min_days": 7.5, "floor_days": 6.99, "buyer_min_tenders": 2, "buyer_min_share": 0.5}}
    t0 = datetime(2026, 1, 1, 12, 0)
    days = [3.0, 7.0, 7.5, 8.0, 12.0, 20.0]
    rows = [{"tid": i, "code": f"C{i}", "buyer_key": "a" if i < 3 else "b", "buyer": "A" if i < 3 else "B", "ambiguous": False,
             "publish_time": t0, "bid_end_time": t0 + timedelta(days=d), "days": d} for i, d in enumerate(days)]
    summary, flagged, buyers = short_submission(rows, cfg)
    assert [r["tid"] for r in flagged] == [0, 1]                  # strictly below 7.5: 7.5 itself is not short
    assert summary["flagged"] == 2 and summary["tenders_with_times"] == 6 and summary["flagged_pct"] == 33.33
    assert summary["below_floor"] == 1
    assert sum(summary["days_histogram"].values()) == 6
    assert summary["days_histogram"]["< 6.99"] == 1 and summary["days_histogram"]["15 and over"] == 1
    assert summary["buyers"]["evaluated"] == 2 and summary["buyers"]["typically_short"] == 1   # A: 2 of 3 short; B: 0 of 3
    assert buyers[0]["buyer"] == "A" and buyers[0]["short"] == 2


def test_submission_days_needs_both_times():
    from datetime import datetime
    from types import SimpleNamespace
    from apw.flags_extra import submission_days
    assert submission_days(SimpleNamespace(publish_time=datetime(2026, 1, 1), bid_end_time=datetime(2026, 1, 9))) == 8.0
    assert submission_days(SimpleNamespace(publish_time=None, bid_end_time=datetime(2026, 1, 9))) is None


def test_old_config_keys_still_work(tmp_path):
    f = tmp_path / "c.json"
    f.write_text('{"junk_bid": {"ratio": 7}, "junk_profile": {"top_n": 3}}', encoding="utf-8")
    cfg = load_config(f)
    assert cfg["implausible_bid"]["ratio"] == 7 and cfg["implausible_profile"]["top_n"] == 3 and "junk_bid" not in cfg
    f.write_text('{"junk_bid": {"ratio": 7}, "implausible_bid": {"ratio": 8}}', encoding="utf-8")
    import pytest as _pt
    with _pt.raises(ValueError):
        load_config(f)


def test_test_participant_is_not_a_participant():
    cfg = load_config(None)
    t = pbid(7, 2, 60000, 60000)
    t.is_test_participant = True
    f = lot_flags([pbid(7, 1, 60000, 60000), t])
    assert f["n_submitted_raw"] == 2 and f["n_submitted"] == 1 and f["single_bid"]
    assert f["n_implausible"] == 0  # a test bid is not an implausible bid either: it is counted separately
    from apw.flags_extra import split_implausible
    real, imp = split_implausible([pbid(7, 1, 60000, 60000), t], cfg)
    assert len(real) == 1 and imp == []
