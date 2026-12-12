"""Tests for gateway.fhir_mapper (structured path): R5 validity, terminology,
and silent-wrong-value regressions (DF P0-2, P0-3, P0-6)."""
from __future__ import annotations

from pathlib import Path

import pytest

from gateway.fhir_mapper import (
    MappingContext,
    _normalize_date,
    _parse_numeric,
    map_to_fhir,
    ucum_code,
)
from gateway.fhir_validator import FhirValidator
from gateway.intermediate_schema import (
    AllergyItem,
    ConditionItem,
    DocumentType,
    EncounterInfo,
    IntermediateExtraction,
    MedicationItem,
    ObservationItem,
    PatientInfo,
    ProcedureItem,
)
from gateway.reference_resolver import ReferenceResolver

SCHEMA = Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR" / "Mapper" / "schemas" / "r5" / "fhir.schema.json"


def _ctx(**kw) -> MappingContext:
    base = dict(document_hash="h" * 64, source_filename="f.pdf", ocr_engine="ocr", model_version="m")
    base.update(kw)
    return MappingContext(**base)


def _bundle_for(extraction: IntermediateExtraction, ctx: MappingContext | None = None):
    ctx = ctx or _ctx()
    resources = map_to_fhir(extraction, ctx)
    pid = next(r["id"] for r in resources if r["resourceType"] == "Patient")
    resources = ReferenceResolver(pid, None).apply(resources)
    return ReferenceResolver.to_bundle(resources), resources, ctx


def _validate(bundle):
    return FhirValidator(SCHEMA).validate_bundle(bundle)


def _of(resources, rtype):
    return [r for r in resources if r["resourceType"] == rtype]


def _full_extraction(**over) -> IntermediateExtraction:
    data = dict(
        document_type=DocumentType.DISCHARGE_SUMMARY,
        patient=PatientInfo(name="Jane Roe", dob="1980-02-03", gender="F"),
        encounter=EncounterInfo(date="2024-03-04"),
        conditions=[ConditionItem(text="Hypertension", onset="2020", confidence=0.95)],
        medications=[MedicationItem(name="Metformin", dose="500 mg", route="oral", frequency="twice daily", confidence=0.95)],
        observations=[ObservationItem(name="WBC", value="4,5", unit="10^3/uL", effective_date="2024-03-04", confidence=0.95)],
        allergies=[AllergyItem(text="Penicillin", reaction="rash", severity="severe", confidence=0.95)],
        procedures=[ProcedureItem(text="Appendectomy", performed="2019-05-06", confidence=0.95)],
        document_summary="WBC < 4 & Hb > 12",
    )
    data.update(over)
    return IntermediateExtraction(**data)


# ---------------------------------------------------------------- P0-2 validity

def test_mapper_output_validates_against_repo_r5_schema():
    bundle, _, _ = _bundle_for(_full_extraction())
    result = _validate(bundle)
    assert result.ok, result.errors


def test_dose_string_is_never_emitted_dose_becomes_quantity():
    _, res, _ = _bundle_for(_full_extraction())
    med = _of(res, "MedicationRequest")[0]
    dose = med["dosageInstruction"][0]["doseAndRate"][0]
    assert "doseString" not in dose
    assert dose["doseQuantity"]["value"] == 500
    assert dose["doseQuantity"]["unit"] == "mg"
    assert dose["doseQuantity"]["system"] == "http://unitsofmeasure.org"
    assert dose["doseQuantity"]["code"] == "mg"


def test_unparseable_dose_goes_to_dosage_text():
    ext = _full_extraction(medications=[MedicationItem(name="Insulin", dose="as per sliding scale", confidence=0.9)])
    bundle, res, _ = _bundle_for(ext)
    dosage = _of(res, "MedicationRequest")[0]["dosageInstruction"][0]
    assert dosage["text"] == "as per sliding scale"
    assert "doseAndRate" not in dosage
    assert _validate(bundle).ok


def test_dose_range_becomes_dose_range():
    ext = _full_extraction(medications=[MedicationItem(name="Paracetamol", dose="1-2 tablets", confidence=0.9)])
    bundle, res, _ = _bundle_for(ext)
    rate = _of(res, "MedicationRequest")[0]["dosageInstruction"][0]["doseAndRate"][0]
    assert rate["doseRange"]["low"]["value"] == 1 and rate["doseRange"]["high"]["value"] == 2
    assert _validate(bundle).ok


