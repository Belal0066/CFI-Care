"""
Fix 1.2: the router separates "needs the patient record?" from "needs
external evidence?", and the detector for the second is explicit.

routing_set_v1.jsonl holds 116 queries written independently of the 50
clinical-eval-v1 questions (none is copied or paraphrased from them).
Labels: record | external | both | visualization. Splits:
  dev    60  written first, used while building the detector
  test   32  written with dev, before the detector was frozen (not truly blind)
  blind  24  written after the first detector was frozen and scored once at
             75% (18/24); the cues it exposed were then added, so it is now
             in-sample too. Accuracy on new questions is therefore expected to
             be below the numbers asserted here. Legacy router on the same
             116: 44.0% (it never reaches MedMCP without needs_drug_check).
"""
import json
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage

from src.agent.graph.nodes import classify_intent
from src.agent.graph.workflow import route_intent
from src.retrieval.query_understanding import (
    ExternalEvidenceDetector,
    IntentClassifier,
    QueryIntent,
    references_patient_record,
)

SET = Path(__file__).with_name("routing_set_v1.jsonl")
ROWS = [json.loads(line) for line in SET.read_text().splitlines()]


def route_of(query: str) -> str:
    """The route the graph takes in auto mode, as one of the four labels."""
    state = {"messages": [HumanMessage(content=query)], "mode": "auto"}
    state.update(classify_intent(state))
    node = route_intent(state)
    if node == "visualize":
        return "visualization"
    if node == "mcp_search":
        return "external"
    return "both" if state.get("needs_external_evidence") else "record"


def accuracy(rows):
    return sum(route_of(r["query"]) == r["route"] for r in rows) / len(rows)


def test_set_is_large_and_balanced_enough():
    assert len(ROWS) >= 60 and {r['split'] for r in ROWS} == {'dev', 'test', 'blind'}
    assert {r["route"] for r in ROWS} == {"record", "external", "both", "visualization"}


def test_set_does_not_reuse_eval_questions():
    eval_file = Path(__file__).resolve().parents[3] / "eval" / "data" / "clinical-eval-v1.jsonl"
    if not eval_file.exists():
        pytest.skip("eval question set not present")
    eval_q = {json.loads(l)["question"].strip().lower() for l in eval_file.read_text().splitlines()}
    assert not [r["query"] for r in ROWS if r["query"].strip().lower() in eval_q]


@pytest.mark.parametrize("split,floor", [("dev", 0.95), ("test", 0.90), ("blind", 0.90)])
def test_split_accuracy(split, floor):
    assert accuracy([r for r in ROWS if r["split"] == split]) >= floor


@pytest.mark.parametrize("label", ["record", "external", "both", "visualization"])
def test_each_route_is_reachable(label):
    rows = [r for r in ROWS if r["route"] == label]
    assert sum(route_of(r["query"]) == label for r in rows) / len(rows) >= 0.75


# ---------------------------------------------------------------- detector

@pytest.mark.parametrize("q", [
    "What does the FDA label say about warfarin?",
    "Which drugs interact with lithium?",
    "What is the half-life of vancomycin?",
    "Is there evidence that statins reduce mortality?",
    "What do the guidelines recommend for hypertension?",
    "Any published trials on this?",
    "What is the mechanism of action of metformin?",
    "Is it safe to take naproxen with warfarin?",
])
def test_detector_flags_external_evidence(q):
    assert ExternalEvidenceDetector.detect(q), q


@pytest.mark.parametrize("q", [
    "What medications is the patient on?",
    "Were any imaging studies ordered?",
    "What was the creatinine on admission?",
    "Why was the lisinopril stopped?",
    "Summarize the case.",
])
def test_detector_ignores_record_questions(q):
    assert not ExternalEvidenceDetector.detect(q), q


def test_references_patient_record():
    assert references_patient_record("What is his latest weight?")
    assert references_patient_record("Does the chart mention allergies?")
    assert not references_patient_record("What is the half-life of vancomycin?")
    assert not references_patient_record("Are there trials of statins in elderly patients?")


# ---------------------------------------------------------------- intent bugs

@pytest.mark.parametrize("q", [
    "account for all variations in letter case and whitespace",
    "Is the search case sensitive?",
    "convert to upper case",
])
def test_letter_case_is_not_a_summary(q):
    assert IntentClassifier.classify(q)[0] != QueryIntent.SUMMARY


@pytest.mark.parametrize("q", ["Summarize this case.", "Give me the case summary", "Overview of the patient's case"])
def test_clinical_case_is_still_a_summary(q):
    assert IntentClassifier.classify(q)[0] == QueryIntent.SUMMARY


def test_routing_has_no_confidence_gate():
    # A confident-looking intent must not matter: external evidence decides.
    s = {"mode": "auto", "intent": "diagnosis", "intent_confidence": 0.0, "evidence_route": "external"}
    assert route_intent(s) == "mcp_search"
    s = {"mode": "auto", "intent": "unknown", "intent_confidence": 1.0, "evidence_route": "record"}
    assert route_intent(s) == "rag_retrieve"
    s = {"mode": "auto", "intent": "unknown", "intent_confidence": 0.0}
    assert route_intent(s) == "rag_retrieve"
