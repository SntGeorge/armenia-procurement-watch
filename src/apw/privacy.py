"""Who must not be named in published output, and the checks that refuse to publish otherwise.

One place for the rules, used by ``apw.build`` (masking), ``apw.release`` and ``apw.explore_data`` (checks) and ``apw.parse``
(the sample CSV). Rule of the project: individual entrepreneurs and private persons get no name and no supplier id anywhere.

Three ways a participant is recognised as one to hide:
- an individual-entrepreneur marker in the published name (``apw.parse._INDIVIDUAL``, Armenian / Latin / Cyrillic spellings);
- its supplier id is in the ids file (marker or "no legal form" found in the Armenian / Russian page of the same supplier);
- STRICT (temporary, see ``STRICT_NO_LEGAL_FORM``): the published name shows no legal form at all. This also hides some real
  companies that write their name without a form: the safe side until the Armenian pages of every supplier are collected.

The ids file (``config/masked_extra_ids.json``) is committed, so it holds no ids: only HMAC-SHA256 of each id with the secret
``APW_IDS_KEY`` (portal ids are small numbers, a plain hash could be reversed by trying them all). Without the key the file
cannot be read or written, and a public build refuses to run.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from apw.parse import _INDIVIDUAL, MASKED_NAME

# Temporary strict rule (Dec 2026): a published participant name without any legal form is masked.
STRICT_NO_LEGAL_FORM = True

MASKED_UNNAMED = "[participant without a legal form]"   # strict rule: possibly a private person, possibly a company
MASKED_NAMES = frozenset({MASKED_NAME, MASKED_UNNAMED})

DEFAULT_IDS_FILE = Path("config/masked_extra_ids.json")
KEY_ENV = "APW_IDS_KEY"
SCHEME = "hmac-sha256-v1"

# Legal forms and organisation words. Abbreviations are whole tokens; Armenian words are stems (they are inflected).
# Quotation marks alone do NOT count: an entrepreneur can quote a trade name too.
_ABBR = (
    r"ՍՊԸ|ՓԲԸ|ԲԲԸ|ՊԲԸ|ԲԸ|ՀԿ|ՀՈԱԿ|ՊՈԱԿ|ՓԲ|ՍՊ|ԱԿ"                                     # Armenian
    r"|L\.?L\.?C\.?|LLCO|LCC|CJSC|OJSC|JSC|CJC|OJC|LTD\.?|LDT|LIMITED|GMBH|INC\.?|CORP\.?|CORPORATION|CO\.?|LLP|PLC|AG"   # Latin (with common typos)
    r"|NGO|SNCO|NCO|SPY|SPE|PBY|FBY|ZAO|OOO|OAO"                                   # Latin, Armenian / Russian forms in Latin letters
    r"|ООО|ЗАО|ОАО|ПАО|АО|ОДО|ТОО|НКО|ГНКО"                                         # Cyrillic
)
_WORDS = (
    r"foundation|fund|company|university|institute|centre|center|hospital|clinic|polyclinic|union|association"
    r"|cooperative|group|concern|branch|holding|enterprise|factory|plant|agency|community|municipality|ministry|school|college"
    r"|հիմնադրամ|ընկերութ|ձեռնարկութ|կազմակերպութ|միավորում|միութ|ասոցիացի|համալսարան|դպրոց|ինստիտուտ|կենտրոն"
    r"|հիվանդանոց|պոլիկլինիկ|վարչութ|նախարարութ|համայնք|քաղաքապետարան|գործարան|կոոպերատիվ|խումբ|տնտեսութ|մասնաճյուղ|գրուպ|կոնցեռն"
    r"|фонд|компани|общество|университет|институт|центр|больниц|союз|ассоциаци|кооператив|групп|филиал|завод"
)
_LEGAL_FORM = re.compile(rf"(?<![\w.])(?:{_ABBR})(?![\w])|{_WORDS}", re.IGNORECASE)


def has_legal_form(name: str | None) -> bool:
    """Does the name show an organisation: a legal form or an organisation word (in any of the three scripts)?"""
    return bool(name and _LEGAL_FORM.search(name))


def is_entrepreneur(name: str | None) -> bool:
    return bool(name and _INDIVIDUAL.search(name))


def mask_reason(name: str | None, strict: bool = STRICT_NO_LEGAL_FORM) -> str | None:
    """'entrepreneur', 'no_legal_form' or None (publish as is). Masked names and empty names need nothing."""
    if not name or name in MASKED_NAMES:
        return None
    if is_entrepreneur(name):
        return "entrepreneur"
    if strict and not has_legal_form(name):
        return "no_legal_form"
    return None


def mask_bids(bids, strict: bool = STRICT_NO_LEGAL_FORM):
    """Copies of parser ``Bid`` objects for PUBLISHED output (the sample CSV): name and supplier id removed by the rules above."""
    out = []
    for b in bids:
        why = "entrepreneur" if b.is_individual_entrepreneur else mask_reason(b.supplier_name, strict)
        if why == "entrepreneur":
            b = b.model_copy(update={"supplier_name": MASKED_NAME, "supplier_id": None, "is_individual_entrepreneur": True})
        elif why == "no_legal_form":
            b = b.model_copy(update={"supplier_name": MASKED_UNNAMED, "supplier_id": None})
        out.append(b)
    return out


# ---- the ids file ------------------------------------------------------------------------------------------------


def ids_key(required: bool = True) -> bytes | None:
    k = os.environ.get(KEY_ENV, "")
    if not k:
        if required:
            raise SystemExit(f"{KEY_ENV} is not set: the masked-ids file can only be read or written with this secret")
        return None
    return k.encode("utf-8")


def id_hash(key: bytes, supplier_id: int) -> str:
    return hmac.new(key, f"apw-supplier:{int(supplier_id)}".encode(), hashlib.sha256).hexdigest()


def save_ids(path: str | Path, key: bytes, ie_ids, person_ids) -> None:
    doc = {"scheme": SCHEME, "note": "HMAC-SHA256 of portal supplier ids with the secret APW_IDS_KEY (apw.privacy); no ids, no names",
           "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "ie": sorted(id_hash(key, i) for i in ie_ids), "person": sorted(id_hash(key, i) for i in person_ids)}
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def load_ids(path: str | Path) -> dict[str, set[str]]:
    """{'ie': hashes, 'person': hashes}. Refuses a file in the old format (plain ids) or of another scheme."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if d.get("scheme") != SCHEME:
        raise SystemExit(f"{path}: not a {SCHEME} ids file (plain ids must never be stored); rebuild it with --hy-raw")
    return {"ie": set(d.get("ie", [])), "person": set(d.get("person", []))}


