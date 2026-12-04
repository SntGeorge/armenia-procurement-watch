"""The English fallback inside index.html, and the release link that must never be dead."""
from __future__ import annotations

import json
import re
import shutil
import urllib.error
from pathlib import Path

import pytest

from apw import release_status, site_static

SITE = Path(__file__).resolve().parents[1] / "site"


def copy_site(tmp_path: Path) -> Path:
    dst = tmp_path / "site"
    shutil.copytree(SITE, dst)
    return dst


@pytest.mark.parametrize("page", site_static.PAGES)
def test_committed_pages_are_in_step_with_en_json_and_data(page):
    assert site_static.render(SITE, page) == (SITE / page).read_text(encoding="utf-8"), "run: python -m apw.site_static"


def test_explorer_fallback_text_and_title():
    page = (SITE / "explore.html").read_text(encoding="utf-8")
    assert "<title>Explore the data: Armenia Procurement Watch</title>" in page and "Buyer, title or code" in page
    assert "Data fetched up to December" in page or "Data fetched up to" in page


def test_fallback_text_is_there_before_javascript_runs():
    page = (SITE / "index.html").read_text(encoding="utf-8")
    assert "How much competition is there" in page and "44.8%" in page
    assert not re.search(r'data-i18n="[^"]+"[^>]*></', page), "an element with data-i18n is still empty"
    assert not re.search(r"\{[a-z_.0-9]+(\|[\w:]+)?\}", re.sub(r'data-t="[^"]*"', "", page)), "an unfilled placeholder"
    assert 'aria-label="' in page and "<title>Armenia Procurement Watch" in page


def test_release_link_only_when_published(tmp_path):
    site = copy_site(tmp_path)
    for published in (False, True):
        (site / "data" / "release.json").write_text(json.dumps({"tag": "data-v1", "published": published}), encoding="utf-8")
        page = site_static.render(site)
        assert ("releases/tag/data-v1" in page) is published
        assert ("coming soon" in page) is (not published)


def test_plural_words_in_english(tmp_path):
    strings, data = site_static.load(SITE)
    assert site_static.fill("{n|int} {n|plural:lots}", {"n": 1}, strings) == "1 lot"
    assert site_static.fill("{n|int} {n|plural:lots}", {"n": 1500}, strings) == "1,500 lots"
    assert site_static.fill("{n|pct1}", {"n": 0.25}, strings) == "0.3%"   # Intl rounds half away from zero


def fake_http(monkeypatch, code=None, exc=None):
    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
    def urlopen(req, timeout=0):
        if exc: raise exc
        if code != 200: raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return R()
    monkeypatch.setattr(release_status.urllib.request, "urlopen", urlopen)


def test_release_status_answers(monkeypatch):
    fake_http(monkeypatch, 200); assert release_status.published("a/b", "t") is True
    fake_http(monkeypatch, 404); assert release_status.published("a/b", "t") is False
    fake_http(monkeypatch, 403); assert release_status.published("a/b", "t") is None   # rate limit: cannot tell
    fake_http(monkeypatch, exc=urllib.error.URLError("offline")); assert release_status.published("a/b", "t") is None


def test_release_status_keeps_previous_answer_when_it_cannot_tell(tmp_path):
    out = tmp_path / "release.json"
    assert release_status.write(out, "data-v1", None)["published"] is False       # nothing known: safe answer
    release_status.write(out, "data-v1", True)
    doc = release_status.write(out, "data-v1", None)
    assert doc["published"] is True and doc["answered"] is False
    assert release_status.write(out, "data-v1", False)["published"] is False


def test_site_data_check_needs_release_json(tmp_path):
    from apw import site_data
    data = tmp_path / "data"
    shutil.copytree(SITE / "data", data)
    assert site_data.check(data) == []
    (data / "release.json").unlink()
    assert any("release.json" in p for p in site_data.check(data))
    (data / "release.json").write_text('{"tag": "data-v1", "published": "yes"}', encoding="utf-8")
    assert any("boolean" in p for p in site_data.check(data))
