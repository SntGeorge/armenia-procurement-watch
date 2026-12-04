"""apw.privacy: who is masked in published output, the hashed ids file, the check before publishing."""
from __future__ import annotations

import json

import pytest

from apw import privacy as P
from apw.parse import MASKED_NAME


@pytest.mark.parametrize("name", ["Supplier 7 LLC", "«Supplier 7» ՍՊԸ", "Supplier 7 CJSC", "ООО «Supplier 7»", "Supplier 7 Ltd.",
                                  "Supplier 7 foundation", "Supplier 7 հիմնադրամ", "Supplier 7 LCC", "Supplier 7 Group",
                                  "ՍՊԸ / Supplier 7 LLC", "Supplier 7 ՓԲԸ", "Supplier 7 ԲԲԸ", "ЗАО Supplier 7", "Supplier 7 ОАО", "Supplier 7 OJSC"])
def test_names_with_a_legal_form(name):
    assert P.has_legal_form(name) and P.mask_reason(name) is None


@pytest.mark.parametrize("name", ["Sample Person", "Անուն Ազգանուն", "Иванов Иван", "SAMPLE", "«Sample»", "Supplier 7"])
def test_names_without_a_legal_form_are_masked_by_the_strict_rule(name):
    assert not P.has_legal_form(name)
    assert P.mask_reason(name) == "no_legal_form" and P.mask_reason(name, strict=False) is None


@pytest.mark.parametrize("name", ["Sample Person IE", "ԱՁ Անուն Ազգանուն", "ИП Иванов Иван", "PЕ Sample Person", "I/Е Sample LLC"])
def test_entrepreneur_markers_win_over_everything(name):
    assert P.mask_reason(name) == "entrepreneur" and P.mask_reason(name, strict=False) == "entrepreneur"


def test_masked_names_are_left_alone():
    assert P.mask_reason(MASKED_NAME) is None and P.mask_reason(P.MASKED_UNNAMED) is None and P.mask_reason("") is None


def test_ids_file_holds_hashes_only_and_resolves_them(tmp_path):
    key = P.ids_key()
    f = tmp_path / "ids.json"
    P.save_ids(f, key, [123456], [654321])
    text = f.read_text()
    assert "123456" not in text and "654321" not in text and json.loads(text)["scheme"] == P.SCHEME
    assert P.resolve_ids(P.load_ids(f), key, [123456, 654321, 7, None]) == ({123456}, {654321})
    assert P.resolve_ids(P.load_ids(f), b"another key", [123456, 654321]) == (set(), set())


def test_plain_ids_file_is_refused(tmp_path):
    f = tmp_path / "old.json"
    f.write_text(json.dumps({"ie_ids": [1], "person_ids": [2]}))
    with pytest.raises(SystemExit):
        P.load_ids(f)


def test_no_key_no_ids(monkeypatch):
    monkeypatch.delenv(P.KEY_ENV)
    assert P.ids_key(required=False) is None
    with pytest.raises(SystemExit):
        P.ids_key()


def test_check_bids_counts_problems_without_names(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    con.execute("CREATE TABLE b (supplier_name VARCHAR, supplier_id BIGINT, is_individual_entrepreneur BOOLEAN)")
    con.executemany("INSERT INTO b VALUES (?, ?, ?)", [("Supplier 1 LLC", 1, False), ("Sample Person", 2, False), ("ИП Иванов", 3, False),
                                                       (MASKED_NAME, 4, True), ("Supplier 5 LLC", 5, True)])
    problems = P.check_bids(con, "b", None, require_ids=False)
    assert len(problems) == 4 and not any(w in " ".join(problems) for w in ("Sample", "Иванов", "Supplier"))
    con.execute("DELETE FROM b WHERE supplier_id > 1")
    assert P.check_bids(con, "b", None, require_ids=False) == []
    assert P.check_bids(con, "b", tmp_path / "missing.json", require_ids=True)       # a public check needs the ids file
    P.save_ids(tmp_path / "ids.json", P.ids_key(), [], [1])
    assert P.check_bids(con, "b", tmp_path / "ids.json", require_ids=True)           # supplier 1 is in it
