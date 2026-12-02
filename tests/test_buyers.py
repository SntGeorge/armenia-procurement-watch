from __future__ import annotations

from collections import Counter

from apw.buyers import candidate_pairs, group_buyers, load_synonyms, normalize, translit


def key(name, syn=None):
    return normalize(name, syn).key


def test_word_order_and_ra_noise_do_not_split_a_buyer():
    assert key("Ministry of Justice of the Republic of Armenia") == key("RA Ministry of Justice")
    assert key("Ministry of Finance RA") == key("RA Ministry of Finance")
    assert key("Municipality of Ani") == key("Ani Municipality")


def test_legal_forms_and_quotes_are_ignored():
    assert key("CJSC “Karen Demirchyan Yerevan Metro”") == key("Karen Demirchyan Yerevan Metro CJSC")
    assert key("«Կանաչապատում և շրջակա միջավայրի պահպանություն» ՀՈԱԿ") == key("Կանաչապատում և շրջակա միջավայրի պահպանություն")
    assert key("''Road Department") == key("Road Department")
    assert key("Artashat Medical Center CJSC") == key("CJSC Artashat Medical Center")


def test_different_buyers_are_not_merged():
    assert key("Metsamor Municipality") != key("ՄԵԾԱՄՈՐԻ ԲԺՇԿԱԿԱՆ ԿԵՆՏՐՈՆ ՓԲԸ")
    assert key("Sevan mental health center CJsC") != key("ՍԵՎԱՆԻ ԲԺՇԿԱԿԱՆ ԿԵՆՏՐՈՆ ՓԲԸ")
    assert key("Gavar Municipality of Gegharkunik Marz of the RA") != key("Gavar state university Foundation")


def test_names_cut_by_the_site_are_ambiguous_and_stay_apart():
    for cut in ("CJSC", "The fund of", "< > FOUNDATION"):
        assert normalize(cut).ambiguous
    assert normalize("The fund of").key != normalize("< > FOUNDATION").key
    for real in ("Probation Service", "ՀԱՅՓՈՍՏ ՓԲԸ", "«EREVAN» CJSC", "EKENG CJSC", "Analitik CJSC"):
        assert not normalize(real).ambiguous, real


def test_manual_synonyms_win_and_fix_mixed_script_names(tmp_path):
    csvf = tmp_path / "s.csv"
    csvf.write_text("variant,canonical,note\n\"Staff of Shirak Marzpet of tհe Republic of Armenia\",\"Staff of Shirak Marzpet of the Republic of Armenia\",x\n", encoding="utf-8")
    syn = load_synonyms(csvf)
    a = normalize("Staff of Shirak Marzpet of tհe Republic of Armenia", syn)
    b = normalize("Staff of Shirak Marzpet of the Republic of Armenia", syn)
    assert a.key == b.key and a.name == "Staff of Shirak Marzpet of the Republic of Armenia"
    assert normalize("Staff of Shirak Marzpet of tհe Republic of Armenia").key != b.key  # without the dictionary it splits


def test_repo_synonym_file_loads():
    syn = load_synonyms("data/buyer_synonyms.csv")
    assert any("Shirak Marzpet" in v for v in syn.values())


def test_grouping_counts_tenders_and_picks_most_common_spelling():
    g = group_buyers(Counter({"Yerevan Municipality": 5, "YEREVAN MUNICIPALITY": 1, "Probation Service": 2}))
    assert len(g) == 2
    top = max(g.values(), key=lambda x: x["tenders"])
    assert top["tenders"] == 6 and top["display"] == "Yerevan Municipality"


def test_transliteration_finds_cross_script_candidates():
    assert translit("Գորիսի") == "gorisi"
    g = group_buyers(Counter({"GORISI BGSKAKAN KENTRON CJSC": 11, "Գորիսի բժշկական կենտրոն ՓԲԸ": 1, "Metsamor Municipality": 3}))
    pairs = candidate_pairs(g, threshold=0.8)
    assert len(pairs) == 1 and {pairs[0][1], pairs[0][2]} == {"GORISI BGSKAKAN KENTRON CJSC", "Գորիսի բժշկական կենտրոն ՓԲԸ"}


def test_same_script_lookalikes_are_not_suggested():
    g = group_buyers(Counter({"ՍԵՎԱՆԻ ԲԺՇԿԱԿԱՆ ԿԵՆՏՐՈՆ ՓԲԸ": 15, "ՍԻՍԻԱՆԻ ԲԺՇԿԱԿԱՆ ԿԵՆՏՐՈՆ ՓԲԸ": 5}))
    assert candidate_pairs(g, threshold=0.8) == []
