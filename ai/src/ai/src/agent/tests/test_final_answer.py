"""Planted-mistake tests for the typed final answer (rag-v2): the model references evidence, code renders it.

Each case comes from a failure class measured on the 50 dev questions (2026-12-15)."""
import json
import sqlite3
from types import SimpleNamespace as NS

import pytest

from src.agent.record_agent import RecordAgent
from src.fhirdb.tables import INDEXES, SCHEMA
from src.fhirdb.tools import PatientTools, ToolError

ROWS = [  # patient, type, id, kind, concept, num, text, unit, time, end, enc, route
    ("pat-aaaa", "Observation", "a1", "lab", "Potassium", 3.9, None, "mEq/L", "2145-12-01T05:00:00", None, None, None),
    ("pat-aaaa", "Observation", "a2", "lab", "Potassium", 4.3, None, "mEq/L", "2145-12-09T03:46:00", None, None, None),
    ("pat-aaaa", "Observation", "a3", "chart", "Daily Weight", 40.0, None, "kg", "2145-12-02T08:00:00", None, None, None),
    ("pat-aaaa", "MedicationRequest", "a4", "med_request", "Furosemide", 40.0, None, "mg", "2145-12-03T10:00:00", None, None, "IV", '{"codes": ["FURO40I"]}'),
    ("pat-aaaa", "MedicationRequest", "a5", "med_request", "Furosemide", None, None, None, "2145-12-04T10:00:00", None, None, "IV"),
    ("pat-aaaa", "MedicationRequest", "a6", "med_request", "Warfarin", None, None, None, "2145-12-05T10:00:00", None, None, "PO"),
    ("pat-aaaa", "Condition", "a7", "condition", "Anxiety state, unspecified", None, None, None, "2145-12-08T19:47:00", None, None, None),
    ("pat-bbbb", "Observation", "b1", "lab", "Potassium", 6.1, None, "mEq/L", "2145-12-09T03:00:00", None, None, None),
    ("pat-aaaa", "Observation", "a9", "lab", "Reticulocyte Count, Absolute", 0.12, None, "m/uL", "2145-12-02T06:00:00", None, None, None),
    ("pat-aaaa", "MedicationRequest", "a10", "med_request", "Multivitamin", None, None, None, "2144-03-01T10:00:00", None, None, "IV", '{"codes": ["MVI"]}'),
    ("pat-aaaa", "MedicationRequest", "a11", "med_request", "Magnesium Sulfate", None, None, None, "2144-03-02T10:00:00", None, None, "IV", '{"codes": ["MAG2PM", "00409672924"]}'),
]


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "ev.sqlite"
    con = sqlite3.connect(p)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [r + (None,) * (13 - len(r)) for r in ROWS])
    con.executemany("INSERT INTO patients VALUES (?,?,?)", [("pat-aaaa", "female", "2100-05-01"), ("pat-bbbb", "male", "2090-01-01")])
    con.executescript(INDEXES)
    con.commit()
    return str(p)


def call(name, **args):
    return NS(content="", tool_calls=[NS(id=f"x{name}", function=NS(name=name, arguments=json.dumps(args)))])


def fin(**args):
    return call("final_answer", **args)


def run(db, question, *turns, pid="pat-aaaa"):
    it = iter(turns)
    return RecordAgent(PatientTools(pid, db), lambda m, t, c: next(it, turns[-1])).answer(question)


Q_LAST_K = "Reference date: 2145-12-19. What was the last potassium value since 563 days ago?"
W = {"ref": "2145-12-19", "from_ago": "563d"}


