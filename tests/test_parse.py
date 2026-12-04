from __future__ import annotations

import re
import time
from decimal import Decimal
from pathlib import Path

import pytest

from apw.parse import parse_file, parse_html

FIXTURES = Path(__file__).parent / "fixtures"
FILES = sorted(FIXTURES.glob("tid_*.html.gz"), key=lambda p: int(re.search(r"tid_(\d+)", p.name).group(1)))
KNOWN_STATUSES = {"Finished", "Failed", "Award", "Changed"}


def fx(tid: int):
    (path,) = FIXTURES.glob(f"tid_{tid}_*.html.gz")
    return parse_file(path)


# ------------------------------------------------------------------ every fixture


def test_at_least_twenty_fixtures():
    assert len(FILES) >= 20


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name.removesuffix(".html.gz"))
def test_fixture_invariants(path):
    r = parse_file(path)
    t = r.tender
    expected_status = path.name.split("_")[2].removesuffix(".html.gz")
    assert t.status == expected_status and t.status in KNOWN_STATUSES
    assert t.code and t.title and t.procurer and t.procurement_type in {"Goods", "Services", "Works"}
    assert t.publish_time is not None and t.bid_end_time is not None
    assert t.publish_time <= t.bid_end_time
    assert r.warnings == []

    lot_nos = {lot.lot_no for lot in r.lots}
    assert len(lot_nos) == len(r.lots), "duplicate lot numbers"
    for b in r.bids:
        assert b.tid == t.tid and b.lot_no in lot_nos
        assert b.supplier_id is not None and b.supplier_name
        assert (b.estimated_currency, b.first_currency, b.last_currency) == ("AMD", "AMD", "AMD")
        assert b.rejected == (b.participant_status == "Rejected")
        # price incl. VAT is the published value times (1 + VAT), rounded to whole AMD
        for value, vat, price in ((b.first_value, b.first_vat_pct, b.first_price),
                                  (b.last_value, b.last_vat_pct, b.last_price)):
            assert None not in (value, vat, price)
            assert abs(value * (1 + vat / 100) - price) <= 1
        assert b.last_price <= b.first_price, "reverse auction: last bid must not exceed first"
    # places inside a lot are unique
    seen = {(b.lot_no, b.place) for b in r.bids}
    assert len(seen) == len(r.bids)


# ------------------------------------------------------------------ exact values from real pages


def test_tid_40000_works_many_bidders():
    r = fx(40000)
    t = r.tender
    assert t.code == "ՀՀՎԱ-ԷԱՃԱՇՁԲ-26/11"
    assert (t.title, t.procurement_type) == ("Printing works", "Works")
    assert t.procurer == "Office of the Prime Minister of RA"
    assert str(t.publish_time) == "2025-10-22 12:02:15"
    assert str(t.auction_time) == "2025-11-04 10:00:00"
    assert str(t.clarification_deadline) == "2025-10-29 10:00:00"

    lot1 = [b for b in r.bids if b.lot_no == 1]
    assert len(lot1) == 10
    assert sum(b.rejected for b in lot1) == 4  # places 7-10
    first = lot1[0]
    assert (first.place, first.supplier_id, first.supplier_name) == (1, 100038, "Supplier 38 ՍՊԸ")
    assert first.estimated_price == Decimal("665000")
    assert first.first_value == Decimal("554168.34") and first.first_price == Decimal("665002")
    assert first.last_value == Decimal("424400") and first.last_price == Decimal("509280.00")
    assert first.first_vat_pct == Decimal("20")
    assert not first.rejected and not first.is_individual_entrepreneur

    assert [sum(1 for b in r.bids if b.lot_no == n) for n in (1, 2, 3, 4)] == [10, 3, 11, 11]
    assert all(b.rejected for b in r.bids if b.lot_no == 2)


