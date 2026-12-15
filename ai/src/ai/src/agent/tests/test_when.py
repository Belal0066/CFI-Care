"""Time phrases -> windows. Expected values are the benchmark's own bounds on DEV items (2026-12-15), day precision."""
import pytest

from src.agent.when import window_for

P = "Reference date (for relative-time interpretation): {}.\n"


@pytest.mark.parametrize("ref,q,want", [
    ("2160-07-16", "since 05/11/2155", {"from": "2155-11-05"}),             # D/M/Y is day/month/year
    ("2110-12-10", "until 06/12/2110", {"to": "2110-12-06"}),
    ("2111-11-15", "in 11/2111", {"from": "2111-11-01", "to": "2111-11-30"}),
    ("2160-07-16", "since 04/2156", {"from": "2156-04-01"}),
    ("2160-07-16", "until 05/2159", {"to": "2159-05-31"}),
    ("2201-08-14", "in 2195", {"from": "2195-01-01", "to": "2195-12-31"}),
    ("2130-11-02", "since 2130", {"from": "2130-01-01"}),
    ("2136-09-24", "until 2136", {"to": "2136-12-31"}),
    ("2160-07-16", "since 310 days ago", {"from": "2159-09-10"}),
    ("2160-07-16", "until 675 days ago", {"to": "2158-09-10"}),
    ("2160-07-16", "since yesterday", {"from": "2160-07-15"}),
    ("2201-08-14", "until yesterday", {"to": "2201-08-13"}),
    ("2130-11-02", "since 26 months ago", {"from": "2128-09-01"}),
    ("2160-07-16", "until 19 months ago", {"to": "2158-12-31"}),
    ("2130-11-02", "until 26 months ago", {"to": "2128-09-30"}),
    ("2160-07-16", "since 10 years ago", {"from": "2150-01-01"}),
    ("2160-07-16", "until 2 years ago", {"to": "2158-12-31"}),
    ("2160-07-16", "since last month", {"from": "2160-06-01"}),
    ("2160-07-16", "until last month", {"to": "2160-06-30"}),
    ("2147-03-26", "last month", {"from": "2147-02-01", "to": "2147-02-28"}),
    ("2111-11-15", "this month", {"from": "2111-11-01", "to": "2111-11-30"}),
    ("2201-08-14", "this year", {"from": "2201-01-01", "to": "2201-12-31"}),
    ("2111-11-15", "since last year", {"from": "2110-01-01"}),
    ("2201-08-14", "until last year", {"to": "2200-12-31"}),
    ("2136-09-24", "last year", {"from": "2135-01-01", "to": "2135-12-31"}),
    ("2160-01-10", "since 1 month ago", {"from": "2159-12-01"}),             # crosses a year boundary
    ("2160-07-16", "before 2155", {"to": "2154-12-31"}),
    ("2160-07-16", "after 03/2155", {"from": "2155-04-01"}),
    ("2160-07-16", "between 01/2150 and 2151", {"from": "2150-01-01", "to": "2151-12-31"}),
])
def test_phrase(ref, q, want):
    assert window_for(P.format(ref) + f"What was the last potassium {q}?") == want


def test_no_phrase_and_the_word_last_alone():
    q = P.format("2160-07-16")
    assert window_for(q + "What was the last potassium value?") is None
    assert window_for(q + "When was the last time the patient got heparin?") is None
    assert window_for("What was the last potassium since 2150?") is None          # no reference date: no guess


def test_impossible_date_is_not_guessed():
    assert window_for(P.format("2160-07-16") + "since 31/02/2150?") is None