def test_empty_dosage_instruction_is_omitted():
    ext = _full_extraction(medications=[MedicationItem(name="Aspirin", confidence=0.9)])
    bundle, res, _ = _bundle_for(ext)
    assert "dosageInstruction" not in _of(res, "MedicationRequest")[0]
    assert _validate(bundle).ok


def test_procedure_uses_r5_occurrence_datetime():
    _, res, _ = _bundle_for(_full_extraction())
    proc = _of(res, "Procedure")[0]
    assert "performedDateTime" not in proc
    assert proc["occurrenceDateTime"] == "2019-05-06"


def test_narrative_is_xhtml_escaped():
    bundle, res, _ = _bundle_for(_full_extraction())
    comp = _of(res, "Composition")[0]
    div = comp["section"][0]["text"]["div"]
    assert "WBC &lt; 4 &amp; Hb &gt; 12" in div
    assert "< 4" not in div
    obs_ext = _full_extraction(observations=[ObservationItem(name="a<b & c", value="1", confidence=0.9)])
    _, res2, _ = _bundle_for(obs_ext)
    assert "a&lt;b &amp; c" in _of(res2, "Observation")[0]["text"]["div"]
    assert _validate(bundle).ok


@pytest.mark.parametrize("raw,expected", [
    ("2024-01-15", "2024-01-15"),
    ("2024-01", "2024-01"),
    ("2024", "2024"),
    ("25/12/2024", "2024-12-25"),
    ("12/25/2024", "2024-12-25"),
    ("15-Jan-2024", "2024-01-15"),
    ("January 15, 2024", "2024-01-15"),
    ("2024-01-15T10:30:00+02:00", "2024-01-15T10:30:00+02:00"),
    ("2024-01-15T10:30:00", "2024-01-15"),
])
def test_normalize_date_valid_inputs(raw, expected):
    assert _normalize_date(raw) == expected


@pytest.mark.parametrize("raw", ["not a date", "2024-25-12", "2024-02-31", "31/31/2024", "yesterday"])
def test_normalize_date_invalid_is_dropped_and_flagged(raw):
    flags: list[str] = []
    assert _normalize_date(raw, flags) is None
    assert flags


@pytest.mark.parametrize("raw", ["03/04/2024", "01-02-2024"])
def test_normalize_date_ambiguous_day_month_is_flagged_not_guessed(raw):
    flags: list[str] = []
    assert _normalize_date(raw, flags) is None
    assert any("ambiguous" in f for f in flags)


def test_12_25_2024_never_produces_invalid_month():
    assert _normalize_date("12/25/2024") == "2024-12-25"
    assert not str(_normalize_date("12/25/2024")).startswith("2024-25")


def test_raw_llm_dates_are_normalised_or_dropped_in_resources():
    ext = _full_extraction(
        patient=PatientInfo(name="Jane Roe", dob="03/04/1980", gender="F"),
        conditions=[ConditionItem(text="Asthma", onset="since childhood", confidence=0.9)],
        procedures=[ProcedureItem(text="Appendectomy", performed="05.06.19", confidence=0.9)],
    )
    bundle, res, ctx = _bundle_for(ext)
    assert "birthDate" not in _of(res, "Patient")[0]
    assert "onsetDateTime" not in _of(res, "Condition")[0]
    assert "occurrenceDateTime" not in _of(res, "Procedure")[0]
    assert len(ctx.review_flags) >= 3
    assert _validate(bundle).ok


# ------------------------------------------------------------ P0-6 terminology

def test_no_fabricated_unknown_codes_anywhere():
    ext = _full_extraction(observations=[ObservationItem(name="Zorgblat index", value="3", confidence=0.9)])
    bundle, res, _ = _bundle_for(ext)

    def codings(node):
        if isinstance(node, dict):
            if "system" in node and "code" in node:
                yield node
            for v in node.values():
                yield from codings(v)
        elif isinstance(node, list):
            for v in node:
                yield from codings(v)

    fake = [c for c in codings(bundle) if str(c["code"]).lower() in {"unknown", "unspecified"}
            and "data-absent-reason" not in c["system"]]
    assert fake == []
    for rtype in ("Condition", "AllergyIntolerance", "Procedure"):
        assert "coding" not in _of(res, rtype)[0]["code"]
    assert "coding" not in _of(res, "MedicationRequest")[0]["medication"]["concept"]
    assert "coding" not in _of(res, "Observation")[0]["code"]
    assert _of(res, "Observation")[0]["code"]["text"] == "Zorgblat index"


