"""The three language files must stay in step: same keys, same placeholders, no forbidden wording."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
LANGS = ("en", "hy", "ru")
PLACEHOLDER = re.compile(r"\{([^}|]+)(?:\|\w+)?\}")


def load(lang: str) -> dict:
    return json.loads((SITE / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def test_same_key_set_in_all_languages():
    en = set(load("en"))
    for lang in LANGS[1:]:
        other = set(load(lang))
        assert en == other, f"{lang}: missing {sorted(en - other)}, extra {sorted(other - en)}"


def test_same_placeholders_in_all_languages():
    en = load("en")
    for lang in LANGS[1:]:
        d = load(lang)
        for k, v in en.items():
            assert sorted(PLACEHOLDER.findall(v)) == sorted(PLACEHOLDER.findall(d[k])), f"{lang}:{k}"


def test_no_empty_strings():
    for lang in LANGS:
        assert all(isinstance(v, str) and v.strip() for v in load(lang).values()), lang


def test_every_key_used_in_html_exists():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'data-i18n(?:-aria)?="([^"]+)"', html))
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
