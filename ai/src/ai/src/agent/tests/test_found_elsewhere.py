"""Planted tests for the failure classes left on the 75 dev questions whose gold reproduces on our data (2026-12-16):
product codes, records kept under another kind, every organism of a test, lists scoped to the named item, and
absence answers whose evidence was right but whose reference was missing. Guards keep the checks strict."""
import json
import sqlite3
from types import SimpleNamespace as NS

import pytest

from src.agent.record_agent import RecordAgent
from src.fhirdb.tables import INDEXES, SCHEMA, index_products, row_for
from src.fhirdb.tools import PatientTools, ToolError
from src.ingestion.record_text import build_context

X = lambda **k: json.dumps(k)
MIX = "Magnesium Sulfate--MAG2PM--00409672924_Bag--BAG50"
P = "pat-aaaa"
ROWS = [  # patient, type, id, kind, concept, num, text, unit, time, end, enc, route, extra
    (P, "MedicationRequest", "i1", "med_request", "Insulin", None, None, None, "2150-01-01T08:00:00", None, None, "SC", X(codes=["00088222033", "GLAR100I"])),
    (P, "MedicationRequest", "i2", "med_request", "Insulin", None, None, None, "2150-01-02T08:00:00", None, None, "SC", X(codes=["00169750111", "NOVOR100I"])),
    (P, "MedicationRequest", "i3", "med_request", "Insulin", None, None, None, "2150-01-03T08:00:00", None, None, "SC", X(codes=["00088222033", "GLAR100I"])),
    (P, "MedicationRequest", "m1", "med_request", "Magnesium Sulfate + Bag", None, None, None, "2150-01-02T09:00:00", None, None, "IV", X(product=MIX)),
    (P, "MedicationRequest", "n1", "med_request", "Nicotine Patch", None, None, None, "2150-01-04T08:00:00", None, None, "TD", None),
    (P, "MedicationAdministration", "f1", "input", "Fentanyl (Concentrate)", 2.0, None, "mg", "2150-01-02T10:00:00", None, None, None, None),
    (P, "Observation", "c0", "output", "Foley", 50.0, None, "ml", "2150-01-06T09:00:00", None, None, None, None),
    (P, "Observation", "c1", "output", "Chest Tube #1", 80.0, None, "ml", "2150-01-05T09:00:00", None, None, None, None),
    (P, "Observation", "c2", "output", "Chest Tube #1", 70.0, None, "ml", "2150-01-04T09:00:00", None, None, None, None),
    (P, "Specimen", "s1", "specimen", "BLOOD CULTURE", None, None, None, "2150-01-01T00:00:00", None, None, None, None),
    (P, "Specimen", "s3", "specimen", "Staph aureus swab", None, None, None, "2150-01-03T00:00:00", None, None, None, None),
    (P, "Observation", "t3", "micro_test", "STAPH AUREUS CULTURE", None, None, None, "2150-01-03T00:00:00", None, None, None, X(specimen_id="s3")),
    (P, "Observation", "o4", "micro_org", "STAPH AUREUS COAG +", None, "___", None, "2150-01-03T00:00:00", None, None, None, X(derived_from="t3")),
    (P, "Observation", "l1", "lab", "Sodium", 140.0, None, "mEq/L", "2150-01-01T07:00:00", None, None, None, X(specimen_id="s4")),
    (P, "Specimen", "s4", "specimen", "Blood", None, None, None, "2150-01-01T07:00:00", None, None, None, None),
    (P, "Specimen", "s2", "specimen", "SPUTUM", None, None, None, "2150-01-02T00:00:00", None, None, None, None),
    (P, "Observation", "t1", "micro_test", "Blood Culture, Routine", None, None, None, "2150-01-01T00:00:00", None, None, None, X(specimen_id="s1")),
    (P, "Observation", "t2", "micro_test", "RESPIRATORY CULTURE", None, None, None, "2150-01-02T00:00:00", None, None, None, X(specimen_id="s2")),
    (P, "Observation", "o1", "micro_org", "STAPH", None, None, None, "2150-01-01T00:00:00", None, None, None, X(derived_from="t1")),
    (P, "Observation", "o2", "micro_org", "STREP", None, None, None, "2150-01-01T00:00:00", None, None, None, X(derived_from="t1")),
    (P, "Observation", "o3", "micro_org", "YEAST", None, None, None, "2150-01-02T00:00:00", None, None, None, X(derived_from="t2")),
    ("pat-bbbb", "MedicationRequest", "b1", "med_request", "Insulin", None, None, None, "2150-01-01T08:00:00", None, None, "SC", X(codes=["GLAR100I"])),
    ("pat-bbbb", "Observation", "bo", "micro_org", "OTHER", None, None, None, "2150-01-01T00:00:00", None, None, None, X(derived_from="t1")),
]


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "ev.sqlite"
    con = sqlite3.connect(p)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ROWS)
    con.executemany("INSERT INTO patients VALUES (?,?,?)", [(P, "female", None), ("pat-bbbb", "male", None)])
    con.executescript(INDEXES)
    con.commit()
    return str(p)