def test_known_loinc_still_coded():
    _, res, _ = _bundle_for(_full_extraction())
    coding = _of(res, "Observation")[0]["code"]["coding"][0]
    assert (coding["system"], coding["code"]) == ("http://loinc.org", "6690-2")
    assert coding["display"].startswith("Leukocytes")


@pytest.mark.parametrize("unit,code", [
    ("mg/dl", "mg/dL"), ("mmHg", "mm[Hg]"), ("mmol/L", "mmol/L"), ("10^3/uL", "10*3/uL"),
    ("mcg", "ug"), ("%", "%"), ("°C", "Cel"), ("g/dL", "g/dL"), ("IU/L", "[IU]/L"),
])
def test_ucum_table(unit, code):
    assert ucum_code(unit) == code


@pytest.mark.parametrize("unit", ["tablets", "xyz", "", None, "mmhg bp"])
def test_ucum_unknown_unit_is_not_claimed(unit):
    assert ucum_code(unit) is None


def test_mmhg_observation_uses_ucum_code_and_unknown_unit_is_text_only():
    ext = _full_extraction(observations=[
        ObservationItem(name="Systolic", value="120", unit="mmHg", confidence=0.9),
        ObservationItem(name="Foo", value="1", unit="blorps", confidence=0.9),
    ])
    bundle, res, _ = _bundle_for(ext)
    q1, q2 = [o["valueQuantity"] for o in _of(res, "Observation")]
    assert q1["code"] == "mm[Hg]" and q1["system"] == "http://unitsofmeasure.org"
    assert q2["unit"] == "blorps" and "system" not in q2 and "code" not in q2
    assert _validate(bundle).ok


# ------------------------------------------------------------- P0-3 wrong values

@pytest.mark.parametrize("raw,expected", [
    ("4,5", 4.5), ("4.5", 4.5), ("1,234.5", 1234.5), ("1.234,5", 1234.5), ("0,75", 0.75), ("12", 12.0), (" 7 ", 7.0),
])
def test_parse_numeric_handles_decimal_comma(raw, expected):
    assert _parse_numeric(raw) == expected


@pytest.mark.parametrize("raw", ["1,234", "abc", "", None, "<5", "4,5,6"])
def test_parse_numeric_ambiguous_or_non_numeric_is_none(raw):
    assert _parse_numeric(raw) is None


def test_decimal_comma_observation_is_4_5_not_45():
    _, res, _ = _bundle_for(_full_extraction())
    assert _of(res, "Observation")[0]["valueQuantity"]["value"] == 4.5


def test_ambiguous_thousands_value_kept_as_string_and_flagged():
    ext = _full_extraction(observations=[ObservationItem(name="Platelets", value="1,234", confidence=0.9)])
    _, res, ctx = _bundle_for(ext)
    obs = _of(res, "Observation")[0]
    assert "valueQuantity" not in obs and obs["valueString"] == "1,234"
    assert any("1,234" in f for f in ctx.review_flags)


def test_allergy_criticality_not_hard_coded_low():
    ext = _full_extraction(allergies=[
        AllergyItem(text="Penicillin", reaction="anaphylaxis", severity="severe", confidence=0.9),
        AllergyItem(text="Latex", reaction="itching", severity="mild", confidence=0.9),
        AllergyItem(text="Peanuts", confidence=0.9),
    ])
    bundle, res, _ = _bundle_for(ext)
    a1, a2, a3 = _of(res, "AllergyIntolerance")
    assert a1["criticality"] == "high"
    assert a1["reaction"][0]["manifestation"][0]["concept"]["text"] == "anaphylaxis"
    assert a1["reaction"][0]["severity"] == "severe"
    assert a2["criticality"] == "low" and a2["reaction"][0]["severity"] == "mild"
    assert "criticality" not in a3 and "reaction" not in a3
    assert _validate(bundle).ok


