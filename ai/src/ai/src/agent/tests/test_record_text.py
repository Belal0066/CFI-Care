"""Unit tests for the rag-v2 record sentences (src/ingestion/record_text.py), on hand-made FHIR R4
resources shaped like the MIMIC-IV FHIR profiles. The real check is on dev-patient data."""
import re

from src.ingestion.record_text import Context, build_context, render

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def clean(text: str) -> bool:
    return "http" not in text and not UUID.search(text) and "None" not in text


def test_lab_observation_with_range_and_flag():
    r = {"resourceType": "Observation", "id": "0d20a530-3a13-5744-8375-7b6481e87bf4",
         "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}],
         "code": {"coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}]},
         "valueQuantity": {"value": 10.2, "unit": "g/dL"},
         "interpretation": [{"coding": [{"code": "L", "display": "low"}]}],
         "referenceRange": [{"low": {"value": 12.0, "unit": "g/dL"}, "high": {"value": 16.0, "unit": "g/dL"}}],
         "effectiveDateTime": "2150-03-01T08:15:00-05:00",
         "subject": {"reference": "Patient/28dcf33b-0c52-587f-83ad-2a3270976719"}}
    out = render(r)
    assert out.text == "Lab: Hemoglobin, 10.2 g/dL (low; reference 12 g/dL-16 g/dL), 2150-03-01 08:15."
    assert clean(out.text)
    assert out.fields["code"] == "718-7" and out.fields["resource_type"] == "Observation"
    assert out.fields["date"] == "2150-03-01T08:15:00-05:00"


def test_vital_sign_components():
    r = {"resourceType": "Observation", "id": "x",
         "category": [{"coding": [{"code": "vital-signs"}]}],
         "code": {"coding": [{"display": "Blood pressure panel"}]},
         "component": [{"code": {"coding": [{"display": "Systolic"}]}, "valueQuantity": {"value": 120, "unit": "mmHg"}},
                       {"code": {"coding": [{"display": "Diastolic"}]}, "valueQuantity": {"value": 80.0, "unit": "mmHg"}}],
         "effectiveDateTime": "2150-03-01T09:00:00"}
    assert render(r).text == "Vital sign: Blood pressure panel, Systolic 120 mmHg; Diastolic 80 mmHg, 2150-03-01 09:00."


def test_medication_request_by_reference_uses_context_name():
    ctx = build_context([{"resourceType": "Medication", "id": "m1", "code": {"coding": [{"display": "Lisinopril"}]}}])
    r = {"resourceType": "MedicationRequest", "id": "x", "status": "completed",
         "medicationReference": {"reference": "Medication/m1"},
         "dosageInstruction": [{"route": {"coding": [{"display": "PO"}]},
                                "doseAndRate": [{"doseQuantity": {"value": 10, "unit": "mg"}}],
                                "timing": {"code": {"coding": [{"code": "DAILY"}]}}}],
         "dispenseRequest": {"validityPeriod": {"start": "2150-03-01T10:00:00", "end": "2150-03-05T10:00:00"}}}
    out = render(r, ctx)
    assert out.text == "Medication order: Lisinopril, 10 mg, PO, DAILY, from 2150-03-01 10:00 to 2150-03-05 10:00, status completed."
    assert out.fields["code_display"] == "Lisinopril"


def test_condition_dated_from_its_encounter():
    ctx = Context(encounters={"e1": ("2150-03-01T08:00:00", "2150-03-05T12:00:00", "IMP")})
    r = {"resourceType": "Condition", "id": "x",
         "category": [{"coding": [{"code": "encounter-diagnosis", "display": "Encounter Diagnosis"}]}],
         "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10", "code": "I10", "display": "Essential (primary) hypertension"}]},
         "encounter": {"reference": "Encounter/e1"}}
    out = render(r, ctx)
    assert out.text == ("Diagnosis: Essential (primary) hypertension (ICD-10 I10), encounter diagnosis, "
                        "during the stay 2150-03-01 08:00 to 2150-03-05 12:00.")
    assert out.fields["date"] == "2150-03-01T08:00:00"


def test_encounter_with_locations_and_disposition():
    ctx = build_context([{"resourceType": "Location", "id": "l1", "name": "Medical Intensive Care Unit (MICU)"}])
    r = {"resourceType": "Encounter", "id": "x", "class": {"code": "IMP", "display": "inpatient encounter"},
         "period": {"start": "2150-03-01T08:00:00", "end": "2150-03-05T12:00:00"},
         "hospitalization": {"admitSource": {"coding": [{"display": "EMERGENCY ROOM"}]},
                             "dischargeDisposition": {"coding": [{"display": "HOME"}]}},
         "location": [{"location": {"reference": "Location/l1"}}]}
    assert render(r, ctx).text == ("Hospital encounter: inpatient encounter, 2150-03-01 08:00 to 2150-03-05 12:00, "
                                   "admitted from emergency room, discharged to home, units Medical Intensive Care Unit (MICU).")


