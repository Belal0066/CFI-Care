"""Router: first-person record questions are record questions (dev: a procedure count containing "with guidance"
went to literature search)."""
from src.retrieval.query_understanding import QueryIntent, decide_evidence_route


def test_first_person_record_question_is_not_external():
    q = "What is the total number of Central venous catheter placement with guidance procedures I've had until 2 years ago?"
    assert decide_evidence_route(q, QueryIntent.SUMMARY)[0] in ("record", "both")


def test_pure_guideline_question_stays_external():                     # guard
    assert decide_evidence_route("What do current guidelines recommend for statin therapy?", QueryIntent.SUMMARY)[0] == "external"
