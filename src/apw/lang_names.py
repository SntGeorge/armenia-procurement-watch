"""Names from the Armenian and Russian versions of a tender page: tender title, buyer, participant names. Nothing else.

The English page stays the source of every number, date and status (``apw.parse``). A /hy/ or /ru/ page of the same tid
is read here only for the three kinds of text that the English version gives in Latin letters or not at all.

Locating things without trusting the page language:
- header fields (code, title, buyer) are matched by the portal's own labels in that language, and by their position in the
  header block (the portal lists Code, Title, Buyer, Procurement type, Status in this order in every language) if a label is unknown;
- participants are the 11-cell bid rows, found in every table (the section headings are translated, so they are not used);
  the supplier id from the ``bo_details`` link is the same in every language, so it joins a name to the English bid.

Individual entrepreneurs are private persons: ``is_individual_entrepreneur`` uses the same markers as the English parser
(plus the Russian "И/П" and the Armenian variants), and ``mask_names`` replaces their name and drops their supplier id before
anything is published. Companies are unchanged.
"""
from __future__ import annotations

import gzip
import re
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser

from apw.parse import _BID_CELLS, _ID, _INDIVIDUAL, MASKED_NAME, _direct_rows, _children, _name_text, _text

# the portal's labels, as seen on tid 37603 in each language
# The portal sometimes shows text that was pasted from a machine translator ("... 21 / 5 000 Результаты перевода ..."): not a name.
_ARTEFACT = re.compile(r"Результаты перевода|Translation results|\b\d+\s*/\s*5\s?000\b|Translate\b")

LABELS = {
    "hy": {"code": "Ծածկագիր", "title": "Վերնագիր", "buyer": "Գնորդ"},
    "ru": {"code": "Код", "title": "Название", "buyer": "Покупатель"},
}
_POSITION = {"code": 0, "title": 1, "buyer": 2}   # fallback: order of the header block


class Participant(BaseModel):
    lot_no: int
    place: int | None = None
    supplier_id: int | None = None   # the same number in every language: the join key to the English bid
    name: str
    is_individual_entrepreneur: bool = False


class LangNames(BaseModel):
    tid: int | None = None
    lang: str
    code: str | None = None
    title: str | None = None
    buyer: str | None = None
    participants: list[Participant] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _header(tree: LexborHTMLParser, lang: str, out: LangNames) -> None:
    blocks = []
    for block in tree.css("div.de_g, div.fe_g"):
        k, v = block.css_first(".de_t, .fe_t"), block.css_first(".de_v, .fe_v")
        if k is not None and v is not None:
            blocks.append((_text(k), _text(v) or None))
    by_label = {k: v for k, v in reversed(blocks)}
    for field, label in LABELS[lang].items():
        value = by_label.get(label)
        if value is None and len(blocks) > _POSITION[field]:
            value = blocks[_POSITION[field]][1]
            out.warnings.append(f"label {label!r} not found, {field} taken by position")
        if value is not None and _ARTEFACT.search(value):
            out.warnings.append(f"{field} looks like pasted machine-translation output and is ignored: {value[:60]!r}")
            value = None
        setattr(out, field, value)


def _participants(tree: LexborHTMLParser, out: LangNames) -> None:
    seen = set()
    for table in tree.css("table"):
        for row in _direct_rows(table):
            cells = _children(row, {"td", "th"})
            if len(cells) != _BID_CELLS:
                continue
            first = _text(cells[0])
            if not first.isdigit():
                continue
            link = cells[2].css_first("a[href*='bo_details']")
            name = _name_text(link if link is not None else cells[2])
            if not name:
                continue
            if _ARTEFACT.search(name):
                out.warnings.append(f"participant name looks like pasted machine-translation output and is ignored: {name[:60]!r}")
                continue
            m = _ID.search(link.attributes.get("href") or "") if link is not None else None
            place = _text(cells[1])
            key = (int(first), place, name)
            if key in seen:
                continue
            seen.add(key)
            out.participants.append(Participant(
                lot_no=int(first), place=int(place) if place.isdigit() else None,
                supplier_id=int(m.group(1)) if m else None, name=name,
                is_individual_entrepreneur=bool(_INDIVIDUAL.search(name))))


def parse_names_html(html: str, lang: str, *, tid: int | None = None) -> LangNames:
    if lang not in LABELS:
        raise ValueError(f"lang must be one of {sorted(LABELS)}, got {lang!r}")
    tree = LexborHTMLParser(html)
    out = LangNames(tid=tid, lang=lang)
    _header(tree, lang, out)
    _participants(tree, out)
    if out.title is None and out.buyer is None:
        out.warnings.append("neither title nor buyer found")
    return out


_TID = re.compile(r"^(?:tid_)?(\d+)")


def parse_names_file(path: str | Path, lang: str) -> LangNames:
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:  # type: ignore[operator]
        html = fh.read()
    m = _TID.match(path.name)
    return parse_names_html(html, lang, tid=int(m.group(1)) if m else None)


