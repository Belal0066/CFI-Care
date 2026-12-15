"""Table builder: the FHIR links the agent needs are kept (dev: organism by specimen/test; distinct medications)."""
import json

from src.fhirdb.tables import row_for
from src.ingestion.record_text import build_context

SUBJ = {"reference": "Patient/pat-aaaa"}


def _extra(row):
    return json.loads(row[-1]) if row[-1] else {}


def test_organism_keeps_its_test_and_susceptibility_its_organism():
    ctx = build_context([])
    org = {"resourceType": "Observation", "id": "o1", "subject": SUBJ, "code": {"coding": [{"display": "E. COLI"}]},
           "derivedFrom": [{"reference": "Observation/t1"}], "effectiveDateTime": "2180-06-26T18:30:00-04:00"}
    sus = {"resourceType": "Observation", "id": "s1", "subject": SUBJ, "code": {"coding": [{"display": "AMPICILLIN"}]},
           "derivedFrom": [{"reference": "Observation/o1"}], "effectiveDateTime": "2180-06-27T10:00:00-04:00"}
    assert _extra(row_for(org, "micro_org", ctx))["derived_from"] == "t1"
    assert _extra(row_for(sus, "micro_susc", ctx))["derived_from"] == "o1"


def test_medication_request_keeps_its_medication_resource():
    ctx = build_context([])
    mr = {"resourceType": "MedicationRequest", "id": "r1", "subject": SUBJ, "authoredOn": "2150-01-01T10:00:00-05:00",
          "medicationReference": {"reference": "Medication/med-9"}}
    assert _extra(row_for(mr, "med_request", ctx))["med_ref"] == "med-9"


def test_rows_without_links_are_unchanged():                  # guard
    ctx = build_context([])
    lab = {"resourceType": "Observation", "id": "l1", "subject": SUBJ, "code": {"coding": [{"display": "Potassium"}]},
           "valueQuantity": {"value": 4.1, "unit": "mEq/L"}, "effectiveDateTime": "2150-01-01T10:00:00-05:00"}
    assert "derived_from" not in _extra(row_for(lab, "lab", ctx))
