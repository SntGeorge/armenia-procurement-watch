"""Parse an eauction.armeps.am tender detail page (HTML) into normalized records.

One page -> one ``Tender``, its ``Lot`` rows and its ``Bid`` rows, plus ``warnings``
for anything unexpected. Nothing is silently dropped: odd cells produce a warning.

Money is parsed with ``Decimal`` from the published string, never via float, so
very large (absurd) bids stay exact.
"""
from __future__ import annotations

import csv
import gzip
import re
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser

# --------------------------------------------------------------------------- models


class Tender(BaseModel):
    tid: int | None = None
    source_url: str | None = None
    is_archive: bool | None = None  # known only when source_url is given
    code: str | None = None
    title: str | None = None
    procurer: str | None = None
    procurer_id: int | None = None  # only if the page links the procurer with an id
    procurement_type: str | None = None  # Goods / Services / Works
    status: str | None = None  # Finished / Failed / Award / Changed / ...
    publish_time: datetime | None = None  # site-local time (Armenia), naive
    bid_end_time: datetime | None = None
    auction_time: datetime | None = None  # "Reverse auction"
    clarification_deadline: datetime | None = None  # "You can send request before"
    has_changed_versions: bool = False


class Lot(BaseModel):
    tid: int | None = None
    lot_no: int
    cpv: str | None = None
    title: str | None = None
    site_lot_id: int | None = None  # "ID" column, only on early-stage pages (lot listing)
    initial_price: Decimal | None = None  # "The initial auction price", early-stage pages only
    initial_currency: str | None = None
    start_time: datetime | None = None  # lot auction start, early-stage pages only
    lot_status: str | None = None  # e.g. "Canceled" when the start-date cell says so


class Bid(BaseModel):
    tid: int | None = None
    lot_no: int
    place: int | None = None  # "Occupied place" in the lot
    supplier_id: int | None = None  # id from the bo_details link (stable key)
    supplier_name: str
    is_individual_entrepreneur: bool = False
    is_test_participant: bool = False
    estimated_price: Decimal | None = None
    first_value: Decimal | None = None
    first_vat_pct: Decimal | None = None
    first_price: Decimal | None = None  # incl. VAT
    last_value: Decimal | None = None
    last_vat_pct: Decimal | None = None
    last_price: Decimal | None = None  # incl. VAT
    estimated_currency: str | None = None  # a few tenders are in EUR / USD / RUR
    first_currency: str | None = None
    last_currency: str | None = None
    participant_status: str = ""  # raw text, "" = not rejected
    rejected: bool = False


class ParseResult(BaseModel):
    tender: Tender
    lots: list[Lot] = Field(default_factory=list)
    bids: list[Bid] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- helpers

_MONEY = re.compile(r"^\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([A-Za-z]{3})?\s*$")
_CURRENCY_ONLY = re.compile(r"^\s*[A-Za-z]{3}\s*$")
_PCT = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")
_ID = re.compile(r"/id/(\d+)")
# Individual entrepreneurs write the form in many ways: abbreviations (case-sensitive, whole token) and words. Over-masking is the safe side.
# A person's name with no marker at all cannot be recognised; see docs/data-model.md.
_INDIVIDUAL = re.compile(
    # the Latin abbreviations also in their Cyrillic look-alikes ("I/Е" with a Russian Е is in the data): [IІ] [EЕ] [PР]
    r"(?<!\w)(?:ԱՁ|Ա\s?[/.\\․]\s?Ձ\.?|[IІ]/[EЕ]|[IІ][EЕ]|[PР][EЕ]|[PР]/[EЕ]|[PР]\.[EЕ]\.?|[IІ]\.[EЕ]\.?|[IІ][PР]|ИП|И\s?[/\\]\s?П|И\.\s?П\.?)(?!\w)"
    r"|(?i:individual entrepreneur|private entrepreneur|private enterprise|sole proprietor|entrepreneur|ձեռնարկատեր|ձեռնարկատի|անհատ|предпринимател)")
_KNOWN_PARTICIPANT_STATUS = {"", "Rejected"}
_BID_CELLS = 11
_DT_FORMAT = "%Y-%m-%d %H:%M:%S"
_STRUCT_TAGS = {"thead", "tbody", "tfoot"}
_HEADER_KEYS = {
    "Code": "code",
    "Title": "title",
    "Procurer": "procurer",
    "Procurement Type": "procurement_type",
    "Status": "status",
}
_TIME_KEYS = {
    "Publish time": "publish_time",
    "Bid end time": "bid_end_time",
    "Reverse auction": "auction_time",
    "You can send request before": "clarification_deadline",
}


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.text(separator=" ", strip=True)).strip() if node else ""


