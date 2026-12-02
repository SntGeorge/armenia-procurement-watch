"""Buyer (procurer) name normalization. The site gives no buyer id, only a free-text name.

Pipeline: manual synonym dictionary (exact variant -> canonical name) -> cleaning rules -> key.
Names with nothing identifying left after cleaning (the site cuts some names at a quote
character, e.g. just ``CJSC`` or ``The fund of``) are marked ``ambiguous`` and never merged.

``python -m apw.buyers data/raw reports/buyers_review.md`` lists ambiguous names and likely
duplicates across spellings / scripts so that a human can extend ``data/buyer_synonyms.csv``.
"""
from __future__ import annotations

import csv
import difflib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

# legal-form and noise tokens (compared after casefold). Only these are dropped.
_LEGAL = {
    "cjsc", "ojsc", "jsc", "csjc", "llc", "ltd", "sne", "snco", "npo", "pie", "spu",
    "փբը", "պփբը", "բբը", "սպը", "հոակ", "պոակ", "հկ", "հկհ",
}
_NOISE = {"the", "of", "ra", "republic", "armenia", "հհ", "հայաստանի", "հանրապետության"}
# words that do not identify a buyer on their own: a name made only of these was cut by the site
_GENERIC = {
    "fund", "foundation", "center", "centre", "medical", "municipality", "community", "ministry", "committee",
    "service", "university", "state", "national", "company", "institute", "agency", "office", "department",
    "ֆոնդ", "հիմնադրամ", "կենտրոն", "համալսարան", "նախարարություն", "կոմիտե", "ծառայություն",
}
_ARMENIAN = re.compile("[\u0531-\u058F]")
_PUNCT = re.compile(r"[«»“”„\"‘’'`´,.;:<>()\[\]{}|/\\_*!?—–-]+|>>|<<")
_ARM2LAT = {
    "ու": "u", "և": "ev", "ա": "a", "բ": "b", "գ": "g", "դ": "d", "ե": "e", "զ": "z", "է": "e", "ը": "y",
    "թ": "t", "ժ": "zh", "ի": "i", "լ": "l", "խ": "kh", "ծ": "ts", "կ": "k", "հ": "h", "ձ": "dz",
    "ղ": "gh", "ճ": "ch", "մ": "m", "յ": "y", "ն": "n", "շ": "sh", "ո": "o", "չ": "ch", "պ": "p",
    "ջ": "j", "ռ": "r", "ս": "s", "վ": "v", "տ": "t", "ր": "r", "ց": "ts", "փ": "p", "ք": "k", "օ": "o", "ֆ": "f",
}


@dataclass(frozen=True)
class Buyer:
    raw: str  # name as published
    name: str  # after the synonym dictionary (what we display)
    key: str  # grouping key; equal keys = same buyer
    ambiguous: bool  # too short to identify a buyer; kept apart


def load_synonyms(path: str | Path | None) -> dict[str, str]:
    if path is None or not Path(path).exists():
        return {}
    with open(path, encoding="utf-8", newline="") as fh:
        return {_ws(r["variant"]): _ws(r["canonical"]) for r in csv.DictReader(fh) if r.get("variant") and r.get("canonical")}


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def tokens(name: str) -> list[str]:
    s = unicodedata.normalize("NFKC", name).casefold()
    s = _PUNCT.sub(" ", s)
    toks = [t for t in s.split() if t not in _LEGAL and t not in _NOISE]
    return sorted(toks)  # order-insensitive: "Municipality of Ani" == "Ani Municipality"


def translit(text: str) -> str:
    s = text.casefold()
    for k in sorted(_ARM2LAT, key=len, reverse=True):
        s = s.replace(k, _ARM2LAT[k])
    return s