def test_unknown_type_falls_back_and_never_leaks_ids():
    r = {"resourceType": "ImagingStudy", "id": "0d20a530-3a13-5744-8375-7b6481e87bf4",
         "subject": {"reference": "Patient/28dcf33b-0c52-587f-83ad-2a3270976719"}}
    out = render(r)
    assert out.text == "ImagingStudy: unnamed."
    assert clean(out.text)


def test_patient_demographics():
    r = {"resourceType": "Patient", "id": "x", "gender": "female", "birthDate": "2090-01-01",
         "maritalStatus": {"coding": [{"code": "M", "display": "Married"}]},
         "extension": [{"url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-race",
                        "extension": [{"url": "text", "valueString": "White"}]}]}
    assert render(r).text == "Patient: female, born 2090-01-01, marital status married, White."


MED = "http://mimic.mit.edu/fhir/mimic/CodeSystem/"


def _mimic_ctx():
    return build_context([
        {"resourceType": "Medication", "id": "m1", "code": {"coding": [{"code": "51079030020", "system": MED + "mimic-medication-ndc"}]},
         "identifier": [{"value": "51079030020", "system": MED + "mimic-medication-ndc"},
                        {"value": "CATA2", "system": MED + "mimic-medication-formulary-drug-cd"},
                        {"value": "CloniDINE", "system": MED + "mimic-medication-name"}]},
        {"resourceType": "Medication", "id": "m2", "identifier": [{"value": "NS", "system": MED + "mimic-medication-name"}]},
        {"resourceType": "Medication", "id": "mix", "ingredient": [{"itemReference": {"reference": "Medication/m1"}},
                                                                    {"itemReference": {"reference": "Medication/m2"}}]},
        {"resourceType": "MedicationRequest", "id": "rq", "authoredOn": "2180-08-06T08:06:12-04:00",
         "medicationReference": {"reference": "Medication/m1"}},
    ])


def test_mimic_medication_names_from_identifiers_formulary_and_mixes():
    ctx = _mimic_ctx()
    assert render({"resourceType": "MedicationRequest", "id": "x", "medicationReference": {"reference": "Medication/m1"}}, ctx).text \
        .startswith("Medication order: CloniDINE")
    adm = {"resourceType": "MedicationAdministration", "id": "x", "effectiveDateTime": "2180-08-06T18:17:00-04:00",
           "medicationCodeableConcept": {"coding": [{"code": "CATA2", "system": MED + "mimic-medication-formulary-drug-cd"}]},
           "dosage": {"dose": {"value": 25, "unit": "g"}, "text": "1"}}
    assert render(adm, ctx).text == "Medication given: CloniDINE, 25 g, 2180-08-06 18:17."
    assert ctx.medications["mix"] == "CloniDINE + NS"


def test_unknown_formulary_code_falls_back_to_the_order_then_the_code():
    ctx = _mimic_ctx()
    adm = {"resourceType": "MedicationAdministration", "id": "x", "request": {"reference": "MedicationRequest/rq"},
           "medicationCodeableConcept": {"coding": [{"code": "ZZZ9", "system": MED + "mimic-medication-formulary-drug-cd"}]}}
    assert render(adm, ctx).text == "Medication given: CloniDINE."
    adm.pop("request")
    assert render(adm, ctx).text == "Medication given: ZZZ9."


def test_dispense_dated_from_its_order():
    ctx = _mimic_ctx()
    d = {"resourceType": "MedicationDispense", "id": "x", "authorizingPrescription": [{"reference": "MedicationRequest/rq"}],
         "medicationCodeableConcept": {"coding": [{"code": "Calcium Gluconate", "system": MED + "mimic-medication-name"}]}}
    out = render(d, ctx)
    assert out.text == "Medication dispensed: Calcium Gluconate, 2180-08-06 08:06."
    assert out.fields["date"] == "2180-08-06T08:06:12-04:00"


def test_marital_status_code_only_and_mimic_icd_system():
    p = {"resourceType": "Patient", "id": "x", "gender": "male",
         "maritalStatus": {"coding": [{"code": "W", "system": "http://terminology.hl7.org/CodeSystem/v3-MaritalStatus"}]}}
    assert render(p).text == "Patient: male, marital status widowed."
    c = {"resourceType": "Condition", "id": "x",
         "code": {"coding": [{"code": "4019", "system": MED + "mimic-diagnosis-icd9", "display": "Unspecified essential hypertension"}]}}
    assert render(c).text == "Diagnosis: Unspecified essential hypertension (ICD-9 4019)."