def test_vat_zero_and_individual_entrepreneurs():
    lot1 = [b for b in fx(40000).bids if b.lot_no == 1]
    sole = next(b for b in lot1 if b.supplier_name == "Ա/Ձ Supplier 92")
    assert sole.is_individual_entrepreneur and sole.first_vat_pct == Decimal("0")
    assert next(b for b in lot1 if b.supplier_name.endswith("ԱՁ")).is_individual_entrepreneur
    assert next(b for b in lot1 if b.supplier_name == "Supplier 56 I/E").is_individual_entrepreneur


def test_absurd_decoy_bid_is_exact_and_rejected():
    """tid 44000: a first bid of 6.55 bn AMD against a 5.25 m estimate (1 247x)."""
    b = next(b for b in fx(44000).bids if b.supplier_id == 100091 and b.lot_no == 1)
    assert b.estimated_price == Decimal("5250000")
    assert b.first_value == b.first_price == Decimal("6550000000")
    assert b.last_price == Decimal("2700000.00") and b.rejected


def test_supplier_id_is_stable_across_lots():
    bids = [b for b in fx(48500).bids if b.supplier_id == 100012]
    assert {b.lot_no for b in bids} >= {1, 2, 3}
    assert {b.supplier_name for b in bids} == {"Supplier 12 ՓԲԸ"}


def test_archive_failed_tender_has_no_bids():
    for tid in (1, 100, 500, 3000, 49000):
        r = fx(tid)
        assert r.tender.status == "Failed" and r.bids == [] and r.lots == []
    assert fx(1).tender.procurer == "Ministry of Finance RA"


def test_changed_tender_has_empty_live_table():
    r = fx(46000)
    assert r.tender.status == "Changed" and r.lots == [] and r.bids == []


def test_armenian_only_procurer_and_cpv_titles():
    assert fx(37000).tender.procurer == "ՀՀ Կոտայքի մարզ Աբովյան քաղաքապետարան"
    lot = fx(40000).lots[0]
    assert lot.lot_no == 1 and lot.cpv == "22451180/664" and lot.title.startswith("1. ")


def test_changed_versions_flag():
    assert fx(35500).tender.has_changed_versions is True
    assert fx(40000).tender.has_changed_versions is False


def test_source_url_sets_archive_flag():
    path = next(FIXTURES.glob("tid_1_*.html.gz"))
    url = "https://eauction.armeps.am/en/public/tender_details_archive/by_title/1/tid/1/"
    assert parse_file(path, source_url=url).tender.is_archive is True
    assert parse_file(path).tender.is_archive is None


def test_largest_fixture_parses_fast():
    path = next(FIXTURES.glob("tid_40500_*.html.gz"))
    start = time.perf_counter()
    r = parse_file(path)
    assert time.perf_counter() - start < 3.0
    assert len(r.bids) == 308


# ------------------------------------------------------------------ synthetic edge cases

HEADER = """<div class="de_g"><div class="de_t">Code</div><div class="de_v">X-1</div></div>
<div class="de_g"><div class="de_t">Title</div><div class="de_v">T</div></div>
<div class="de_g"><div class="de_t">Procurer</div><div class="de_v">{procurer}</div></div>
<div class="de_g"><div class="de_t">Status</div><div class="de_v">Finished</div></div>"""
TABLE_HEAD = ('<h3>Bids</h3><table class="tb"><thead><tr><td rowspan="2">Lot number</td></tr>'
              "<tr><td>Value</td><td>VAT</td><td>Price</td></tr></thead>")


def bid_row(lot=1, place=1, name="Acme LLC", sid=77, est="1000 AMD", fv="900 AMD", fvat="20 %",
            fp="1080 AMD", lv="800 AMD", lvat="20 %", lp="960 AMD", status=""):
    return (f"<tr><td>{lot}</td><td>{place}</td><td><a href='https://x/en/procurer/bo_details/by_title/1/tid/1/id/{sid}/.'>"
            f"{name}</a> <a href='z.zip'><img></a></td><td>{est}</td><td>{fv}</td><td>{fvat}</td><td>{fp}</td>"
            f"<td>{lv}</td><td>{lvat}</td><td>{lp}</td><td>{status}</td></tr>")