def mask_names(names: LangNames) -> LangNames:
    """The copy for PUBLISHED output: individual entrepreneurs lose their name and supplier id."""
    return names.model_copy(update={"participants": [
        p.model_copy(update={"name": MASKED_NAME, "supplier_id": None}) if p.is_individual_entrepreneur else p
        for p in names.participants]})


def entrepreneur_supplier_ids(*names: LangNames) -> set[int]:
    """Supplier ids that ANY language version marks as an individual entrepreneur.

    The English name is often only a transliterated person's name with no marker ("Poghos Petrosyan"), while the Armenian or
    Russian page says "ԱՁ ..." or "ИП ...". The id is the same in every language, so one marked version is enough to treat
    every bid of that supplier as an individual entrepreneur (see ``apw.parse.mask_individual_entrepreneurs(extra_ids=...)``)."""
    return {p.supplier_id for n in names for p in n.participants if p.is_individual_entrepreneur and p.supplier_id is not None}


# ---- who is a private person --------------------------------------------------------------------------------------

# An organisation names its legal form (or says what it is); a private person is only a name. Checked on the Armenian name.
# Armenian words are stems (they are inflected). Anything in guillemets or quotes counts as an organisation.
_FORMS = (
    r"ՍՊԸ|ՓԲԸ|ԲԲԸ|ՊԲԸ|ԲԸ|ՀԿ|ՀՈԱԿ|ՊՈԱԿ|ՓԲ|ՍՊ|ԱԿ|ՕՁ|ՀՁ"                            # Armenian legal forms and abbreviations
    r"|LLC|CJSC|OJSC|JSC|OJC|CJC|LTD|GMBH|INC|CORP|CO|NGO|FOUNDATION|FUND|COMPANY|GROUP|UNIVERSITY"   # Latin
    r"|ООО|ЗАО|ОАО|АО|ОДО|ФОНД"                                                         # Cyrillic
)
_WORDS = ("հիմնադրամ|ընկերութ|ձեռնարկութ|կազմակերպութ|միավորում|միութ|ասոցիացի|համալսարան|դպրոց|ինստիտուտ|կենտրոն"
          "|հիվանդանոց|պոլիկլինիկ|վարչութ|նախարարութ|համայնք|քաղաքապետարան|գործարան|կոոպերատիվ|խումբ|տնտեսութ")
_LEGAL_FORM = re.compile(rf"(?<!\w)(?:{_FORMS})(?!\w)|{_WORDS}|[«»\"“”]", re.IGNORECASE)


def has_legal_form(name: str) -> bool:
    """Does this (Armenian) participant name show an organisation: a legal form, an organisation word or quotation marks?"""
    return bool(_LEGAL_FORM.search(name))


class Masking(BaseModel):
    """Suppliers to mask beyond what the English page shows. Sets of supplier ids (the id is the same in every language)."""

    ie_ids: set[int] = Field(default_factory=set)       # an individual-entrepreneur marker in the hy or ru name
    person_ids: set[int] = Field(default_factory=set)   # no legal form in any Armenian name of the supplier: a private person
    pages: int = 0
    suppliers: int = 0
    suppliers_without_hy_name: int = 0                  # seen only in ru pages: not decided by the person rule
    review: list[dict] = Field(default_factory=list)    # the person-rule cases, for a human check

    @property
    def all_ids(self) -> set[int]:
        return self.ie_ids | self.person_ids


def scan_masking(hy_dir: str | Path, ru_dir: str | Path | None = None) -> Masking:
    """Read every saved hy (and ru) page and decide which suppliers are individual entrepreneurs or private persons.

    Person rule, per supplier: none of its Armenian names (over all pages) has an organisation form. One name with a form
    is enough to call it an organisation (a company that sometimes appears without its form must not be masked).
    A supplier that is not in any hy page is not decided by this rule."""
    out = Masking()
    names: dict[str, dict[int, set[str]]] = {"hy": defaultdict(set), "ru": defaultdict(set)}
    tids: dict[int, set[int]] = defaultdict(set)
    rows: dict[int, int] = defaultdict(int)
    for lang, d in (("hy", hy_dir), ("ru", ru_dir)):
        if d is None:
            continue
        for f in sorted(Path(d).glob("*.html.gz")):
            r = parse_names_file(f, lang)
            out.pages += 1
            for p in r.participants:
                if p.supplier_id is None:
                    continue
                names[lang][p.supplier_id].add(p.name)
                if p.is_individual_entrepreneur:
                    out.ie_ids.add(p.supplier_id)
                if lang == "hy":
                    tids[p.supplier_id].add(r.tid)
                    rows[p.supplier_id] += 1
    every = set(names["hy"]) | set(names["ru"])
    out.suppliers = len(every)
    out.suppliers_without_hy_name = len(every - set(names["hy"]))
    for sid, hy_names in names["hy"].items():
        if sid in out.ie_ids or any(has_legal_form(n) for n in hy_names):
            continue
        out.person_ids.add(sid)
        out.review.append({"supplier_id": sid, "hy_name": " | ".join(sorted(hy_names)),
                           "ru_name": " | ".join(sorted(names["ru"].get(sid, ()))), "n_bids": rows[sid], "n_tenders": len(tids[sid])})
    out.review.sort(key=lambda r: -r["n_bids"])
    return out
