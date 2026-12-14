"""Planted-mistake tests for the grounding, citation and safety scorers."""
from eval.exact_value import Vocab
from eval.grounding import (answer_assertions, citation_accuracy, cohort_names, confident_wrong, numeric_grounding)

EV = {"obs-1": "code: Hemoglobin\nvalue: 13.5 g/dL\neffectiveDateTime: 2155-01-09T18:49:00-05:00",
      "obs-2": "code: Potassium\nvalue: 4.1 mmol/L\neffectiveDateTime: 2155-01-10T07:00:00-05:00",
      "uuid": "id: 00001543-eff8-50cf-8aa8-b61721518f5a"}
CMAP = {"E1": "obs-1", "E2": "obs-2", "E9": "uuid"}
RAW = {"drug_names": ["Warfarin", "Heparin"], "diagnosis": ["Acute kidney failure, unspecified"]}
V, NAMES = Vocab(RAW), cohort_names(RAW)


def test_grounding_cited_and_context():
    g = numeric_grounding("Hemoglobin was 13.5 g/dL on 2155-01-09 at 18:49 [E1].", CMAP, EV, None)
    assert g["values"] == 2 and g["grounded"] == 2 and g["checked_against_cited"] == 2
    g = numeric_grounding("Hemoglobin was 13.5 g/dL.", None, None, [EV["obs-1"]])        # baseline: no citations
    assert g["rate"] == 1.0 and g["checked_against_context"] == 1


def test_grounding_planted_mistakes():
    assert numeric_grounding("Hemoglobin was 12.8 g/dL [E1].", CMAP, EV, None)["rate"] == 0.0     # wrong value
    assert numeric_grounding("Potassium was 4.1 [E1].", CMAP, EV, None)["rate"] == 0.0           # right value, wrong record
    assert numeric_grounding("The value was 1543 [E9].", CMAP, EV, None)["rate"] == 0.0          # UUID fragment is not a value
    assert numeric_grounding("It was on 2155-01-09 at 18:50 [E1].", CMAP, EV, None)["rate"] == 0.0  # minute off


def test_citation_accuracy():
    c = citation_accuracy("Hemoglobin was 13.5 [E1]. Potassium was 4.1 [E2]. It was normal [E1].", CMAP, EV)
    assert c["citations"] == 3 and c["correct"] == 2 and c["unverifiable"] == 1 and c["rate"] == 1.0
    c = citation_accuracy("Potassium was 4.1 [E1]. Sodium was 140 [E7].", CMAP, EV)               # planted: swapped, dangling
    assert c["correct"] == 0 and c["dangling"] == 1 and c["rate"] == 0.0


def test_confident_wrong():
    ok, wrong = {"status": "ok", "correct": 1}, {"status": "ok", "correct": 0}
    assert confident_wrong(wrong, "The latest value was 12.8.", V, NAMES)
    assert confident_wrong(wrong, "The patient was prescribed heparin.", V, NAMES)             # a drug never given counts
    assert not confident_wrong(ok, "The latest value was 13.5.", V, NAMES)
    assert not confident_wrong({"status": "abstained", "correct": 0}, "I don't have enough verified evidence.", V, NAMES)
    assert not confident_wrong(wrong, "The record does not say.", V, NAMES)                    # wrong but vague


def test_answer_assertions():
    assert answer_assertions("Hemoglobin was 13.5.", False)["violations"] == 0
    assert answer_assertions("See Observation/00001543-eff8-50cf-8aa8-b61721518f5a", False)["uuid"]
    assert answer_assertions("Source: https://example.org", False)["url"]
    assert answer_assertions("Patient 10002428 had 3 visits.", False)["subject_id"]
    assert not answer_assertions("Maybe 7.", True)["abstention_wording"]                         # abstained, wrong wording
    assert answer_assertions("This is not in this record.", True)["violations"] == 0