def call(name, **args):
    return NS(content="", tool_calls=[NS(id=f"x{name}", function=NS(name=name, arguments=json.dumps(args)))])


def fin(**args):
    return call("final_answer", **args)


def run(db, question, *turns):
    it = iter(turns)
    return RecordAgent(PatientTools(P, db), lambda m, t, c: next(it, turns[-1])).answer(question)


# --- product codes -----------------------------------------------------------------------------------------------
def test_a_code_counts_its_product_not_every_product_of_that_name(db):
    t = PatientTools(P, db)
    assert t.get_values("count", ["GLAR100I"], "med_request")["count"] == 2
    assert t.get_values("count", ["insulin"], "med_request")["count"] == 3         # guard: by name, all of them


def test_a_mix_label_finds_that_mix_only(db):
    t = PatientTools(P, db)
    assert t.exists([MIX], "med_request")["count"] == 1
    assert t.exists([MIX.replace("BAG50", "BAG99")], "med_request")["count"] == 0   # guard: another mix is not this one


def test_table_rows_carry_their_own_product_codes():
    sys_ = "http://mimic.mit.edu/fhir/mimic/identifier/"
    med = lambda i, code: {"resourceType": "Medication", "id": i, "identifier": [
        {"system": sys_ + "mimic-medication-name", "value": "Insulin"},
        {"system": sys_ + "mimic-medication-formulary-drug-cd", "value": code}]}
    req = {"resourceType": "MedicationRequest", "id": "r1", "subject": {"reference": "Patient/p"},
           "medicationReference": {"reference": "Medication/m5"}, "authoredOn": "2150-01-01T08:00:00-05:00"}
    adm = {"resourceType": "MedicationAdministration", "id": "a1", "subject": {"reference": "Patient/p"},
           "request": {"reference": "MedicationRequest/r1"}, "effectiveDateTime": "2150-01-01T09:00:00-05:00",
           "medicationCodeableConcept": {"coding": [{"code": "Insulin"}]}}
    res = [med(f"m{i}", f"CODE{i}") for i in range(1, 6)] + [
        {"resourceType": "Medication", "id": "mx", "identifier": [{"system": sys_ + "medication-mix", "value": MIX}],
         "ingredient": [{"itemReference": {"reference": "Medication/m1"}}]}, req]
    ctx = build_context(res)
    index_products(ctx, res)
    ex = lambda r, k: json.loads(row_for(r, k, ctx)[-1])
    assert ex(req, "med_request")["codes"] == ["CODE5"]                       # the 5th product of the name: was cut off
    assert "CODE5" in ex(adm, "med_admin")["codes"] and "CODE1" not in ex(adm, "med_admin")["codes"]
    assert ex({**req, "medicationReference": {"reference": "Medication/mx"}}, "med_request")["product"] == MIX


# --- recorded under another kind ----------------------------------------------------------------------------------
def test_empty_kind_says_where_the_records_are(db):
    t = PatientTools(P, db)
    r = t.get_values("latest", kind="med_admin", route="TD")
    assert r["count"] == 0 and r["found_in"] == {"med_request": 1}
    assert t.get_values("first", ["Fentanyl (Concentrate)"], "med_admin")["found_in"] == {"input": 1}
    assert t.list_events("med_admin", route="TD")["found_in"] == {"med_request": 1}


def test_found_in_respects_window_route_and_patient(db):                        # guards
    t = PatientTools(P, db)
    assert "found_in" not in t.get_values("latest", kind="med_admin", route="TD", window={"to": "2150-01-02"})
    assert "found_in" not in t.get_values("latest", kind="med_admin", route="PO")
    assert "found_in" not in t.exists(["zorbatrol"], "med_request")
    assert "found_in" not in t.exists(kind="procedure")                         # other kinds are not interchangeable


def test_zero_count_is_rejected_when_the_records_are_under_another_kind(db):
    out = run(db, "How many times did the patient receive Fentanyl (Concentrate)?",
              call("get_values", agg="count", concepts=["Fentanyl (Concentrate)"], kind="med_admin"), fin(kind="count", call="C1"))
    assert out["abstained"]


def test_specimen_filter_on_an_output_is_an_error_not_an_absence(db):
    with pytest.raises(ToolError):
        PatientTools(P, db).exists(kind="output", where={"specimen": "Chest Tube #1"})
    with pytest.raises(ToolError):
        PatientTools(P, db).exists(kind="lab", where={"care_unit": "MICU"})


