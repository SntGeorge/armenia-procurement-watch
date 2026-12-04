#!/usr/bin/env python3
"""Anonymize saved tender pages for tests/fixtures: no participant name and no portal supplier id stays in the page.

    python scripts/anonymize_fixtures.py <page.html.gz> [...]        # rewrites the files in place

Every participant (the text of each ``bo_details`` link) becomes ``Supplier N``; what the parser and the masking rules look at is
kept on the synthetic name: individual-entrepreneur markers (also the Cyrillic look-alikes), legal forms and organisation words,
test-participant markers, pasted machine-translation markers. A marker that opened the name still opens it. Supplier ids in the
links become pseudo-ids 100000 + N. N is the rank of the original id among the pages anonymized in one run (deterministic, and the
same supplier gets the same N and pseudo-id in every page of that run), after the numbers that the anonymized fixtures already use.
Pages that are anonymized already are left as they are.

``scripts/fetch_samples.sh`` runs it on the pages it saves; the pre-commit hook refuses raw pages outside tests/fixtures.
"""
from __future__ import annotations

import gzip
import html
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from apw.lang_names import _ARTEFACT  # noqa: E402
from apw.parse import _INDIVIDUAL, _TEST_NAME  # noqa: E402
from apw.privacy import _LEGAL_FORM  # noqa: E402

PSEUDO_BASE = 100000
_LINK = re.compile(r'(<a\b[^>]*href="[^"]*bo_details[^"]*?/id/)(\d+)([^"]*"[^>]*>)(.*?)(</a>)', re.S | re.I)
_TEXT = re.compile(r"(>|^)([^<]+)(?=<|$)")
_SYNTH = re.compile(r"Supplier \d+")


def _kept(text: str) -> list[tuple[int, str]]:
    """(position, token) of everything the parser / masking rules react to, in page order, without overlaps."""
    found: list[tuple[int, int, str]] = []
    for rx in (_INDIVIDUAL, _TEST_NAME, _LEGAL_FORM, _ARTEFACT):
        for m in rx.finditer(text):
            if m.group(0).strip() and not any(s < m.end() and m.start() < e for s, e, _ in found):
                found.append((m.start(), m.end(), m.group(0)))
    return [(s, t) for s, _, t in sorted(found)]


def synth_name(text: str, n: int) -> str:
    """'ԱՁ Անուն Ազգանուն' -> 'ԱՁ Supplier 12'; 'Name LLC' -> 'Supplier 12 LLC'; 'Name' -> 'Supplier 12'."""
    raw = html.unescape(text)
    lead = len(raw) - len(raw.lstrip())
    kept = _kept(raw)
    head = [t for s, t in kept if s == lead]
    tail = [t for s, t in kept if s != lead]
    return " ".join(head + [f"Supplier {n}"] + tail)


def _rewrite_text(inner: str, n: int) -> str:
    def one(m: re.Match) -> str:
        if not m.group(2).strip():
            return m.group(0)
        lead = m.group(2)[: len(m.group(2)) - len(m.group(2).lstrip())]
        trail = m.group(2)[len(m.group(2).rstrip()):]
        return m.group(1) + lead + html.escape(synth_name(m.group(2).strip(), n), quote=False) + trail
    return _TEXT.sub(one, inner)


def supplier_ids(pages: list[str]) -> list[int]:
    return sorted({int(m.group(2)) for page in pages for m in _LINK.finditer(page)})


def known_names(pages: list[str], rank: dict[int, int]) -> dict[str, int]:
    """Every text line of every participant link -> its N. The same names also stand in other tables of the page
    (the per-lot participant lists have no link), so they are replaced wherever they occur."""
    out: dict[str, int] = {}
    for page in pages:
        for m in _LINK.finditer(page):
            for t in _TEXT.finditer(m.group(4)):
                text = html.unescape(t.group(2)).strip()
                if sum(ch.isalpha() for ch in text) >= 3:   # "-" or "ИП" alone are not names to look for elsewhere
                    out.setdefault(text, rank[int(m.group(2))])
    return out


def anonymize(page: str, rank: dict[int, int], names: dict[str, int] | None = None) -> str:
    def link(m: re.Match) -> str:
        n = rank[int(m.group(2))]
        return m.group(1) + str(PSEUDO_BASE + n) + m.group(3) + _rewrite_text(m.group(4), n) + m.group(5)
    page = _LINK.sub(link, page)
    if not names:
        return page
    # longest first: a short name inside a longer one is not cut in half; whole words only
    order = [(re.compile(rf"(?<!\w){re.escape(n)}(?!\w)"), n) for n in sorted(names, key=len, reverse=True)]

    def text(m: re.Match) -> str:
        t = html.unescape(m.group(2))
        if not t.strip() or _SYNTH.search(t):
            return m.group(0)
        changed = False
        for rx, name in order:
            if rx.search(t):
                t = rx.sub(lambda _m, name=name: synth_name(name, names[name]), t)
                changed = True
        return m.group(1) + html.escape(t, quote=False) if changed else m.group(0)
    return _TEXT.sub(text, page)


def _done(page: str) -> bool:
    return any(_SYNTH.search(m.group(4)) for m in _LINK.finditer(page))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    files = [Path(a) for a in argv]
    pages = [gzip.decompress(f.read_bytes()).decode("utf-8") for f in files]
    todo = [(f, p) for f, p in zip(files, pages) if not _done(p)]
    if not todo:
        print("all pages are anonymized already; nothing done")
        return 0
    # numbers already used by anonymized fixtures (also those not given here): new suppliers continue after them
    used = [int(m.group(2)) - PSEUDO_BASE for f in (ROOT / "tests" / "fixtures").rglob("*.html.gz") if f.resolve() not in {x.resolve() for x, _ in todo}
            for m in _LINK.finditer(gzip.decompress(f.read_bytes()).decode("utf-8")) if _SYNTH.search(m.group(4))]
    offset = max(used, default=0)
    ids = supplier_ids([p for _, p in todo])
    rank = {i: offset + k for k, i in enumerate(ids, 1)}
    names = known_names([p for _, p in todo], rank)
    for f, page in todo:
        f.write_bytes(gzip.compress(anonymize(page, rank, names).encode("utf-8"), 9, mtime=0))
    print(f"{len(todo)} pages ({len(files) - len(todo)} already anonymized), {len(ids)} suppliers -> "
          f"Supplier {offset + 1}..{offset + len(ids)}, ids {PSEUDO_BASE + offset + 1}..{PSEUDO_BASE + offset + len(ids)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
