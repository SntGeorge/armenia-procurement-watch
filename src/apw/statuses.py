"""Grouping of the site's tender statuses.

The site (and the procurement regulation) gives NO definition of these labels. The grouping
below is OUR HYPOTHESIS, built from the order of the status legend on eauction.armeps.am and
from the pilot data (see docs/statuses.md for the evidence). Review it before relying on it.
"""
from __future__ import annotations

# status -> (group, is_final)
# is_final=False means the tender can still change, so the incremental update re-checks it.
STATUS_GROUPS: dict[str, tuple[str, bool]] = {
    "Նոր": ("pre_auction", False),  # Armenian for "New"; seen once, no times filled in
    "Published": ("pre_auction", False),
    "End bid": ("pre_auction", False),  # bidding closed, live auction not held yet; lots listed, no bids shown
    "Live": ("evaluation", False),  # in the site legend, not seen in the pilot
    "Accept rating": ("evaluation", False),
    "Before accept correction": ("evaluation", False),
    "Accept correction rating": ("evaluation", False),
    "Award": ("awarded", True),  # has a non-rejected bid in every pilot tender; may stay Award for years
    "Finished": ("awarded", True),
    "Failed": ("failed", True),
    "Canceled": ("canceled", True),
    "Changed": ("superseded", True),  # replaced by a later tender with the same code
}

# groups where at least one valid bid is expected: used for competition metrics
COMPETED_GROUPS = {"evaluation", "awarded"}


def status_group(status: str | None) -> str:
    """Group name, or ``unknown`` for a status we have not seen (never raises)."""
    if status is None:
        return "unknown"
    return STATUS_GROUPS.get(status.strip(), ("unknown", False))[0]


def is_final(status: str | None) -> bool:
    """False for unknown statuses on purpose: unknown things are re-checked, not trusted."""
    if status is None:
        return False
    return STATUS_GROUPS.get(status.strip(), ("unknown", False))[1]


def is_competed(status: str | None) -> bool:
    return status_group(status) in COMPETED_GROUPS
