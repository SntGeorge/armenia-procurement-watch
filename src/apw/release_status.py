"""Is the GitHub release behind the "Get the data" link published? Writes site/data/release.json.

The page shows "coming soon" instead of a link while the release does not exist (the link would be a 404).
Only the public GitHub API of our own repository is asked (stdlib urllib, no new dependency). A network error or rate limit
keeps the previous answer; without a previous answer the safe answer is "not published".

    python -m apw.release_status [<owner/repo> [<tag> [<out json>]]]
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_REPO = "SntGeorge/armenia-procurement-watch"
DEFAULT_TAG = "data-v1"
DEFAULT_OUT = "site/data/release.json"


def published(repo: str, tag: str, timeout: float = 15.0) -> bool | None:
    """True = release exists, False = GitHub says 404, None = could not tell (network, rate limit, server error)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "armenia-procurement-watch (release check)"})
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def write(out: str | Path, tag: str, answer: bool | None) -> dict:
    out = Path(out)
    previous = None
    if out.exists():
        try:
            previous = json.loads(out.read_text(encoding="utf-8")).get("published")
        except (OSError, ValueError):
            previous = None
    value = answer if answer is not None else bool(previous)
    doc = {"tag": tag, "published": value, "checked_on": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "answered": answer is not None}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if len(a) > 3:
        print(__doc__)
        return 2
    repo, tag, out = (a + [DEFAULT_REPO, DEFAULT_TAG, DEFAULT_OUT][len(a):])[:3]
    doc = write(out, tag, published(repo, tag))
    if not doc["answered"]:
        print(f"::warning::could not ask GitHub about release {tag}; keeping published={doc['published']}")
    print(f"release {tag}: published={doc['published']} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
