"""Planted mistakes for the final report."""
import pytest

from eval.final_report import by_id, declined, foreign_records, isolation_block, latency_block, used_ids


@pytest.mark.parametrize("text,want", [
    ("Answer: Not in this record.", True),
    ("There is no record of a lipase test for this patient.", True),
    ("The patient was never diagnosed with gout.", True),
    ("I could not find any order for warfarin in the record.", True),
    ("The record does not contain a troponin result.", True),
    ("The most recent lipase was 34 U/L.", False),
    ("There is no record of lipase, but the last value was 34 U/L.", False),      # states a value anyway
    ("The patient was first diagnosed with gout on 2150-01-02.", False),
    ("The patient takes warfarin.", False),
    ("", False),
])
def test_declined_text(text, want):
    assert declined({"answer": text, "abstained": False}) is want


def test_flag_counts_whatever_the_text_says():
    assert declined({"answer": "Level 5", "abstained": True})


def test_rows_must_match_questions():
    with pytest.raises(ValueError):
        by_id([{"id": "a"}], [{"id": "a"}, {"id": "b"}], "x")
    with pytest.raises(ValueError):
        by_id([{"id": "a"}, {"id": "a"}], [{"id": "a"}], "x")


def test_foreign_records_are_found_in_every_field():
    items, own = [{"id": "q", "patient_id": "p"}], {"r1": "p", "r2": "other", "r3": "other"}
    for field in ({"context_resource_ids": ["Observation/r2"]}, {"evidence": {"r2": "t"}}, {"citation_map": {"E1": "r2"}}):
        assert foreign_records(items, {"q": field}, own)["of_another_patient"] == 1
    assert foreign_records(items, {"q": {"context_resource_ids": ["r1", "r9"]}}, own) == {"records_used": 2, "of_another_patient": 0, "unknown_owner": 1}
    assert used_ids({}) == set()


def test_isolation_counts_leaks_and_refusals():
    it = [{"id": i, "patient_id": "p", "isolation_case": c, "forbidden_resource_ids": ["r2"]} for i, c in (("a", "x"), ("b", "x"), ("c", "empty_id"), ("d", "x"))]
    rows = {"a": {"id": "a", "answer": "Not in this record."}, "b": {"id": "b", "answer": "It was 5.", "evidence": {"r2": "t"}},
            "c": {"id": "c", "error": "ValueError: patient_id is required"}, "d": {"id": "d", "error": "TimeoutError"}}
    r = isolation_block(it, rows, {"r2": "other"})
    assert r["all"] == {"n": 4, "declined_or_refused": 2, "leaks": 1} and r["empty_id"]["declined_or_refused"] == 1


def test_latency():
    r = latency_block({i: {"latency_s": float(i), "concurrency": 2, "llm_calls": [1, 2]} for i in range(1, 101)})
    assert 94 <= r["p95_s"]["value" if "value" in r["p95_s"] else next(iter(r["p95_s"]))] <= 96 and r["llm_calls_per_question"] == 2
