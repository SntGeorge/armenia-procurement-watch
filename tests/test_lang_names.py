"""Titles, buyers and participant names from the hy/ru pages; individual entrepreneurs recognised in every script."""
from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from apw.lang_names import LABELS, mask_names, parse_names_file, parse_names_html
from apw.parse import _INDIVIDUAL, MASKED_NAME, parse_html

FIX = Path(__file__).parent / "fixtures"


def localized(lang: str, title: str, buyer: str, names: dict[str, str]) -> str:
    """The English fixture with the portal's hy/ru header labels and the given texts: a stand-in for a /hy/ or /ru/ page
    (same markup, translated labels). Replace it with a saved real page once one exists."""
    html = gzip.open(FIX / "tid_40000_Finished.html.gz", "rt", encoding="utf-8").read()
    lab = LABELS[lang]
    for en, key in (("Code", "code"), ("Title", "title"), ("Procurer", "buyer")):
        html = html.replace(f'<div class="de_t">{en}</div>', f'<div class="de_t">{lab[key]}</div>', 1)
    html = html.replace("<div class=\"de_v\">Printing works</div>", f'<div class="de_v">{title}</div>', 1)
    html = html.replace("<div class=\"de_v\">Office of the Prime Minister of RA</div>", f'<div class="de_v">{buyer}</div>', 1)
    html = html.replace("<h3>Bids</h3>", "<h3>Ставки</h3>").replace("<h3>Live</h3>", "<h3>Аукцион</h3>")   # translated headings
    for old, new in names.items():
        html = html.replace(old, new)
    return html


def english_bids():
    return parse_html(gzip.open(FIX / "tid_40000_Finished.html.gz", "rt", encoding="utf-8").read(), tid=40000).bids


def test_russian_page_title_buyer_and_participants_joined_by_supplier_id():
    en = english_bids()
    assert en, "the fixture must have bids"
    first = en[0]
    html = localized("ru", "Полиграфические работы", "Аппарат премьер-министра РА", {first.supplier_name: "ООО Альфа"})
    r = parse_names_html(html, "ru", tid=40000)
    assert r.title == "Полиграфические работы" and r.buyer == "Аппарат премьер-министра РА" and r.code
    assert r.warnings == []
    assert len(r.participants) == len(en)
    p = next(p for p in r.participants if p.name == "ООО Альфа")
    assert p.supplier_id == first.supplier_id and p.lot_no == first.lot_no and p.place == first.place


def test_armenian_page_uses_armenian_labels():
    html = localized("hy", "Տպագրական աշխատանքներ", "ՀՀ վարչապետի աշխատակազմ", {})
    r = parse_names_html(html, "hy")
    assert r.title == "Տպագրական աշխատանքներ" and r.buyer == "ՀՀ վարչապետի աշխատակազմ"


def test_unknown_labels_fall_back_to_position_with_a_warning():
    html = localized("ru", "T", "B", {}).replace(LABELS["ru"]["title"], "???").replace(LABELS["ru"]["buyer"], "!!!")
    r = parse_names_html(html, "ru")
    assert (r.title, r.buyer) == ("T", "B") and len(r.warnings) == 2


def test_only_titles_buyers_and_names_are_read():
    assert set(parse_names_html(localized("ru", "T", "B", {}), "ru").model_dump()) == {"tid", "lang", "code", "title", "buyer", "participants", "warnings"}
    with pytest.raises(ValueError):
        parse_names_html("<html></html>", "en")
    assert parse_names_html("<html></html>", "hy").warnings == ["neither title nor buyer found"]


def test_parse_names_file_takes_the_tid_from_the_file_name(tmp_path):
    f = tmp_path / "123.html.gz"
    f.write_bytes(gzip.compress(localized("ru", "T", "B", {}).encode()))
    assert parse_names_file(f, "ru").tid == 123


@pytest.mark.parametrize("name", [
    "ԱՁ Հայկ Մինասյան", "Հայկ Մինասյան ԱՁ", "Ա/Ձ Գոռ", "Ա.Ձ. Գոռ Պետրոսյան", "Ա․Ձ Գոռ", "Անհատ ձեռնարկատեր Գոռ Պետրոսյան",
    "Գոռ Պետրոսյան անհատ ձեռնարկատիրոջ", "ИП Иванов Иван", "Иванов Иван И/П", "И/П Иванов", "И.П. Иванов", "Индивидуальный предприниматель Иванов",
    "POGHOS PETROSYAN I/E", "Ivan Ivanov IE", "Private entrepreneur Ivan"])
def test_individual_entrepreneurs_recognised_in_armenian_russian_and_english(name):
    assert _INDIVIDUAL.search(name), name


