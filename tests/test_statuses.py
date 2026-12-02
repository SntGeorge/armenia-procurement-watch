from __future__ import annotations

from apw.statuses import STATUS_GROUPS, is_competed, is_final, status_group


def test_every_status_seen_in_the_pilot_is_grouped():
    seen = {"Failed", "Finished", "Canceled", "Award", "Changed", "Accept correction rating",
            "Before accept correction", "Accept rating", "Published", "Նոր", "End bid"}
    assert seen <= set(STATUS_GROUPS)


def test_unknown_status_is_never_final_so_it_gets_rechecked():
    assert status_group("Something new") == "unknown" and not is_final("Something new") and not is_competed("Something new")
    assert not is_final(None) and status_group(None) == "unknown"


def test_groups():
    assert status_group("Published") == "pre_auction" and not is_final("Published")
    assert is_competed("Award") and is_competed("Accept rating") and not is_competed("Failed")
    assert is_final("Finished") and is_final("Changed") and not is_final("Accept rating")