def resolve_ids(hashes: dict[str, set[str]], key: bytes, supplier_ids) -> tuple[set[int], set[int]]:
    """The supplier ids among ``supplier_ids`` whose hash is in the file -> (ie ids, person ids)."""
    ie, person = set(), set()
    for sid in supplier_ids:
        if sid is None:
            continue
        h = id_hash(key, sid)
        if h in hashes["ie"]:
            ie.add(int(sid))
        elif h in hashes["person"]:
            person.add(int(sid))
    return ie, person


# ---- the check before anything is published ----------------------------------------------------------------------


def check_bids(con, relation: str, ids_file: str | Path | None, *, require_ids: bool, strict: bool = STRICT_NO_LEGAL_FORM) -> list[str]:
    """Problems in a bids table (``relation`` = SQL table expression) that is about to be published. Counts only, never a
    name or an id (the messages end up in public CI logs). Empty list = fine.

    Checks every name again with the current rules, so a row masked by an older rule set is caught too."""
    problems: list[str] = []
    rows = con.execute(f"SELECT supplier_name, supplier_id, is_individual_entrepreneur, count(*) FROM {relation} GROUP BY ALL").fetchall()
    ie_left = no_form_left = masked_with_id = flagged_unmasked = 0
    ids = set()
    for name, sid, is_ie, n in rows:
        if name in MASKED_NAMES:
            if sid is not None:
                masked_with_id += n
            continue
        if is_ie:
            flagged_unmasked += n
        why = mask_reason(name, strict)
        if why == "entrepreneur":
            ie_left += n
        elif why == "no_legal_form":
            no_form_left += n
        if sid is not None:
            ids.add(sid)
    if ie_left:
        problems.append(f"{ie_left} bids name an individual entrepreneur (marker in the name) and are not masked")
    if no_form_left:
        problems.append(f"{no_form_left} bids have a participant name without a legal form and are not masked (strict rule)")
    if masked_with_id:
        problems.append(f"{masked_with_id} masked bids still carry a supplier id")
    if flagged_unmasked:
        problems.append(f"{flagged_unmasked} bids flagged as individual entrepreneur keep a name")
    if ids_file is None or not Path(ids_file).exists():
        if require_ids:
            problems.append(f"masked-ids file {ids_file} is missing: refusing to publish without it")
        return problems
    key = ids_key(required=require_ids)
    if key is None:
        return problems
    ie, person = resolve_ids(load_ids(ids_file), key, ids)
    if ie or person:
        problems.append(f"{len(ie) + len(person)} supplier ids from the masked-ids file are still published")
    return problems
