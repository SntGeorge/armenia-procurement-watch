"""The three language files must stay in step: same keys, same placeholders, no forbidden wording."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
LANGS = ("en", "hy", "ru")
PLACEHOLDER = re.compile(r"\{([^}|]+)(?:\|([\w:]+))?\}")
# Intl.PluralRules categories the page can ask for, per language (counted nouns: ru has one/few/many, en and hy one/other)
CATEGORIES = {"en": {"one", "other"}, "hy": {"one", "other"}, "ru": {"one", "few", "many", "other"}}


def plain(d: dict) -> dict:
    return {k: v for k, v in d.items() if not k.startswith("plural.")}


def load(lang: str) -> dict:
    return json.loads((SITE / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def test_same_key_set_in_all_languages():
    en = set(plain(load("en")))
    for lang in LANGS[1:]:
        other = set(plain(load(lang)))
        assert en == other, f"{lang}: missing {sorted(en - other)}, extra {sorted(other - en)}"


def test_plural_forms_complete_in_every_language():
    bases = {lang: {k.split(".")[1] for k in load(lang) if k.startswith("plural.")} for lang in LANGS}
    assert bases["en"] and bases["en"] == bases["ru"] == bases["hy"], bases
    for lang in LANGS:
        d = load(lang)
        for base in bases[lang]:
            have = {k.split(".")[2] for k in d if k.startswith(f"plural.{base}.")}
            assert have == CATEGORIES[lang], f"{lang}: plural.{base} has {sorted(have)}, needs {sorted(CATEGORIES[lang])}"


def test_plural_placeholders_point_to_existing_forms():
    for lang in LANGS:
        d = load(lang)
        for k, v in d.items():
            for _, f in PLACEHOLDER.findall(v):
                if f.startswith("plural:"):
                    assert f"plural.{f[7:]}.other" in d, f"{lang}:{k} uses unknown {f}"


def test_russian_says_admitted_application_not_valid_bid():
    text = " ".join(load("ru").values()).lower()
    assert "валидн" not in text and "допущенн" in text


def test_same_placeholders_in_all_languages():
    en = load("en")
    for lang in LANGS[1:]:
        d = load(lang)
        for k, v in plain(en).items():
            # the same data paths and parameters in every language (a plural word may repeat a path, hence sets)
            assert {p for p, _ in PLACEHOLDER.findall(v)} == {p for p, _ in PLACEHOLDER.findall(d[k])}, f"{lang}:{k}"


def test_no_empty_strings():
    for lang in LANGS:
        assert all(isinstance(v, str) and v.strip() for v in load(lang).values()), lang


def test_every_key_used_in_html_exists():
    html = "".join((SITE / n).read_text(encoding="utf-8") for n in ("index.html", "explore.html"))
    used = set(re.findall(r'data-(?:i18n(?:-aria|-soon|-placeholder)?|title|description)="([^"]+)"', html))
    used |= {f"x.th.{c}" for c in ("code", "title", "buyer", "type", "status", "published", "n_lots", "sum_estimate", "n_lots_one_valid_bid")}
    assert used and used <= set(load("en")), sorted(used - set(load("en")))


@pytest.mark.parametrize("lang,bad", [("ru", ["наруш", "коррупц"]), ("hy", ["խախտում", "կոռուպցի"]), ("en", ["corrupt", "decoy"])])
def test_forbidden_wording_absent(lang, bad):
    text = " ".join(load(lang).values()).lower()
    for w in bad:
        assert w not in text, f"{lang}: {w}"


def test_risk_indicator_term_is_uniform():
    assert "индикатор риска" in " ".join(load("ru").values()).lower()
    assert "ռիսկի ցուցիչ" in " ".join(load("hy").values())


def test_config_flag_exists():
    cfg = json.loads((SITE / "config.json").read_text(encoding="utf-8"))
    assert isinstance(cfg["hy_machine_translation_note"], bool) and cfg["default_language"] in LANGS


PORTAL_STATUSES = ["Published", "End bid", "Live", "Accept rating", "Before accept correction",
                   "Accept correction rating", "Award", "Finished", "Failed", "Canceled"]   # as listed by the portal's own status filter


def test_explorer_uses_portal_words_for_statuses_and_types():
    ru, hy = load("ru"), load("hy")
    for lang in LANGS:
        d = load(lang)
        for s in PORTAL_STATUSES:
            assert d[f"x.status.{s}"].strip()
        for ty in ("Goods", "Services", "Works"):
            assert d[f"x.type.{ty}"].strip()
    assert ru["x.status.Finished"] == "Законченный" and ru["x.th.buyer"] == "Покупатель"
    assert ru["x.type.Goods"] == "Товар" and ru["x.d.place"] == "Занятое место" and ru["x.d.participant"] == "Поданные заявки"
    assert ru["x.th.sum_estimate"] == "Ориентировочная цена" and ru["x.d.status"] == "Статус участника"
    assert hy["x.status.Finished"] == "Ավարտված" and hy["x.th.buyer"] == "Գնորդ" and hy["x.type.Goods"] == "Ապրանք"
    assert load("en")["x.th.buyer"] == "Procurer" and load("en")["x.d.place"] == "Occupied place"


def test_explorer_defaults_to_completed_tenders_and_says_so():
    js = (SITE / "explore.js").read_text(encoding="utf-8")
    assert 'status: DONE' in js and '"Finished": 1, "Award": 1' in js and 'sort: "published", dir: -1' in js
    html = (SITE / "explore.html").read_text(encoding="utf-8")
    assert 'id="status-note"' in html and 'data-i18n="x.names_note"' in html
    assert "английской версии" in load("ru")["x.names_note"] and "English version" in load("en")["x.names_note"]