_BREAK_TAGS = {"br", "div", "p", "li"}
NAME_SEPARATOR = " / "


def _name_text(node) -> str:
    """Participant name from a cell. The portal may show the Armenian and the English name on two lines (a ``<br>`` or block
    elements): the lines are joined with " / " instead of being glued together ("ԷԼԻՏԲԱՍ ՍՊԸElitebus LLC")."""
    if node is None:
        return ""
    lines: list[str] = [""]

    def walk(n) -> None:
        for ch in n.iter(include_text=True):
            if ch.tag == "-text":
                lines[-1] += ch.text(deep=False) or ""
            elif ch.tag in _BREAK_TAGS:
                lines.append("")
                walk(ch)
                lines.append("")
            else:
                walk(ch)

    walk(node)
    parts = [re.sub(r"\s+", " ", x).strip() for x in lines]
    return NAME_SEPARATOR.join(x for x in parts if x)


# Test participants (a test tender run on the live portal, e.g. tid 37339): «Տեստի»/«Տեստ…», "Test", «Тест». Not real participants.
_TEST_NAME = re.compile(r"(?i)տեստ|(?<!\w)test(?!\w)|(?<!\w)тест")


def is_test_name(name: str | None) -> bool:
    return bool(name and _TEST_NAME.search(name))


def _children(node, tags: set[str]):
    return [c for c in node.iter(include_text=False) if c.tag in tags]


def _direct_rows(table):
    """Rows belonging to this table only (the page nests tables and has broken markup)."""
    rows = []
    for child in table.iter(include_text=False):
        if child.tag == "tr":
            rows.append(child)
        elif child.tag in _STRUCT_TAGS:
            rows.extend(c for c in child.iter(include_text=False) if c.tag == "tr")
    return rows


def _table_after_heading(tree: LexborHTMLParser, heading: str):
    for h in tree.css("h3"):
        if _text(h) == heading:
            node = h.next
            while node is not None and node.tag != "table":
                node = node.next
            return node
    return None


def _money(cell: str, field: str, warnings: list[str], ctx: str):
    """-> (Decimal | None, currency | None)."""
    if not cell.strip() or _CURRENCY_ONLY.match(cell):
        return None, None  # empty, or only a currency code with no number
    m = _MONEY.match(cell)
    if not m:
        warnings.append(f"{ctx}: cannot parse {field} {cell!r}")
        return None, None
    try:
        return Decimal(m.group(1)), (m.group(2) or None)
    except InvalidOperation:  # pragma: no cover - regex guards this
        warnings.append(f"{ctx}: bad number in {field} {cell!r}")
        return None, None


def _pct(cell: str, field: str, warnings: list[str], ctx: str):
    if not cell.strip():
        return None
    m = _PCT.match(cell)
    if not m:
        warnings.append(f"{ctx}: cannot parse {field} {cell!r}")
        return None
    return Decimal(m.group(1))


def _datetime(value: str, field: str, warnings: list[str]):
    if not value:
        return None
    try:
        return datetime.strptime(value, _DT_FORMAT)
    except ValueError:
        warnings.append(f"cannot parse {field} {value!r}")
        return None


# --------------------------------------------------------------------------- parsing


def _parse_header(tree: LexborHTMLParser, tender: Tender, warnings: list[str]) -> None:
    fields: dict[str, object] = {}
    for block in tree.css("div.de_g, div.fe_g"):
        key_node = block.css_first(".de_t, .fe_t")
        val_node = block.css_first(".de_v, .fe_v")
        if key_node is None or val_node is None:
            continue
        key = _text(key_node)
        fields.setdefault(key, val_node)

    for key, attr in _HEADER_KEYS.items():
        node = fields.get(key)
        if node is None:
            continue
        setattr(tender, attr, _text(node) or None)
    for key, attr in _TIME_KEYS.items():
        node = fields.get(key)
        if node is not None:
            setattr(tender, attr, _datetime(_text(node), key, warnings))

    proc = fields.get("Procurer")
    if proc is not None:
        link = proc.css_first("a")
        if link is not None:
            m = _ID.search(link.attributes.get("href") or "")
            tender.procurer_id = int(m.group(1)) if m else None
    tender.has_changed_versions = "Tender changed version(s)" in fields
    if tender.status is None:
        warnings.append("status not found")
    if tender.code is None:
        warnings.append("code not found")