def normalize(raw: str, synonyms: dict[str, str] | None = None) -> Buyer:
    name = (synonyms or {}).get(_ws(raw), _ws(raw))
    toks = tokens(name)
    ambiguous = all(t in _GENERIC for t in toks)  # also true when nothing is left (a bare "CJSC")
    key = ("ambiguous:" + name.casefold()) if ambiguous else " ".join(toks)
    return Buyer(raw=raw, name=name, key=key, ambiguous=ambiguous)


def group_buyers(names: Counter, synonyms: dict[str, str] | None = None) -> dict[str, dict]:
    """names: raw name -> number of tenders. Returns key -> {display, tenders, variants}."""
    groups: dict[str, dict] = {}
    for raw, n in names.items():
        b = normalize(raw, synonyms)
        g = groups.setdefault(b.key, {"tenders": 0, "variants": Counter(), "ambiguous": b.ambiguous})
        g["tenders"] += n
        g["variants"][b.name] += n
    for g in groups.values():
        g["display"] = g["variants"].most_common(1)[0][0]
    return groups


def candidate_pairs(groups: dict[str, dict], threshold: float = 0.86) -> list[tuple[float, str, str]]:
    """Same buyer written in Latin and in Armenian: similar once the Armenian is transliterated.

    Only cross-script pairs are suggested: near-identical names in the same script are usually
    different towns or hospitals (Sevan / Sisian), which would only produce false alarms.
    """
    items = [(k, translit(" ".join(tokens(g["display"]))), bool(_ARMENIAN.search(g["display"])))
             for k, g in groups.items() if not g["ambiguous"]]
    out = []
    for i, (k1, t1, a1) in enumerate(items):
        for k2, t2, a2 in items[i + 1:]:
            if a1 == a2 or abs(len(t1) - len(t2)) > 12:
                continue
            r = difflib.SequenceMatcher(None, t1, t2).ratio()
            if r >= threshold:
                out.append((round(r, 3), groups[k1]["display"], groups[k2]["display"]))
    return sorted(out, reverse=True)


def main(argv: list[str] | None = None) -> int:
    from apw.parse import parse_file

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m apw.buyers <raw dir> <review .md>")
        return 2
    raw = Path(args[0])
    names: Counter = Counter()
    examples: dict[str, list[str]] = defaultdict(list)
    index = [json.loads(line) for line in (raw / "_index.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in index:
        if row["status"] != 200:
            continue
        t = parse_file(raw / f"{row['tid']}.html.gz").tender
        if t.procurer:
            names[t.procurer] += 1
            if len(examples[t.procurer]) < 3:
                examples[t.procurer].append(f"tid {t.tid}: {t.code} - {(t.title or '')[:70]}")
    syn = load_synonyms("data/buyer_synonyms.csv")
    groups = group_buyers(names, syn)
    lines = ["# Buyer name review", "",
             f"{len(names)} distinct names as published, {len(groups)} after normalization.", "",
             "Add confirmed pairs to `data/buyer_synonyms.csv` (variant,canonical,note).", "",
             "## Ambiguous names (cut by the site, cannot be identified)", ""]
    for k, g in sorted(groups.items()):
        if g["ambiguous"]:
            for v in g["variants"]:
                lines.append(f"- `{v}` ({g['variants'][v]} tenders) e.g. " + "; ".join(examples[v]))
    lines += ["", "## Possible duplicates (different keys, similar once transliterated)", ""]
    pairs = candidate_pairs(groups)
    lines += [f"- {r}: `{a}`  <->  `{b}`" for r, a, b in pairs] or ["- none"]
    lines += ["", "## Merged variants (same key, different spelling)", ""]
    merged = [g for g in groups.values() if len(g["variants"]) > 1]
    lines += [f"- {' | '.join(f'`{v}`' for v in g['variants'])}" for g in merged] or ["- none"]
    Path(args[1]).parent.mkdir(parents=True, exist_ok=True)
    Path(args[1]).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(names)} names -> {len(groups)} buyers; {len(pairs)} candidate pairs; review: {args[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