def test_value_is_rendered_from_the_record_not_retyped(db):
    out = run(db, Q_LAST_K, call("get_values", agg="latest", concepts=["potassium"], window=W),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"]
    assert out["answer"].startswith("Answer: 4.3 mEq/L") and "[E1]" in out["answer"] and "563" not in out["answer"]
    p = out["provenance"]
    assert p["tool"] == "get_values" and p["args"]["agg"] == "latest" and p["resource_ids"] == ["a2"]
    assert p["window"] == {"from": "2144-06-04"}
    assert p["concepts_resolved"] == ["Potassium"]


def test_number_and_time_formatting(db):
    out = run(db, "Reference date: 2145-12-19. What was the last weight since 2145?",
              call("get_values", agg="latest", concepts=["weight"], kind="chart", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["answer"].startswith("Answer: 40 kg")                                  # 40.0 -> 40, never 4E+1
    out = run(db, "Reference date: 2145-12-19. When was the last potassium measured since 2145?",
              call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="time"))
    assert out["answer"].startswith("Answer: 2145-12-09 03:46")


def test_rows_must_come_from_the_referenced_call(db):
    # E2 was returned by C2 (first), not by C1 (latest): referencing it under C1 breaks provenance
    out = run(db, Q_LAST_K, call("get_values", agg="latest", concepts=["potassium"], window=W),
              call("get_values", agg="first", concepts=["potassium"], window=W),
              fin(kind="value", call="C1", rows=["E2"], field="value"),
              fin(kind="value", call="C1", rows=["E9"], field="value"))
    assert out["abstained"]
    assert any("not returned by call C1" in p for v in out["verifier"] for p in v["problems"])


def test_wrong_aggregation_is_rejected(db):
    out = run(db, "Reference date: 2145-12-19. What was the first potassium since 2145?",
              call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"] and any("first" in p for v in out["verifier"] for p in v["problems"])
    # a full (untruncated) list is fine when the selected row is the earliest one
    out = run(db, "Reference date: 2145-12-19. What was the first potassium since 2145?",
              call("get_values", agg="all", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E2"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 3.9")


def test_count_question_needs_a_count(db):
    q = "Reference date: 2145-12-19. How many potassium tests since 2145?"
    out = run(db, q, call("get_values", agg="count", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="count", call="C1"))
    assert out["answer"].startswith("Answer: 2")
    out = run(db, q, call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"), fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"]


def test_distinct_medications(db):
    out = run(db, "Reference date: 2145-12-19. How many medications were prescribed since 2145?",
              call("get_values", agg="distinct", kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="count", call="C1"))
    assert out["answer"].startswith("Answer: 2")                                         # Furosemide, Warfarin


def test_wrong_concept_is_rejected(db):
    out = run(db, "Reference date: 2145-12-19. What was the last potassium since 2145?",
              call("get_values", agg="latest", concepts=["weight"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"] and any("concept" in p for v in out["verifier"] for p in v["problems"])


def test_wrong_kind_is_rejected(db):
    out = run(db, "Reference date: 2145-12-19. Which drug was last prescribed since 2145?",
              call("list_events", kind="condition", window={"from": "2145-01-01"}, limit=1),
              fin(kind="value", call="C1", rows=["E1"], field="name"),
              fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert out["abstained"] and any("kind" in p for v in out["verifier"] for p in v["problems"])


def test_time_restricted_question_needs_a_window(db):
    out = run(db, "Reference date: 2145-12-19. What was the last potassium until yesterday?",
              call("get_values", agg="latest", concepts=["potassium"]),
              fin(kind="value", call="C1", rows=["E1"], field="value"),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"] and any("window" in p for v in out["verifier"] for p in v["problems"])


def test_not_in_record_needs_a_matched_empty_exists(db):
    q = "Reference date: 2145-12-19. Was the patient prescribed heparin since 2145?"
    # unmatched concept name: not evidence of absence
    out = run(db, q, call("exists", concepts=["heparin"], kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="not_in_record", call="C1"), fin(kind="not_in_record", call="C1"))
    assert out["abstained"]
    # a matched name with zero rows in the window is a valid absence
    q2 = "Reference date: 2145-12-19. Was the patient prescribed warfarin in 2144?"
    out = run(db, q2, call("exists", concepts=["warfarin"], kind="med_request", window={"from": "2144-01-01", "to": "2144-12-31"}),
              fin(kind="boolean", call="C1"))
    assert not out["abstained"] and out["answer"].startswith("Answer: No.")
    # yes/no is derived from the count, never typed by the model
    out = run(db, "Reference date: 2145-12-19. Was the patient prescribed warfarin since 2145?",
              call("exists", concepts=["warfarin"], kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="boolean", call="C1"))
    assert out["answer"].startswith("Answer: Yes.")


def test_absence_found_in_another_kind_is_rejected(db):
    out = run(db, "Reference date: 2145-12-19. Did the patient have a potassium measurement since 2145?",
              call("exists", concepts=["potassium"], kind="chart", window={"from": "2145-01-01"}),
              fin(kind="boolean", call="C1"), fin(kind="boolean", call="C1"))
    assert out["abstained"] and any("other record kinds" in p for v in out["verifier"] for p in v["problems"])


def test_route_filter(db):
    out = run(db, "Reference date: 2145-12-19. Which drug was last prescribed via the PO route since 2145?",
              call("get_values", agg="latest", kind="med_request", route="PO", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert out["answer"].startswith("Answer: Warfarin")


def test_malformed_window_is_a_tool_error_not_an_empty_result(db):
    t = PatientTools("pat-aaaa", db)
    with pytest.raises(ToolError):
        t.get_values("latest", ["potassium"], window={"from": {"type": "STRING"}})
    with pytest.raises(ToolError):
        t.get_values("latest", ["potassium"], window={"from": "12/2145"})


def test_repeated_identical_call_is_memoised(db):
    t = PatientTools("pat-aaaa", db)
    c = call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"})
    it = iter([c, c, fin(kind="value", call="C1", rows=["E1"], field="value")])
    out = RecordAgent(t, lambda m, tl, ch: next(it)).answer("Reference date: 2145-12-19. Last potassium since 2145?")
    assert len(t.calls) == 1 and not out["abstained"]


def test_other_patients_records_cannot_be_referenced(db):
    other = PatientTools("pat-bbbb", db)
    other.get_values("latest", ["potassium"])                       # issues E1 for pat-bbbb
    out = run(db, Q_LAST_K, fin(kind="value", call="C1", rows=["E1"], field="value"),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"] and "6.1" not in out["answer"] and "b1" not in out["context_resource_ids"]
    assert "b1" not in json.dumps(out["evidence"]) and not out["citation_map"]


def test_free_text_answer_is_not_accepted(db):
    out = run(db, Q_LAST_K, call("get_values", agg="latest", concepts=["potassium"], window=W),
              NS(content="Answer: 4.3 mEq/L [E1]", tool_calls=None), NS(content="Answer: 4.3", tool_calls=None))
    assert out["abstained"]


def test_window_must_be_the_one_the_phrase_means(db):
    # diagnosed: "until X" read as "since X", and N months ago computed by hand; the window is code's, not the model's
    q = "Reference date (for relative-time interpretation): 2145-12-12.\nWhat was the last potassium until 10 days ago?"
    out = run(db, q, call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-12-02"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"),
              call("get_values", agg="latest", concepts=["potassium"], window={"to": "2145-12-02"}),
              fin(kind="value", call="C2", rows=["E2"], field="value"))
    assert '{"to": "2145-12-02"}' in out["verifier"][0]["problems"][0]
    assert not out["abstained"] and out["answer"].startswith("Answer: 3.9 mEq/L")     # Dec 9 excluded, Dec 1 kept


def test_computed_window_is_given_to_the_model(db):
    seen = []
    def chat(m, t, c):
        seen.append(m)
        return fin(kind="cannot_determine")
    RecordAgent(PatientTools("pat-aaaa", db), chat).answer(
        "Reference date (for relative-time interpretation): 2146-01-16.\nWhat was the last potassium since 05/12/2145?")
    assert '{"from": "2145-12-05"}' in seen[0][1]["content"]


# ---- category words are record kinds, not concepts (diagnosed: "prescriptions", "hospital visits", "diagnosis",
#      "po drug prescription", "icu stay" sent as concept names -> no name matched -> false 0 / false absence)

def test_category_words_select_the_kind_not_a_concept(db):
    t = PatientTools("pat-aaaa", db)
    r = t.get_values("count", concepts=["prescriptions"], kind="med_request")
    assert r["count"] == 5 and not r.get("unmatched") and r["category_terms"] == ["prescriptions"]
    r = t.get_values("count", concepts=["po drug prescription"])                # kind and route from the words
    assert r["count"] == 1 and r["kind"] == "med_request" and r["route"] == "PO"
    r = t.exists(concepts=["diagnosis"], kind="condition")
    assert r["count"] == 1 and not r.get("unmatched")
    r = t.get_values("count", concepts=["hospital visits"])
    assert r["kind"] == "encounter_hosp" and not r.get("unmatched")
    r = t.get_values("latest", concepts=["potassium"], kind="lab")             # a real concept is untouched
    assert r["concepts"] and "category_terms" not in r
    r = t.get_values("count", concepts=["furosemide", "medications"], kind="med_request")
    assert r["count"] == 2                                                       # category word dropped, drug kept


def test_category_count_answers_end_to_end(db):
    out = run(db, "Reference date: 2145-12-19. How many prescriptions were written since 2145?",
              call("get_values", agg="count", concepts=["prescriptions"], kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="count", call="C1"))
    assert not out["abstained"] and out["answer"] == "Answer: 3"



# ---- group 1 (2026-12-15): checks follow the question, not the concept's own words; demographics; drug codes;
#      router; medication absence across medication record kinds. Each case is a diagnosed dev50 failure.

def test_words_inside_a_concept_name_do_not_set_the_question_shape(db):
    # dev: "Reticulocyte Count, Absolute" value question was rejected as a how-many question
    q = "Reference date: 2145-12-19. Identify the first measurement for the Reticulocyte Count, Absolute test since 2145."
    out = run(db, q, call("get_values", agg="first", concepts=["Reticulocyte Count, Absolute"], kind="lab", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 0.12")


def test_a_true_count_question_still_needs_a_count(db):     # guard for the rule above
    q = "Reference date: 2145-12-19. How many Reticulocyte Count, Absolute tests since 2145?"
    out = run(db, q, call("get_values", agg="first", concepts=["Reticulocyte Count, Absolute"], kind="lab", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"), fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert out["abstained"]


def test_polite_wrapper_around_a_wh_question_is_not_yes_no(db):
    # dev: "Do you know what my first weight was ..." was forced to a yes/no
    q = "Reference date: 2145-12-19. Do you know what my first weight was since 2145?"
    out = run(db, q, call("get_values", agg="first", concepts=["weight"], kind="chart", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 40 kg")


def test_polite_wrapper_around_if_is_still_yes_no(db):      # guard
    q = "Reference date: 2145-12-19. Can you tell me if the patient was prescribed warfarin since 2145?"
    out = run(db, q, call("get_values", agg="latest", concepts=["warfarin"], kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="name"), fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert out["abstained"] and any("yes/no" in p for p in out["verifier"][0]["problems"])


def test_requested_concept_word_forms_match_the_question(db):
    # dev: "How much did I weigh" vs concept "weight" was rejected as a different concept
    q = "Reference date: 2145-12-19. How much did I weigh when it was taken first since 2145?"
    out = run(db, q, call("get_values", agg="first", concepts=["weight"], kind="chart", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 40 kg")


def test_drug_named_by_code_in_the_question(db):
    # dev: "How much of FURO40I was I prescribed the first time?" rejected (resolved name Furosemide not in the question)
    q = "Reference date: 2145-12-19. How much of FURO40I was I prescribed the first time?"
    out = run(db, q, call("get_values", agg="first", concepts=["FURO40I"], kind="med_request"),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 40 mg")


def test_field_names_of_the_row_are_accepted_as_aliases(db):
    # dev: first final answers used value_num / value_text / concept, which were not in the field enum
    out = run(db, Q_LAST_K, call("get_values", agg="latest", concepts=["potassium"], window=W),
              fin(kind="value", call="C1", rows=["E1"], field="value_num"))
    assert out["answer"].startswith("Answer: 4.3 mEq/L")


def test_demographics(db):
    # dev: gender and birth date had no tool; both were answered from search text in run 2 and lost in the typed run
    out = run(db, "Please confirm the gender of the patient.", call("patient_info"),
              fin(kind="value", call="C1", rows=["E1"], field="gender"))
    assert out["answer"].startswith("Answer: female")
    out = run(db, "Can you tell me my date of birth?", call("patient_info"),
              fin(kind="value", call="C1", rows=["E1"], field="birth_date"))
    assert out["answer"].startswith("Answer: 2100-05-01") and "2090" not in json.dumps(out)


def test_drug_codes_without_digits_and_composite_names(db):
    # dev: "MVI" skipped the code lookup (no digit); "Magnesium Sulfate--MAG2PM--00409672924_Bag--BAG50" matched nothing
    t = PatientTools("pat-aaaa", db)
    assert t.exists(concepts=["MVI"], kind="med_request")["count"] == 1
    r = t.exists(concepts=["Magnesium Sulfate--MAG2PM--00409672924_Bag--BAG50"], kind="med_request")
    assert r["count"] == 1 and not r.get("unmatched")
    assert t.exists(concepts=["zorbatrol"], kind="med_request").get("unmatched")       # guard: unknown stays unmatched
    assert t.exists(concepts=["XQZ9"], kind="med_request").get("unmatched")            # guard: unknown code too


def test_medication_absence_is_rechecked_in_the_other_medication_kinds(db):
    # dev: "first drug administered since 2125" / "given using TD": administrations empty, prescriptions present
    q = "Reference date: 2145-12-19. Was any medication administered to the patient since 2145?"
    out = run(db, q, call("exists", kind="med_admin", window={"from": "2145-01-01"}), fin(kind="boolean", call="C1"),
              call("exists", kind="med_request", window={"from": "2145-01-01"}), fin(kind="boolean", call="C2"))
    assert any("other medication record kinds" in p for p in out["verifier"][0]["problems"])
    assert not out["abstained"] and out["answer"] == "Answer: Yes."


# ---- group 2 (2026-12-15): record attributes the table already holds, as answer fields and filters.
#      dev: "first careunit since 09/2136" could not be answered (units live in the encounter's extra);
#      dev pool: admissions via an admit source, tests by specimen type, specimen name of a test.

ATTR_ROWS = [  # patient, type, id, kind, concept, num, text, unit, time, end, enc, route, extra
    ("pat-aaaa", "Encounter", "e1", "encounter_hosp", "inpatient encounter", None, None, None, "2136-09-03T10:00:00", "2136-09-09T12:00:00", "e1", None,
     '{"type": "ambulatory", "admit_source": "EMERGENCY ROOM", "units": ["Emergency Department", "Medicine"]}'),
    ("pat-aaaa", "Encounter", "e2", "encounter_hosp", "inpatient encounter", None, None, None, "2137-01-05T10:00:00", "2137-01-08T12:00:00", "e2", None,
     '{"admit_source": "INTERNAL TRANSFER TO OR FROM PSYCH", "units": ["Psychiatry"]}'),
    ("pat-aaaa", "Specimen", "s1", "specimen", "URINE", None, None, None, "2137-02-01T08:00:00", None, None, None, None),
    ("pat-aaaa", "Specimen", "s2", "specimen", "BLOOD CULTURE", None, None, None, "2137-02-03T08:00:00", None, None, None, None),
    ("pat-aaaa", "Observation", "m1", "micro_test", "URINE CULTURE", None, "pending", None, "2137-02-01T09:00:00", None, None, None, '{"specimen_id": "s1"}'),
    ("pat-aaaa", "Observation", "m2", "micro_test", "Blood Culture, Routine", None, "pending", None, "2137-02-03T09:00:00", None, None, None, '{"specimen_id": "s2"}'),
]


@pytest.fixture()
def adb(db):
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ATTR_ROWS)
    con.commit()
    return db


def test_care_unit_is_an_answer_field(adb):
    q = "Reference date (for relative-time interpretation): 2140-01-01.\nFor the patient, specify the first careunit since 09/2136."
    out = run(adb, q, call("list_events", kind="encounter_hosp", order="oldest", window={"from": "2136-09-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="care_unit"))
    assert not out["abstained"] and out["answer"].startswith("Answer: Emergency Department")


def test_filter_by_admit_source(adb):
    t = PatientTools("pat-aaaa", adb)
    r = t.get_values("latest", kind="encounter_hosp", where={"admit_source": "internal transfer to or from psych"})
    assert r["count"] == 1 and r["rows"][0]["time_local"].startswith("2137-01-05")
    assert t.exists(kind="encounter_hosp", where={"admit_source": "PHYSICIAN REFERRAL"})["count"] == 0


def test_filter_by_specimen_and_specimen_field(adb):
    t = PatientTools("pat-aaaa", adb)
    r = t.list_events("micro_test", where={"specimen": "urine"})
    assert r["count"] == 1 and r["rows"][0]["concept"] == "URINE CULTURE" and r["rows"][0]["extra"]["specimen"] == "URINE"
    q = "Reference date (for relative-time interpretation): 2140-01-01.\nWhat was the specimen of the last test?"
    out = run(adb, q, call("list_events", kind="micro_test", limit=1), fin(kind="value", call="C1", rows=["E1"], field="specimen"))
    assert out["answer"].startswith("Answer: BLOOD CULTURE")


def test_unknown_attribute_is_a_tool_error_not_an_empty_result(adb):
    t = PatientTools("pat-aaaa", adb)
    with pytest.raises(ToolError):
        t.exists(kind="encounter_hosp", where={"colour": "blue"})
    with pytest.raises(ToolError):
        t.exists(kind="encounter_hosp", where={"admit_source": {"type": "STRING"}})


def test_attribute_field_missing_on_the_row_is_rejected(adb):       # guard: no silent empty answer
    q = "Reference date (for relative-time interpretation): 2140-01-01.\nWhat was the admission type of the last hospital stay?"
    out = run(adb, q, call("list_events", kind="encounter_hosp", limit=1),
              fin(kind="value", call="C1", rows=["E1"], field="admission_type"), fin(kind="value", call="C1", rows=["E1"], field="admission_type"))
    assert out["abstained"] and any("no admission_type" in p for p in out["verifier"][0]["problems"])


# ---- group 3 (2026-12-15): links rebuilt into the table. dev: "organism in my first STOOL test", "organism in the
#      last BLOOD CULTURE test" (organisms had no link to their test); "how many medications were prescribed" counts
#      different Medication resources (dev gold 116/42/19 vs our distinct names 94/37/26).

ORG_ROWS = [
    ("pat-aaaa", "Observation", "o1", "micro_org", "CLOSTRIDIUM DIFFICILE", None, None, None, "2137-02-01T09:00:00", None, None, None, '{"derived_from": "m1"}'),
    ("pat-aaaa", "Observation", "o2", "micro_org", "STAPH AUREUS COAG +", None, None, None, "2137-02-03T09:00:00", None, None, None, '{"derived_from": "m2"}'),
    ("pat-aaaa", "MedicationRequest", "r1", "med_request", "Furosemide", None, None, None, "2138-01-01T10:00:00", None, None, "IV", '{"med_ref": "med-furo-40-iv"}'),
    ("pat-aaaa", "MedicationRequest", "r2", "med_request", "Furosemide", None, None, None, "2138-01-02T10:00:00", None, None, "PO", '{"med_ref": "med-furo-20-po"}'),
    ("pat-aaaa", "MedicationRequest", "r3", "med_request", "Furosemide", None, None, None, "2138-01-03T10:00:00", None, None, "IV", '{"med_ref": "med-furo-40-iv"}'),
]


@pytest.fixture()
def odb(adb):
    con = sqlite3.connect(adb)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ORG_ROWS)
    con.commit()
    return adb


def test_organism_by_the_specimen_of_its_test(odb):
    t = PatientTools("pat-aaaa", odb)
    r = t.list_events("micro_org", where={"specimen": "URINE"})
    assert [x["concept"] for x in r["rows"]] == ["CLOSTRIDIUM DIFFICILE"]
    assert r["rows"][0]["extra"]["specimen"] == "URINE" and r["rows"][0]["extra"]["test"] == "URINE CULTURE"
    q = "Reference date (for relative-time interpretation): 2140-01-01.\nWhich organism was found in my last BLOOD CULTURE microbiology test?"
    out = run(odb, q, call("get_values", agg="latest", kind="micro_org", where={"specimen": "BLOOD CULTURE"}),
              fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert not out["abstained"] and out["answer"].startswith("Answer: STAPH AUREUS COAG +")


def test_distinct_counts_medication_resources(odb):
    t = PatientTools("pat-aaaa", odb)
    r = t.get_values("distinct", kind="med_request", window={"from": "2138-01-01", "to": "2138-12-31"})
    assert r["distinct_count"] == 2 and r["names"] == ["Furosemide"]      # two Furosemide products, one name


def test_distinct_without_medication_links_counts_names(db):          # guard: rows built before the rebuild
    r = PatientTools("pat-aaaa", db).get_values("distinct", kind="med_request", window={"from": "2145-01-01"})
    assert r["distinct_count"] == 2


# ---- group 4 (2026-12-15): the referenced FIELD must be what the question asks for. dev regressions in groups 2/3:
#      "Identify the first measurement for the Reticulocyte Count, Absolute test" answered with the row's time;
#      "What is the name of the output documented ..." answered with the row's volume (250 ml).

def test_value_question_answered_with_a_time_is_rejected(db):
    q = "Reference date: 2145-12-19. Identify the first measurement for the Reticulocyte Count, Absolute test since 2145."
    out = run(db, q, call("get_values", agg="first", concepts=["Reticulocyte Count, Absolute"], kind="lab", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="time"), fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert "asks for a value or a name, not a time" in out["verifier"][0]["problems"][0]
    assert out["answer"].startswith("Answer: 0.12")


def test_name_question_answered_with_a_value_is_rejected(db):
    q = "Reference date: 2145-12-19. What is the name of the lab test documented last since 2145?"
    out = run(db, q, call("list_events", kind="lab", limit=1, window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"), fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert "asks for a name" in out["verifier"][0]["problems"][0]
    assert out["answer"].startswith("Answer: Potassium")


def test_when_question_needs_a_time(db):
    q = "Reference date: 2145-12-19. When was the last potassium measured since 2145?"
    out = run(db, q, call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"), fin(kind="value", call="C1", rows=["E1"], field="time"))
    assert "asks when" in out["verifier"][0]["problems"][0] and out["answer"].startswith("Answer: 2145-12-09 03:46")


def test_value_asked_at_the_last_time_keeps_the_value(db):      # guard: "the last time" does not make it a when-question
    q = "Reference date: 2145-12-19. What was the potassium value the last time it was measured since 2145?"
    out = run(db, q, call("get_values", agg="latest", concepts=["potassium"], window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"))
    assert not out["abstained"] and out["answer"].startswith("Answer: 4.3")


def test_which_drug_with_a_route_field_is_still_allowed_for_route_questions(db):   # guard
    q = "Reference date: 2145-12-19. Which route was used for the last furosemide prescription since 2145?"
    out = run(db, q, call("get_values", agg="latest", concepts=["furosemide"], kind="med_request", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="route"))
    assert not out["abstained"] and out["answer"].startswith("Answer: IV")


def test_category_word_given_as_concept_still_shapes_the_question(db):
    # dev (group 4 run): concepts=["output"] is a category word the tool drops; removing it from the question
    # turned "which output documented last" into "which documented last" and the name check missed "250 ml"
    q = "Reference date: 2145-12-19. The patient had which lab documented last since 2145?"
    out = run(db, q, call("get_values", agg="latest", concepts=["lab"], kind="lab", window={"from": "2145-01-01"}),
              fin(kind="value", call="C1", rows=["E1"], field="value"), fin(kind="value", call="C1", rows=["E1"], field="name"))
    assert "asks for a name" in out["verifier"][0]["problems"][0] and out["answer"].startswith("Answer: Potassium")


# ---- candidate run (2421a52) on dev: "When was the last time I had a Chest Tube #1 output until yesterday?"
#      answered as kind=list with one row taken from an oldest-first list (the order check only ran for kind=value),
#      after concepts=["Chest Tube #1 output"] matched nothing (the record name is "Chest Tube #1").

def test_order_check_applies_to_lists_too(db):
    q = "Reference date: 2145-12-19. When was the last potassium measured since 2145?"
    out = run(db, q, call("list_events", kind="lab", order="oldest", limit=1, window={"from": "2145-01-01"}),
              fin(kind="list", call="C1", rows=["E1"], field="time"), fin(kind="list", call="C1", rows=["E1"], field="time"))
    assert out["abstained"] and any("latest" in p for p in out["verifier"][0]["problems"])


def test_list_of_rows_tied_at_the_extreme_passes(db):                 # guard: several organisms of the last test
    con = sqlite3.connect(db)
    con.execute("INSERT INTO events VALUES ('pat-aaaa','Observation','a12','lab','Sodium',140,NULL,'mEq/L','2145-12-09T03:46:00',NULL,NULL,NULL,NULL)")
    con.commit()
    q = "Reference date: 2145-12-19. Which lab tests were taken last since 2145?"
    out = run(db, q, call("get_values", agg="all", kind="lab", window={"from": "2145-01-01"}),
              fin(kind="list", call="C1", rows=["E1", "E2"], field="name"))
    assert not out["abstained"], out["verifier"]


def test_category_word_inside_a_concept_name_is_ignored_for_matching(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO events VALUES ('pat-aaaa','Observation','a13','output','Chest Tube #1',100,NULL,'ml','2145-12-07T09:00:00',NULL,NULL,NULL,NULL)")
    con.commit()
    r = PatientTools("pat-aaaa", db).get_values("latest", concepts=["Chest Tube #1 output"], kind="output")
    assert r["count"] == 1 and r["concepts"]["Chest Tube #1 output"]["resolved"] == ["Chest Tube #1"]
