"""Pre-render the English texts into site/index.html and site/explore.html so the page is readable before (or without) JavaScript.

app.js replaces these texts with the chosen language, so en.json stays the single source of the wording:
this script copies en.json (with the numbers from site/data/*.json filled in) into every element marked
`data-i18n`, `data-t` or `data-i18n-aria`. The charts, the completeness table and the notes under the charts are
drawn by JavaScript only.

    python -m apw.site_static [<site dir, default site>]          # rewrite index.html
    python -m apw.site_static --check [<site dir>]                # exit 1 if index.html is out of date
"""
from __future__ import annotations

import html
import json
import re
import sys
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

PLACEHOLDER = re.compile(r"\{([^}|]+)(?:\|([\w:]+))?\}")
PAGES = ("index.html", "explore.html")
DATA_FILES = ("summary", "by_year", "by_type", "price_drop", "implausible", "completeness", "release")


def _round(v, digits: int) -> Decimal:
    # Intl.NumberFormat rounds the exact binary value half away from zero; Decimal(float) is that exact value
    return Decimal(v).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def _int(v) -> str:
    return f"{_round(v, 0):,}"


def _pct1(v) -> str:
    return f"{_round(v, 1):,}%"


def _date(v) -> str:
    d = date.fromisoformat(v)
    return f"{d:%B} {d.day}, {d.year}"


def _plural_en(n) -> str:
    return "one" if float(n) == 1 else "other"


def load(site: Path) -> tuple[dict, dict]:
    strings = json.loads((site / "i18n" / "en.json").read_text(encoding="utf-8"))
    data = {f: json.loads((site / "data" / f"{f}.json").read_text(encoding="utf-8")) for f in DATA_FILES}
    return strings, data


def fill(text: str, data: dict, strings: dict) -> str:
    def one(m):
        path, f = m.group(1), m.group(2)
        v = data
        for part in path.split("."):
            v = v.get(part) if isinstance(v, dict) else None
        if v is None:
            return m.group(0)
        if f is None:
            return str(v)
        if f.startswith("plural:"):
            return strings[f"plural.{f[7:]}.{_plural_en(v)}"]
        return {"int": _int, "pct1": _pct1, "date": _date}[f](v)
    return PLACEHOLDER.sub(one, text)


def render(site_dir: str | Path = "site", page_name: str = "index.html") -> str:
    site = Path(site_dir)
    strings, data = load(site)
    published = bool(data["release"].get("published"))
    page = (site / page_name).read_text(encoding="utf-8")
    root = re.search(r"<html\b[^>]*>", page).group(0)
    title_key = (re.search(r'data-title="([^"]+)"', root) or [None, "meta.title"])[1]
    desc_key = (re.search(r'data-description="([^"]+)"', root) or [None, "meta.description"])[1]

    def t(key):
        return fill(strings[key], data, strings)

    def element(m):
        open_tag, key = m.group(1), m.group(3)
        soon = re.search(r'\bdata-i18n-soon="([^"]+)"', open_tag)
        if soon and not published:
            key = soon.group(1)
        return open_tag + t(key) + m.group(5)

    page = re.sub(r'(<(\w+)\b[^>]*\bdata-i18n="([^"]+)"[^>]*>)(.*?)(</\2>)', element, page, flags=re.S)
    page = re.sub(r'(<span\b[^>]*\bdata-t="([^"]+)"[^>]*>)(.*?)(</span>)',
                  lambda m: m.group(1) + html.escape(fill(html.unescape(m.group(2)), data, strings)) + m.group(4), page, flags=re.S)

    def aria(m):
        tag = m.group(0)
        value = html.escape(t(re.search(r'data-i18n-aria="([^"]+)"', tag).group(1)), quote=True)
        if 'aria-label="' in tag:
            return re.sub(r'aria-label="[^"]*"', f'aria-label="{value}"', tag, count=1)
        return tag[:-1] + f' aria-label="{value}">'
    page = re.sub(r'<\w+\b[^>]*\bdata-i18n-aria="[^"]+"[^>]*>', aria, page)
    def placeholder(m):
        tag = m.group(0)
        value = html.escape(t(re.search(r'data-i18n-placeholder="([^"]+)"', tag).group(1)), quote=True)
        if re.search(r'(?<![\w-])placeholder="', tag):
            return re.sub(r'(?<![\w-])placeholder="[^"]*"', f'placeholder="{value}"', tag, count=1)
        return tag[:-1] + f' placeholder="{value}">'
    page = re.sub(r'<\w+\b[^>]*\bdata-i18n-placeholder="[^"]+"[^>]*>', placeholder, page)
    page = re.sub(r"(<title>)(.*?)(</title>)", lambda m: m.group(1) + html.escape(t(title_key)) + m.group(3), page, flags=re.S)
    page = re.sub(r'(<meta name="description" content=")[^"]*(")', lambda m: m.group(1) + html.escape(t(desc_key), quote=True) + m.group(2), page)
    return page



def write(site_dir: str | Path = "site") -> bool:
    site, changed = Path(site_dir), False
    for name in PAGES:
        new = render(site, name)
        if new != (site / name).read_text(encoding="utf-8"):
            (site / name).write_text(new, encoding="utf-8")
            changed = True
    return changed


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if a and a[0] == "--check":
        site = Path(a[1] if len(a) > 1 else "site")
        stale = [n for n in PAGES if render(site, n) != (site / n).read_text(encoding="utf-8")]
        if stale:
            print(f"{', '.join(stale)} out of date: run python -m apw.site_static {site}")
            return 1
        print(f"{site}: {', '.join(PAGES)} up to date")
        return 0
    if len(a) > 1:
        print(__doc__)
        return 2
    changed = write(a[0] if a else "site")
    print("pages updated" if changed else "pages already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
