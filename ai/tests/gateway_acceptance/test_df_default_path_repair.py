"""Regression tests for DF P0-1: the default (LLM-direct) path repair pass.

_fix_r5_common_errors used to delete `code` and `period` from the root of EVERY
resource, which erased the clinical code of every Observation, Condition,
AllergyIntolerance, Procedure and DiagnosticReport.
"""
from __future__ import annotations

import json

from gateway.adapters.mapper import MapperAdapter


def _bundle() -> dict:
    return {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [
            {"fullUrl": "urn:uuid:p1", "resource": {"resourceType": "Patient", "id": "p1", "name": [{"text": "A B"}]}},
            {"resource": {
                "resourceType": "Observation", "id": "o1", "status": "final",
                "code": {"coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}], "text": "Hemoglobin"},
                "subject": {"reference": "Patient/p1"},
                "valueQuantity": {"value": 13.5, "unit": "g/dL"},
            }},
            {"resource": {
                "resourceType": "Condition", "id": "c1", "subject": {"reference": "Patient/p1"},
                "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": "active"}]},
                "code": {"text": "Hypertension"},
            }},
            {"resource": {"resourceType": "AllergyIntolerance", "id": "a1", "patient": {"reference": "Patient/p1"},
                          "code": {"text": "Penicillin"}}},
            {"resource": {"resourceType": "Procedure", "id": "pr1", "status": "completed",
                          "subject": {"reference": "Patient/p1"}, "code": {"text": "Appendectomy"}}},
            {"resource": {"resourceType": "DiagnosticReport", "id": "d1", "status": "final",
                          "code": {"text": "CBC"}, "subject": {"reference": "Patient/p1"}}},
            {"resource": {"resourceType": "Encounter", "id": "e1", "status": "finished",
                          "period": {"start": "2024-01-02", "end": "2024-01-03"}}},
        ],
    }


def _run(bundle: dict) -> dict:
    return MapperAdapter("http://x")._extract_and_validate_fhir(json.dumps(bundle))


def _by_type(bundle: dict) -> dict:
    return {e["resource"]["resourceType"]: e["resource"] for e in bundle["entry"]}


def test_code_survives_for_every_resource_type():
    out = _by_type(_run(_bundle()))
    assert out["Observation"]["code"]["coding"][0]["code"] == "718-7"
    assert out["Observation"]["code"]["text"] == "Hemoglobin"
    assert out["Condition"]["code"]["text"] == "Hypertension"
    assert out["AllergyIntolerance"]["code"]["text"] == "Penicillin"
    assert out["Procedure"]["code"]["text"] == "Appendectomy"
    assert out["DiagnosticReport"]["code"]["text"] == "CBC"


def test_observation_is_not_replaced_by_unknown_observation():
    out = _by_type(_run(_bundle()))
    assert "Unknown observation" not in json.dumps(out["Observation"])


def test_encounter_period_survives_and_gets_timezone():
    enc = _by_type(_run(_bundle()))["Encounter"]
    assert enc["period"]["start"] == "2024-01-02T00:00:00+00:00"
    assert enc["status"] == "completed"


def test_true_orphans_are_still_removed_per_type():
    b = _bundle()
    # inline orphan properties on resources that cannot carry them
    b["entry"][0]["resource"].update({"code": "x", "period": {"start": "2024-01-01"}, "display": "d", "system": "s", "reference": "r"})
    b["entry"][1]["resource"].update({"display": "d", "system": "s", "reference": "r", "period": {"start": "2024-01-01"}})
    out = _by_type(_run(b))
    for key in ("code", "period", "display", "system", "reference"):
        assert key not in out["Patient"]
    for key in ("display", "system", "reference", "period"):
        assert key not in out["Observation"]
    assert out["Observation"]["code"]["text"] == "Hemoglobin"


def test_string_code_on_observation_becomes_text_not_lost():
    b = _bundle()
    b["entry"][1]["resource"]["code"] = "Hemoglobin"
    out = _by_type(_run(b))
    assert out["Observation"]["code"]["text"] == "Hemoglobin"
