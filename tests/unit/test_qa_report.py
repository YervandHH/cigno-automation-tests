import pytest

from utils.deliverable_qa.common import format_cost, format_duration
from utils.qa_report import BROKEN, PARTIAL, WORKS, Issue, Item, diff_issues, issues_from_items, trend, worst_status

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("seconds", "expected"), [(0, "0s"), (59.6, "1m 00s"), (65, "1m 05s"), (3600, "1h 0m 00s"), (3725, "1h 2m 05s")]
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


def test_format_cost():
    assert format_cost(1.234) == "$1.23"


def test_worst_status_and_trend():
    assert worst_status([WORKS, PARTIAL, WORKS]) == PARTIAL
    assert worst_status([WORKS, BROKEN, PARTIAL]) == BROKEN
    assert trend(BROKEN, WORKS) == "Better"
    assert trend(WORKS, PARTIAL) == "Worse"
    assert trend(None, WORKS) == "—"


def test_only_partial_and_broken_items_become_issues():
    items = [Item("A", WORKS), Item("B", PARTIAL, note="slow"), Item("C", BROKEN, severity="S1")]
    issues = issues_from_items("Journey", items)
    assert [(i.key, i.description, i.severity) for i in issues] == [
        ("Journey::B", "B: slow", "S2"),
        ("Journey::C", "C", "S1"),
    ]


def test_diff_issues_keeps_open_since_and_reads_legacy_keys():
    previous = {
        # written before keys dropped the description
        "Journey::B::old wording": {"description": "B: old", "open_since": "2026-11-01", "ticket": "CAI-1"},
        "Journey::Gone": {"description": "Gone: fixed now", "open_since": "2026-11-02"},
    }
    current = [Issue("Journey::B", "Journey", "B: new wording", "S2"), Issue("Journey::New", "Journey", "New", "S2")]
    newly_broken, still_open, fixed = diff_issues(previous, current, today="2026-12-11")
    assert [(i.key, i.open_since, i.ticket) for i in still_open] == [("Journey::B", "2026-11-01", "CAI-1")]
    assert [(i.key, i.open_since) for i in newly_broken] == [("Journey::New", "2026-12-11")]
    assert fixed == ["Gone: fixed now"]
