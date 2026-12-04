"""Thresholds of the red flags. Defaults live here; ``config/flags.json`` overrides them (same keys).

Methodology and the meaning of every number: ``docs/flags.md``. Changing a threshold changes the flag, so
the summary prints the thresholds it was computed with.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

DEFAULTS: dict = {
    "min_lots_for_buyer_ranking": 20,
    "implausible_bid": {"ratio": 10.0},
    "repeat_winner": {"min_share": 0.5, "min_won_lots": 20, "min_tenders": 3},
    "co_bidding": {"min_joint_tenders": 8, "min_conditional_share": 0.7, "min_lift": 3.0, "min_distinct_buyers": 2},
    "low_price_drop": {"max_drop_pct": 1.0, "min_valid_bids": 3},
    "single_bid_no_drop": {"max_drop_pct": 1.0},
    # days between publish_time and bid_end_time. floor_days: below it the window is shorter than the practical minimum (data anomaly).
    "short_submission": {"min_days": 7.5, "floor_days": 6.99, "buyer_min_tenders": 10, "buyer_min_share": 0.5},
    # local profile of firms that place implausible bids (apw.implausible_profile): a firm counts as a "serial" implausible bidder from serial_min_tenders tenders;
    # pairs (implausible bidder, winner) are listed from min_firm_tenders tenders with an implausible bid and min_joint_tenders tenders together
    "implausible_profile": {"min_firm_tenders": 5, "serial_min_tenders": 10, "min_joint_tenders": 10, "top_n": 25},
    # totals shown by the site itself (as given by the project author on 2026-12-03); the quality report compares our counts with them
    "site_totals": {"tenders": 31739, "lots": 370239},
}

DEFAULT_PATH = Path("config/flags.json")


def _merge(base: dict, override: dict, path: str = "") -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k not in base:
            raise ValueError(f"unknown threshold {path}{k}")
        if isinstance(base[k], dict):
            if not isinstance(v, dict):
                raise ValueError(f"{path}{k} must be an object")
            out[k] = _merge(base[k], v, f"{path}{k}.")
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise ValueError(f"{path}{k} must be a non-negative number, got {v!r}")
            out[k] = v
    return out


# Keys of earlier versions (junk_bid, junk_profile) are still accepted in a config file and mapped to the new names.
LEGACY_KEYS = {"junk_bid": "implausible_bid", "junk_profile": "implausible_profile"}


def _upgrade_legacy(override: dict) -> dict:
    out = dict(override)
    for old, new in LEGACY_KEYS.items():
        if old in out:
            if new in out:
                raise ValueError(f"both {old} (old name) and {new} are set; keep {new} only")
            out[new] = out.pop(old)
    return out


def load_config(path: str | Path | None = DEFAULT_PATH) -> dict:
    """Defaults, overridden by the JSON file when it exists. Unknown keys and bad values raise ValueError."""
    if path is None or not Path(path).exists():
        return copy.deepcopy(DEFAULTS)
    return _merge(DEFAULTS, _upgrade_legacy(json.loads(Path(path).read_text(encoding="utf-8"))))