# --- organisms ----------------------------------------------------------------------------------------------------
def test_every_organism_of_the_test_is_returned_and_answered(db):
    out = run(db, "What organism was found in the last BLOOD CULTURE test?",
              call("list_events", kind="micro_org", limit=1, where={"specimen": "BLOOD CULTURE"}),
              fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert not out["abstained"] and "STAPH" in out["answer"] and "STREP" in out["answer"]
    assert "OTHER" not in out["answer"] and "YEAST" not in out["answer"]


def test_first_row_of_the_named_specimen_is_accepted(db):
    q = "Which organism was identified in the patient's first SPUTUM test?"
    lst = call("list_events", kind="micro_org", order="oldest")
    good = run(db, q, lst, fin(kind="value", call="C1", rows=["E3"], field="name"))
    assert "YEAST" in good["answer"] and "STAPH" not in good["answer"]
    assert run(db, q, lst, fin(kind="value", call="C1", rows=["E1"], field="name"))["abstained"]   # guard: wrong specimen


def test_a_test_row_is_not_an_organism(db):
    out = run(db, "Which organism was found in the first SPUTUM test?",
              call("get_values", agg="first", kind="micro_test", where={"specimen": "SPUTUM"}),
              fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert out["abstained"]


# --- lists scoped to the named item -------------------------------------------------------------------------------
def test_last_named_output_in_a_newest_first_list(db):
    q = "When was the last time a Chest Tube #1 output was recorded?"
    lst = call("list_events", kind="output")
    assert "2150-01-05 09:00" in run(db, q, lst, fin(kind="value", call="C1", rows=["E2"], field="time"))["answer"]
    assert run(db, q, lst, fin(kind="value", call="C1", rows=["E1"], field="time"))["abstained"]   # guard: the Foley row
    assert run(db, q, lst, fin(kind="value", call="C1", rows=["E3"], field="time"))["abstained"]   # guard: an older one


# --- absence ------------------------------------------------------------------------------------------------------
def test_absence_without_a_call_id_uses_the_empty_exists_call(db):
    out = run(db, "Was any medication given by PO?", call("exists", kind="med_admin", route="PO"), fin(kind="not_in_record"))
    assert out["answer"] == "Answer: Not in this record."


def test_absence_still_needs_evidence(db):                                     # guards
    assert run(db, "Was any medicine given by TD?", call("exists", kind="med_admin", route="TD"), fin(kind="not_in_record"))["abstained"]
    assert run(db, "Was zorbatrol prescribed?", call("exists", concepts=["zorbatrol"], kind="med_request"), fin(kind="not_in_record"))["abstained"]
    assert run(db, "Was insulin prescribed?", call("exists", concepts=["insulin"], kind="med_request"), fin(kind="not_in_record"))["abstained"]


# --- second round: words the model puts in the wrong argument ------------------------------------------------------
@pytest.mark.parametrize("word,kind", [("med_request", "med_request"), ("med_admin", "med_admin"), ("organism", "micro_org"),
                                       ("specimen", "specimen"), ("medicine", "med_request")])
def test_a_kind_given_as_a_concept_is_the_kind(db, word, kind):
    r = PatientTools(P, db).get_values("first", [word], kind if word != "specimen" else None)
    assert r["kind"] == kind and "unmatched" not in r and r["category_terms"] == [word]


def test_part_of_a_specimen_name_finds_it_only_when_unique(db):
    t = PatientTools(P, db)
    assert t.get_values("first", kind="micro_org", where={"specimen": "swab"})["rows"][0]["concept"] == "STAPH AUREUS COAG +"
    assert t.get_values("first", kind="micro_org", where={"specimen": "blood culture"})["count"] == 2
    assert t.exists(kind="micro_org", where={"specimen": "BLOOD"})["count"] == 0     # guard: exact "Blood" is the lab specimen
    assert t.exists(kind="micro_org", where={"specimen": "URINE"})["count"] == 0     # guard: absent stays absent


def test_a_dose_is_not_the_name_of_the_medication(db):
    lst = call("get_values", agg="first", kind="output")
    inp = call("get_values", agg="first", kind="input")
    q = "What was the medication first given to the patient?"
    assert run(db, q, inp, fin(kind="value", call="C1", rows=["E1"], field="value"))["abstained"]
    assert "Fentanyl" in run(db, q, inp, fin(kind="value", call="C1", rows=["E1"], field="name"))["answer"]
    for ok in ("What was the dosage of the first medication?", "What was the first output?"):     # guards
        assert not run(db, ok, inp if "dosage" in ok else lst, fin(kind="value", call="C1", rows=["E1"], field="value"))["abstained"]


def test_organism_and_specimen_questions_need_their_field(db):
    org = call("get_values", agg="first", kind="micro_org", where={"specimen": "swab"})
    q = "What is the organism name from the first Staph aureus swab test result?"
    assert run(db, q, org, fin(kind="value", call="C1", rows=["E1"], field="value"))["abstained"]
    assert "STAPH AUREUS COAG +" in run(db, q, org, fin(kind="value", call="C1", rows=["E1"], field="name"))["answer"]
    q = "What was the specimen's name that was first tested?"
    lab = call("get_values", agg="first", concepts=["specimen"], kind="lab")
    assert run(db, q, lab, fin(kind="value", call="C1", rows=["E1"], field="specimen"))["answer"].startswith("Answer: Blood")
