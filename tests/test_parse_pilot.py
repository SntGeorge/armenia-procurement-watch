"""Cases found by the pilot crawl (tids 48000-48999) that the first 21 fixtures did not cover."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from apw.parse import parse_file

PILOT = Path(__file__).parent / "fixtures" / "pilot"
STATUS = {
    48961: "End bid", 48972: "End bid", 48484: "Failed", 48230: "Award", 48112: "Finished", 48802: "Award",
    48799: "Նոր", 48784: "Published", 48950: "Canceled", 48547: "Accept rating",
    48983: "Before accept correction", 48419: "Accept correction rating",
}


def pf(tid: int):
    return parse_file(PILOT / f"{tid}.html.gz")


@pytest.mark.parametrize("tid", sorted(STATUS))
def test_pilot_fixture_parses_without_warnings(tid):
    r = pf(tid)
    assert r.tender.status == STATUS[tid] and r.tender.tid == tid
    assert r.warnings == []
    assert r.tender.code and r.tender.title and r.tender.procurer


def test_early_stage_page_lists_lots_in_the_bids_table():
    r = pf(48961)
    assert r.bids == [] and len(r.lots) == 10
    first, last = r.lots[0], r.lots[-1]
    assert (first.site_lot_id, first.lot_no, first.title) == (491029, 1, "Միզածորանային ստենտ")
    assert first.initial_price == Decimal("1399000") and first.initial_currency == "AMD"
    assert first.start_time == datetime(2026, 12, 3, 9, 0) and first.lot_status is None
    # a cancelled lot: no price, and the "start date" cell says Canceled
    assert last.lot_no == 10 and last.initial_price is None and last.start_time is None and last.lot_status == "Canceled"


def test_new_status_page_has_missing_times_but_parses():
    t = pf(48799).tender
    assert t.status == "Նոր" and t.publish_time is None and t.bid_end_time is None and t.auction_time is None
    assert t.clarification_deadline == datetime(2026, 11, 27, 15, 16, 36)


@pytest.mark.parametrize("tid, currency", [(48484, "USD"), (48112, "EUR")])
def test_foreign_currency_bids_keep_their_own_currency(tid, currency):
    b = pf(tid).bids[0]
    assert b.estimated_currency == "AMD" and b.first_currency == currency and b.last_currency == "AMD"


def test_eur_first_bid_and_amd_last_bid_are_not_comparable():
    b = pf(48112).bids[0]
    assert b.first_value == Decimal("362520") and b.last_price == Decimal("146603088.00")
    assert b.last_price > b.first_price  # looks like a price increase, but the currencies differ
    assert b.first_currency != b.last_currency


def test_scientific_notation_amounts_are_parsed_exactly():
    b = next(b for b in pf(48802).bids if b.place == 3)
    assert b.supplier_name.startswith("Supplier ") and b.supplier_id is not None   # "-" on the portal; anonymized fixture
    assert b.first_value == Decimal("1e16") == Decimal("10000000000000000")
    assert b.first_price == Decimal("1e16") and b.last_price == Decimal("0.00")


def test_places_repeat_only_among_rejected_bids():
    """tid 48009 lot 8: every bid is rejected and several of them show place 1. Non-rejected places stay unique."""
    r = pf(48009)
    lot8 = [b for b in r.bids if b.lot_no == 8]
    assert len(lot8) >= 3 and all(b.rejected for b in lot8)
    assert sum(b.place == 1 for b in lot8) >= 2, "several rejected bids share place 1"
    seen = [(b.tid, b.lot_no, b.place) for b in r.bids if not b.rejected]
    assert len(seen) == len(set(seen))