def test_medication_status_from_extraction_or_unknown_with_flag():
    ext = _full_extraction(medications=[
        MedicationItem(name="Metformin", status="stopped", confidence=0.9),
        MedicationItem(name="Aspirin", status="active", confidence=0.9),
        MedicationItem(name="Statin", confidence=0.9),
    ])
    bundle, res, ctx = _bundle_for(ext)
    m1, m2, m3 = _of(res, "MedicationRequest")
    assert (m1["status"], m2["status"], m3["status"]) == ("stopped", "active", "unknown")
    assert any("Statin" in f for f in ctx.review_flags)
    assert _validate(bundle).ok


def test_medication_intent_is_order_only_for_prescriptions():
    rx = _full_extraction(document_type=DocumentType.PRESCRIPTION)
    _, res, _ = _bundle_for(rx)
    assert _of(res, "MedicationRequest")[0]["intent"] == "order"
    _, res2, _ = _bundle_for(_full_extraction(document_type=DocumentType.DISCHARGE_SUMMARY))
    assert _of(res2, "MedicationRequest")[0]["intent"] == "plan"


@pytest.mark.parametrize("text,assertion", [
    ("No evidence of diabetes", None),
    ("Denies chest pain", None),
    ("Diabetes", "absent"),
    ("Myocardial infarction (father)", None),
    ("Family history of breast cancer", None),
    ("Colon cancer", "family"),
])
def test_negated_and_family_findings_do_not_become_conditions(text, assertion):
    ext = _full_extraction(conditions=[
        ConditionItem(text=text, assertion=assertion, confidence=0.95),
        ConditionItem(text="Hypertension", confidence=0.95),
    ])
    _, res, ctx = _bundle_for(ext)
    conds = _of(res, "Condition")
    assert [c["code"]["text"] for c in conds] == ["Hypertension"]
    assert any("not mapped" in w for w in ctx.warnings)


def test_possible_condition_is_provisional_not_confirmed():
    ext = _full_extraction(conditions=[ConditionItem(text="Pneumonia", assertion="possible", confidence=0.9)])
    bundle, res, _ = _bundle_for(ext)
    cond = _of(res, "Condition")[0]
    assert cond["verificationStatus"]["coding"][0]["code"] == "provisional"
    assert _validate(bundle).ok


def test_no_known_drug_allergies_is_not_an_allergy():
    ext = _full_extraction(allergies=[AllergyItem(text="No known drug allergies", confidence=0.9)])
    _, res, ctx = _bundle_for(ext)
    assert _of(res, "AllergyIntolerance") == []
    assert any("not mapped" in w for w in ctx.warnings)


def test_unmapped_interpretation_is_text_only_not_first_two_letters():
    ext = _full_extraction(observations=[
        ObservationItem(name="HIV", value="1", interpretation="Positive", confidence=0.9),
        ObservationItem(name="WBC", value="12", interpretation="high", confidence=0.9),
    ])
    bundle, res, _ = _bundle_for(ext)
    o1, o2 = _of(res, "Observation")
    assert o1["interpretation"] == [{"text": "Positive"}]
    assert o2["interpretation"][0]["coding"][0]["code"] == "H"
    assert _validate(bundle).ok


def test_composition_author_is_pipeline_not_overwritten_with_patient():
    ext = _full_extraction()
    resources = map_to_fhir(ext, _ctx(patient_id="pat-1"))
    resources = ReferenceResolver("pat-1", None, external_patient_id="pat-1").apply(resources)
    comp = _of(resources, "Composition")[0]
    assert comp["author"] == [{"display": "DOC2FHIR AI Pipeline"}]
    assert comp["subject"] == [{"reference": "Patient/pat-1"}]


def test_ids_are_deterministic_across_runs():
    a = [r["id"] for r in map_to_fhir(_full_extraction(), _ctx())]
    b = [r["id"] for r in map_to_fhir(_full_extraction(document_summary="a different LLM summary"), _ctx())]
    assert a[:-1] == b[:-1]
    assert a[-1] == b[-1], "Composition id must not depend on the LLM summary text"