def page(rows: str, procurer="Buyer"):
    return "<html><body>" + HEADER.format(procurer=procurer) + TABLE_HEAD + rows + "</table></body></html>"


def test_missing_estimated_price_is_none_not_error():
    r = parse_html(page(bid_row(est="")), tid=1)
    assert r.warnings == [] and r.bids[0].estimated_price is None
    assert r.bids[0].first_price == Decimal("1080")


def test_huge_amounts_are_exact_decimals():
    """~34 bn AMD must survive without float rounding (cents included)."""
    r = parse_html(page(bid_row(fv="34000000000.37 AMD", fp="40800000000.44 AMD", lv="1 AMD", lp="1 AMD")), tid=1)
    b = r.bids[0]
    assert b.first_value == Decimal("34000000000.37") and b.first_price == Decimal("40800000000.44")
    assert str(b.first_value) == "34000000000.37"


def test_armenian_only_supplier_name_and_ie_detection():
    r = parse_html(page(bid_row(name="Հայկ Մինասյան ԱՁ", sid=5) + bid_row(place=2, name="Ա/Ձ Գոռ", sid=6)
                        + bid_row(place=3, name="ԱՁՆ ՍՊԸ", sid=7)), tid=1)
    assert [b.is_individual_entrepreneur for b in r.bids] == [True, True, False]
    assert r.bids[0].supplier_name == "Հայկ Մինասյան ԱՁ" and r.bids[0].supplier_id == 5


def test_unexpected_input_gives_warnings_not_silence():
    r = parse_html(page(bid_row(status="Withdrawn") + bid_row(place=2, fv="1,5 AMD") + "<tr><td>9</td><td>x</td></tr>"), tid=1)
    joined = " | ".join(r.warnings)
    assert "unknown participant status 'Withdrawn'" in joined
    assert "cannot parse first value" in joined
    assert "skipped" in joined


def test_procurer_id_taken_from_link_when_present():
    html = page(bid_row(), procurer="<a href='/en/x/id/321/'>Buyer</a>")
    r = parse_html(html, tid=1)
    assert r.tender.procurer == "Buyer" and r.tender.procurer_id == 321
    assert parse_html(page(bid_row()), tid=1).tender.procurer_id is None


def test_page_without_tables_or_status():
    r = parse_html("<html><body><p>nothing</p></body></html>")
    assert r.bids == [] and r.lots == []
    assert "status not found" in r.warnings and "code not found" in r.warnings


# ------------------------------------------------------------------ tid 39432: the "SAMPLE TRADE" decoy pattern


def test_tid_39432_decoy_bid_of_34_billion_is_exact():
    """Estimate 84 600 AMD, bid 34 344 434 343 AMD (~406 000x), rejected. Must parse to the last digit."""
    r = fx(39432)
    t = r.tender
    assert t.code == "ՀՓ-ԷԱՃԱՊՁԲ-25/75" and t.status == "Finished" and t.procurement_type == "Goods"
    assert (len(r.lots), len(r.bids), r.warnings) == (4, 20, [])

    b = next(b for b in r.bids if b.lot_no == 1 and b.supplier_name == "Supplier 72")
    assert b.supplier_id == 100072 and b.place == 5 and b.rejected
    assert b.estimated_price == Decimal("84600")
    assert b.first_value == Decimal("34344434343")
    assert b.first_vat_pct == Decimal("20")
    assert b.first_price == Decimal("41213321211.6")  # exactly value * 1.2, no float noise
    assert b.last_price == Decimal("41213321211.60")
    assert b.first_value / b.estimated_price > 400_000

    # the same supplier places absurd bids in all four lots
    decoys = [x for x in r.bids if x.supplier_id == 100072]
    assert sorted(x.lot_no for x in decoys) == [1, 2, 3, 4] and all(x.rejected for x in decoys)