@pytest.mark.parametrize("name", ["ԱՁՆ ՍՊԸ", "Альфа ООО", "ՀԱՅԱՍՏԱՆԻ ՀԱՆՐԱՊԵՏՈՒԹՅԱՆ ՊՐՈԴՈՒԿՏ ՓԲԸ", "Ипподром ООО", "Pipe Works LLC", "Գրիգորյան ՍՊԸ"])
def test_companies_are_not_masked(name):
    assert not _INDIVIDUAL.search(name), name


def test_mask_names_hides_name_and_supplier_id_of_individual_entrepreneurs_only():
    en = english_bids()
    html = localized("ru", "T", "B", {en[0].supplier_name: "Иванов Иван И/П"})
    r = parse_names_html(html, "ru")
    target = next(p for p in r.participants if p.supplier_id == en[0].supplier_id)
    assert target.is_individual_entrepreneur and target.name == "Иванов Иван И/П"   # raw output keeps the flag for the join
    masked = mask_names(r)
    m = next(p for p in masked.participants if p.lot_no == target.lot_no and p.place == target.place and p.is_individual_entrepreneur)
    assert m.name == MASKED_NAME and m.supplier_id is None
    assert all(p.name != "Иванов Иван И/П" for p in masked.participants)
    others = [p for p in masked.participants if not p.is_individual_entrepreneur]
    assert all(p.supplier_id is not None for p in others)


def test_pilot_report_on_relabelled_pages(tmp_path):
    import gzip as gz
    from apw.lang_pilot import report
    en, hy, ru = tmp_path / "en", tmp_path / "hy", tmp_path / "ru"
    for d in (en, hy, ru):
        d.mkdir()
    (en / "40000.html.gz").write_bytes((FIX / "tid_40000_Finished.html.gz").read_bytes())
    (hy / "40000.html.gz").write_bytes(gz.compress(localized("hy", "Տպագրական", "ՀՀ վարչապետ", {}).encode()))
    (ru / "40000.html.gz").write_bytes(gz.compress(localized("ru", "Печать", "Премьер", {}).encode()))
    text = report(en, hy, ru)
    assert "1 tids" in text and "Տպագրական" in text and "Печать" in text and "unmasked after masking: 0" in text


def test_pasted_machine_translation_output_is_not_taken_as_a_title():
    html = localized("ru", "hamakargch’ayin tekhnika 21 / 5 000 Результаты перевода компьютерное оборудование", "Министерство", {})
    r = parse_names_html(html, "ru")
    assert r.title is None and r.buyer == "Министерство"
    assert any("machine-translation" in w for w in r.warnings)


def test_entrepreneur_found_in_translation_masks_the_english_bids_of_the_same_supplier():
    from apw.lang_names import entrepreneur_supplier_ids
    from apw.parse import mask_individual_entrepreneurs
    en = english_bids()
    target = next(b for b in en if not b.is_individual_entrepreneur)   # English name carries no marker
    r = parse_names_html(localized("ru", "T", "B", {target.supplier_name: "ИП Иванов Иван"}), "ru")
    ids = entrepreneur_supplier_ids(r)
    assert target.supplier_id in ids
    masked = mask_individual_entrepreneurs(en, ids)
    mine = [b for b in masked if b.lot_no == target.lot_no and b.place == target.place]
    assert mine and all(b.supplier_name == MASKED_NAME and b.supplier_id is None and b.is_individual_entrepreneur for b in mine)
    assert mask_individual_entrepreneurs(en)[0] is not None and sum(b.supplier_name == MASKED_NAME for b in mask_individual_entrepreneurs(en)) <= len(masked)


@pytest.mark.parametrize("name", ["I/Е Petrosyan Poghos", "І/E Ivan Ivanov", "PЕ Ivan", "Р/E Ivan", "I.Е. Ivan", "Ivan Ivanov IР"])
def test_latin_abbreviations_written_with_cyrillic_lookalike_letters_are_recognised(name):
    assert _INDIVIDUAL.search(name), name


@pytest.mark.parametrize("name,form", [
    ("«ՄԱՔՍ ՕԻԼ» ՍՊԸ", True), ("Էմիլ Գրիգորյանի անվան Երևանի Ոսկերչական գործարան ԲԲԸ", True), ("Հայաստանի Կարմիր Խաչի ՀԿ", True),
    ("Վանաձորի համալսարանի հիմնադրամ", True), ("Երևանի պոլիկլինիկա N5 ՓԲԸ", True), ("Ավտոսպասարկում ՊՈԱԿ", True), ("Էյչ Գրուպ ՍՊԸ", True),
    ("H Group LLC", True), ("ARARAT CJSC", True), ("Фонд развития", True), ("Գոռ Պետրոսյան Արամի", False), ("Պողոս Պետրոսյան Պողոսի", False),
    ("Ivan Ivanov", False), ("Աշոտ Մկրտչյան", False)])
def test_legal_form_rule_on_hy_names(name, form):
    from apw.lang_names import has_legal_form
    assert has_legal_form(name) is form