def _parse_lots(tree: LexborHTMLParser, tid: int | None, warnings: list[str]) -> list[Lot]:
    table = _table_after_heading(tree, "Live")
    if table is None:
        return []
    lots: list[Lot] = []
    for row in _direct_rows(table):
        cells = _children(row, {"td", "th"})
        if len(cells) < 3:
            continue
        first = _text(cells[0])
        if not first.isdigit():
            continue  # header row
        lots.append(Lot(tid=tid, lot_no=int(first), cpv=_text(cells[1]) or None, title=_text(cells[2]) or None))
    return lots


def _parse_lot_listing_row(texts: list[str], tid: int | None, warnings: list[str]) -> Lot | None:
    """Early-stage pages: the "Bids" table is a lot listing: ID, Lot number, Lot title, initial price, start date."""
    if not texts[1].isdigit():
        warnings.append(f"lot listing row with non-numeric lot {texts[1]!r}")
        return None
    ctx = f"lot {texts[1]}"
    price, cur = _money(texts[3], "initial price", warnings, ctx)
    start = None
    status = None
    if texts[4]:
        start = _datetime(texts[4], "lot start", []) if texts[4][:1].isdigit() else None
        if start is None:
            status = texts[4]
    return Lot(
        tid=tid, lot_no=int(texts[1]), title=texts[2] or None,
        site_lot_id=int(texts[0]) if texts[0].isdigit() else None,
        initial_price=price, initial_currency=cur, start_time=start, lot_status=status,
    )


def _parse_bids(tree: LexborHTMLParser, tid: int | None, warnings: list[str]) -> tuple[list[Bid], list[Lot]]:
    """-> (bids, lots from an early-stage lot listing). Only one of the two is non-empty."""
    table = _table_after_heading(tree, "Bids")
    if table is None:
        return [], []
    bids: list[Bid] = []
    listing: list[Lot] = []
    for row in _direct_rows(table):
        cells = _children(row, {"td", "th"})
        texts = [_text(c) for c in cells]
        if len(cells) == 5 and texts[:3] == ["ID", "Lot number", "Lot title"]:
            continue  # header of the lot listing
        if len(cells) == 5 and texts[0].isdigit():
            lot = _parse_lot_listing_row(texts, tid, warnings)
            if lot is not None:
                listing.append(lot)
            continue
        if len(cells) != _BID_CELLS:
            if texts and texts[0] != "Lot number" and any(texts):
                if not all(t in {"Value", "VAT", "Price", ""} for t in texts):  # 2nd header row
                    warnings.append(f"bids row with {len(cells)} cells skipped: {texts[:3]}")
            continue
        if not texts[0].isdigit():
            warnings.append(f"bids row with non-numeric lot {texts[0]!r}")
            continue
        lot_no = int(texts[0])
        ctx = f"lot {lot_no} place {texts[1]}"
        link = cells[2].css_first("a[href*='bo_details']")
        name = _name_text(link if link is not None else cells[2])
        supplier_id = None
        if link is not None:
            m = _ID.search(link.attributes.get("href") or "")
            supplier_id = int(m.group(1)) if m else None
        else:
            warnings.append(f"{ctx}: no bo_details link for {name!r}")

        est, cur_est = _money(texts[3], "estimated price", warnings, ctx)
        f_val, cur_f1 = _money(texts[4], "first value", warnings, ctx)
        f_vat = _pct(texts[5], "first VAT", warnings, ctx)
        f_price, cur_f2 = _money(texts[6], "first price", warnings, ctx)
        l_val, cur_l1 = _money(texts[7], "last value", warnings, ctx)
        l_vat = _pct(texts[8], "last VAT", warnings, ctx)
        l_price, cur_l2 = _money(texts[9], "last price", warnings, ctx)
        status = texts[10]
        if status not in _KNOWN_PARTICIPANT_STATUS:
            warnings.append(f"{ctx}: unknown participant status {status!r}")
        bids.append(
            Bid(
                tid=tid,
                lot_no=lot_no,
                place=int(texts[1]) if texts[1].isdigit() else None,
                supplier_id=supplier_id,
                supplier_name=name,
                is_individual_entrepreneur=bool(_INDIVIDUAL.search(name)),
                is_test_participant=is_test_name(name),
                estimated_price=est,
                first_value=f_val,
                first_vat_pct=f_vat,
                first_price=f_price,
                last_value=l_val,
                last_vat_pct=l_vat,
                last_price=l_price,
                estimated_currency=cur_est,
                first_currency=cur_f1 or cur_f2,
                last_currency=cur_l1 or cur_l2,
                participant_status=status,
                rejected=status == "Rejected",
            )
        )
    return bids, listing