def test_cli_masks_individual_entrepreneurs_in_published_csv(tmp_path):
    import csv
    import shutil
    from pathlib import Path

    from apw.parse import MASKED_NAME, main
    src = tmp_path / "in"
    src.mkdir()
    for f in ("tid_34000_Finished.html.gz", "tid_16951_Finished.html.gz"):
        shutil.copy(Path(__file__).parent / "fixtures" / f, src / f)
    assert main([str(src), str(tmp_path / "out")]) == 0
    rows = list(csv.DictReader((tmp_path / "out" / "bids.csv").open(encoding="utf-8")))
    ie = [r for r in rows if r["is_individual_entrepreneur"] == "True"]
    assert ie and all(r["supplier_name"] == MASKED_NAME and r["supplier_id"] == "" for r in ie)
    from apw.privacy import MASKED_UNNAMED, has_legal_form
    others = [r for r in rows if r["is_individual_entrepreneur"] == "False"]
    companies = [r for r in others if r["supplier_name"] != MASKED_UNNAMED]
    assert companies and all(r["supplier_id"] and has_legal_form(r["supplier_name"]) for r in companies)
    assert all(r["supplier_id"] == "" for r in others if r["supplier_name"] == MASKED_UNNAMED)   # strict rule: no form -> no name, no id
    assert "ԱՁ" not in (tmp_path / "out" / "bids.csv").read_text(encoding="utf-8")


def test_individual_entrepreneur_markers_in_all_spellings():
    from apw.parse import _INDIVIDUAL
    ie = ["IE Poghos Petrosyan", "Anna Petrosyan IE", "Anna Poghos Petrosyan PE", "PE Anna Petrosyan", "P/E Poghos Petrosyan", "Petrosyan Poghos Petrosi P.E.",
          "Sole Proprietor Poghos Petrosyan", "«Poghos Petrosyan» Sole proprietorship", "Private entrepreneur Anna Petrosyan",
          "Poghos Petrosyan is a private entrepreneur", "Anna Petrosyan Private Enterprise", "ИП Иванов Иван Иванович", "IP Poghos Petrosyan",
          "ՊՈՂՈՍ ՊԵՏՐՈՍՅԱՆ ՊԵՏՐՈՍԻ Անհատ ձեռնարկատեր", "POGHOS PETROSYAN I/E", "Poghos ԱՁ"]
    companies = ["Unipack LLC", "ԲԻ ԹՈՒ ՋԻ ՍՊԸ", "PERTSH LLC", "«VST SKY» LLC", "Pepsi Armenia CJSC", "Ipsum Trade LLC", "Armenian State Pedagogical University", "SAMPLE TRADE"]
    assert [n for n in ie if not _INDIVIDUAL.search(n)] == []
    assert [n for n in companies if _INDIVIDUAL.search(n)] == []


def test_two_line_participant_name_is_joined_with_slash():
    """The portal may show the Armenian and the English name on two lines (<br> in the cell): they must not be glued together."""
    row = bid_row(name="ԷԼԻՏԲԱՍ ՍՊԸ<br>Elitebus LLC")
    r = parse_html(page(row), tid=1)
    assert r.warnings == [] and r.bids[0].supplier_name == "ԷԼԻՏԲԱՍ ՍՊԸ / Elitebus LLC" and r.bids[0].supplier_id == 77
    r = parse_html(page(bid_row(name="<div>Alpha LLC</div><div>Ալֆա ՍՊԸ</div>")), tid=1)
    assert r.bids[0].supplier_name == "Alpha LLC / Ալֆա ՍՊԸ"
    r = parse_html(page(bid_row(name="One  line\n LLC")), tid=1)  # no break: whitespace only is normalised
    assert r.bids[0].supplier_name == "One line LLC"


def test_test_participants_are_recognised():
    from apw.parse import is_test_name
    for n in ("Տեստի ՍՊԸ", "Test LLC", "ТЕСТ", "Тест-фирма", "Alpha / Տեստ"):
        assert is_test_name(n), n
    for n in ("Testudo LLC", "Contest Ltd", "Acme LLC", None, ""):
        assert not is_test_name(n), n
    r = parse_html(page(bid_row(name="Test", sid=5) + bid_row(place=2, name="Real LLC", sid=6)), tid=1)
    assert [b.is_test_participant for b in r.bids] == [True, False]
