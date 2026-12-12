"""A blank extracted field never makes a bundle fail R5 validation (L4 smoke 2026-12-12:
Patient.name[0].text = "" failed 2 of 9 bundles)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway import fhir_mapper as fm  # noqa: E402


def test_drop_empty_removes_blank_values_at_every_depth():
    r = {"resourceType": "Patient", "name": [{"text": "", "given": []}], "gender": " ",
         "identifier": [{"value": "x", "system": ""}], "active": False, "multipleBirthInteger": 0}
    assert fm._drop_empty(r) == {"resourceType": "Patient", "identifier": [{"value": "x"}],
                                 "active": False, "multipleBirthInteger": 0}


def test_clean_patient_name_collapses_whitespace():
    assert fm._clean_patient_name("  JOHN \n DOE ") == {"text": "JOHN DOE", "family": "DOE", "given": ["JOHN"]}