def parse_html(html: str, *, tid: int | None = None, source_url: str | None = None) -> ParseResult:
    tree = LexborHTMLParser(html)
    warnings: list[str] = []
    tender = Tender(tid=tid, source_url=source_url)
    if source_url:
        tender.is_archive = "tender_details_archive" in source_url
    _parse_header(tree, tender, warnings)
    lots = _parse_lots(tree, tid, warnings)
    bids, listing = _parse_bids(tree, tid, warnings)
    # Early-stage pages list their lots in the "Bids" table: merge with the "Live" table by lot number.
    by_no = {lot.lot_no: lot for lot in lots}
    for item in listing:
        if item.lot_no in by_no:
            by_no[item.lot_no] = by_no[item.lot_no].model_copy(update=item.model_dump(exclude_none=True))
        else:
            by_no[item.lot_no] = item
    lots = list(by_no.values())
    # Lots that have bids but are missing from the tables above still get a row.
    known = {lot.lot_no for lot in lots}
    for lot_no in sorted({b.lot_no for b in bids} - known):
        lots.append(Lot(tid=tid, lot_no=lot_no))
    lots.sort(key=lambda lot: lot.lot_no)
    return ParseResult(tender=tender, lots=lots, bids=bids, warnings=warnings)


_TID_IN_NAME = re.compile(r"^(?:tid_)?(\d+)")  # tid_40000_Finished.html.gz  or  40000.html.gz


def parse_file(path: str | Path, *, source_url: str | None = None) -> ParseResult:
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:  # type: ignore[operator]
        html = fh.read()
    m = _TID_IN_NAME.match(path.name)
    return parse_html(html, tid=int(m.group(1)) if m else None, source_url=source_url)


# --------------------------------------------------------------------------- CLI


MASKED_NAME = "[individual entrepreneur]"


def mask_individual_entrepreneurs(bids: list[Bid], extra_ids: set[int] | frozenset[int] = frozenset()) -> list[Bid]:
    """Copies of ``bids`` for PUBLISHED output: an individual entrepreneur is a private person, so the name is
    replaced and the supplier id is dropped (it is a stable key to the person). Companies are unchanged.

    ``extra_ids``: supplier ids known to be individual entrepreneurs from another language version of the page
    (``apw.lang_names.entrepreneur_supplier_ids``); their bids are masked and flagged too."""
    return [b.model_copy(update={"supplier_name": MASKED_NAME, "supplier_id": None, "is_individual_entrepreneur": True})
            if b.is_individual_entrepreneur or (b.supplier_id is not None and b.supplier_id in extra_ids) else b
            for b in bids]


def _write_csv(path: Path, models: list[BaseModel], model_cls: type[BaseModel]) -> None:
    fields = list(model_cls.model_fields)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for m in models:
            writer.writerow({k: ("" if v is None else v) for k, v in m.model_dump().items()})


def main(argv: list[str] | None = None) -> int:
    """``python -m apw.parse <fixtures_dir> <out_dir>`` -> tenders/lots/bids CSV for a human check.
    bids.csv is masked like published output (``apw.privacy``): individual entrepreneurs and names without a legal form."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m apw.parse <dir with *.html.gz> <out dir>")
        return 2
    src, out = Path(args[0]), Path(args[1])
    out.mkdir(parents=True, exist_ok=True)
    tenders, lots, bids, n_warn = [], [], [], 0
    for f in sorted((p for p in src.glob("*.html*") if _TID_IN_NAME.match(p.name)), key=lambda p: int(_TID_IN_NAME.match(p.name).group(1))):
        r = parse_file(f)
        tenders.append(r.tender)
        lots += r.lots
        bids += r.bids
        n_warn += len(r.warnings)
        for w in r.warnings:
            print(f"[warn] {f.name}: {w}")
    _write_csv(out / "tenders.csv", tenders, Tender)
    _write_csv(out / "lots.csv", lots, Lot)
    from apw.privacy import mask_bids  # local import: privacy imports this module
    _write_csv(out / "bids.csv", mask_bids(bids), Bid)  # names and ids of private persons never leave the parser
    print(f"{len(tenders)} tenders, {len(lots)} lots, {len(bids)} bids, {n_warn} warnings -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
