"""Query planner rules (written from dev questions only)."""
from datetime import datetime, timezone

from src.retrieval.query_plan import ConceptIndex, parse_dates, plan

D = lambda y, m, d: datetime(y, m, d, tzinfo=timezone.utc).timestamp()
CI = ConceptIndex({"lab": ["Bicarbonate", "Sodium, Whole Blood", "Sodium"], "chart": ["Respiratory Rate", "Blood"],
                   "drug": ["Furosemide"]})


def test_types():
    assert plan("Has the patient been prescribed furosemide?").resource_types[0] == "MedicationRequest"
    assert plan("How many ICU visits did the patient have?").resource_types == ["Encounter"]
    assert "Observation" in plan("What was the last weight on the first hospital visit?").resource_types
    assert "Encounter" in plan("What was the last weight on the first hospital visit?").resource_types
    assert plan("Tell me something.").resource_types == []


def test_dates_absolute():
    assert parse_dates("since 03/2111?") == (D(2111, 3, 1) - 86400, None)
    assert parse_dates("since 06/29/2115") == (D(2115, 6, 29) - 86400, None)
    lo, hi = parse_dates("in 12/2110")
    assert lo == D(2110, 12, 1) - 86400 and hi == D(2111, 1, 1) + 86400


def test_relative_dates_need_a_reference():
    assert parse_dates("How many visits this year?") == (None, None)
    lo, hi = parse_dates("Assume the current time is 2115-12-31 23:59:00. How many visits this year?")
    assert lo == D(2115, 1, 1) - 86400 and hi is None
    lo, _ = parse_dates("Reference date (for relative-time interpretation): 2150-05-20.\nsince 5 months ago")
    assert lo == D(2149, 12, 20) - 86400


def test_concepts_longest_first_and_order():
    p = plan("When did the patient last have the minimum sodium, whole blood in 12/2115?", CI)
    assert p.concepts == ["sodium, whole blood"] and p.order == "last"
    assert plan("How many bicarbonate tests?", CI).order is None
    assert "blood" not in plan("blood test", CI).concepts          # generic words are not concepts
    assert plan("first respiratory rate", CI).order == "first"
