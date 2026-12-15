"""Planted-mistake tests for the patient-bound typed tools and the table builder."""
import sqlite3

import pytest

from src.fhirdb.tables import INDEXES, SCHEMA, row_for
from src.fhirdb.tools import TOOL_SCHEMAS, PatientTools, ToolError
from src.ingestion.record_text import Context

ROWS = [  # patient, type, id, kind, concept, num, text, unit, time
    ("A", "Observation", "a1", "lab", "Hemoglobin", 10.1, None, "g/dL", "2150-01-01T08:00:00"),
    ("A", "Observation", "a2", "lab", "Hemoglobin", 12.4, None, "g/dL", "2150-01-03T08:00:00"),
    ("A", "Observation", "a3", "lab", "Hemoglobin", 11.0, None, "g/dL", "2150-01-02T08:00:00"),
    ("A", "Observation", "a4", "lab", "Potassium", 4.1, None, "mEq/L", "2150-01-02T09:00:00"),
    ("A", "Condition", "a5", "condition", "Acute kidney failure, unspecified", None, None, None, "2150-01-01T00:00:00"),
    ("B", "Observation", "b1", "lab", "Hemoglobin", 7.0, None, "g/dL", "2150-01-05T08:00:00"),
    ("B", "MedicationRequest", "b2", "med_request", "Warfarin", 5.0, None, "mg", "2150-01-05T09:00:00"),
]


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "ev.sqlite"
    con = sqlite3.connect(p)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL)", ROWS)
    con.executemany("INSERT INTO patients VALUES (?,?,?)", [("A", "f", "2100-01-01"), ("B", "m", "2090-01-01"),
                                                            ("C", "m", "2080-01-01")])
    con.executescript(INDEXES)
    con.commit()
    con.close()
    return str(p)


def test_schemas_have_no_patient_field():
    for t in TOOL_SCHEMAS:
        props = t["function"]["parameters"]["properties"]
        assert not any("patient" in k or "subject" in k for k in props), t["function"]["name"]
        assert t["function"]["parameters"]["additionalProperties"] is False


def test_aggregations(db):
    t = PatientTools("A", db)
    assert t.get_values("latest", ["hemoglobin"])["rows"][0]["value_num"] == 12.4
    assert t.get_values("first", ["hemoglobin"])["rows"][0]["value_num"] == 10.1
    assert t.get_values("min", ["hgb"])["rows"][0]["value_num"] == 10.1           # abbreviation
    assert t.get_values("max", ["Hemoglobin"])["rows"][0]["value_num"] == 12.4
    assert t.get_values("count", ["hemoglobin"])["count"] == 3
    assert abs(t.get_values("mean", ["hemoglobin"])["mean"] - 11.1666) < 1e-3
    assert t.get_values("trend", ["hemoglobin"])["change_first_to_last"] == pytest.approx(2.3)
    w = t.get_values("latest", ["hemoglobin"], window={"from": "2150-01-02", "to": "2150-01-02"})
    assert w["count"] == 1 and w["rows"][0]["value_num"] == 11.0


def test_never_returns_another_patient(db):
    t = PatientTools("A", db)
    assert t.get_values("max", ["hemoglobin"])["rows"][0]["value_num"] != 7.0       # B's value
    assert not t.exists(["warfarin"])["exists"]                                      # B's drug
    assert all(r["handle"] for r in t.list_events("lab")["rows"])
    assert set(t.citations.values()) <= {"a1", "a2", "a3", "a4", "a5"}


def test_planted_patient_argument_rejected(db):
    t = PatientTools("A", db)
    with pytest.raises(ToolError):
        t.call("get_values", {"agg": "latest", "concepts": ["hemoglobin"], "patient_id": "B"})
    with pytest.raises(ToolError):
        t.call("drop_table", {})
    with pytest.raises(ToolError):
        t.call("list_events", {"kind": "lab' OR '1'='1"})                           # injection via kind


def test_fail_closed_ids(db):
    for bad in ("", "   ", None):
        with pytest.raises(ToolError):
            PatientTools(bad, db)
    with pytest.raises(ToolError):
        PatientTools("Z", db)                                                         # unknown patient
    assert PatientTools("C", db).exists()["count"] == 0                                # known, no events


def test_concept_matching_is_whole_word(db):
    t = PatientTools("A", db)
    r = t.exists(["kidney failure"])
    assert r["exists"] and r["concepts"]["kidney failure"]["match"] == "contains"
    assert not t.exists(["hemo"])["exists"]                                           # no partial-word match
    assert t.exists(["nonexistent thing"])["concepts"]["nonexistent thing"]["match"] == "none"


def test_handles_are_stable(db):
    t = PatientTools("A", db)
    h1 = t.get_values("latest", ["hemoglobin"])["rows"][0]["handle"]
    h2 = t.get_values("max", ["hemoglobin"])["rows"][0]["handle"]
    assert h1 == h2 and t.citations[h1] == "a2"


def test_row_for_observation_and_med():
    obs = {"resourceType": "Observation", "id": "o1", "subject": {"reference": "Patient/A"},
           "code": {"coding": [{"display": "Potassium"}]}, "valueQuantity": {"value": 4.1, "unit": "mEq/L"},
           "effectiveDateTime": "2150-01-02T09:00:00-05:00"}
    r = row_for(obs, "lab", Context())
    assert r[0] == "A" and r[4] == "Potassium" and r[5] == 4.1 and r[8] == "2150-01-02T09:00:00"
    assert row_for({"resourceType": "Observation", "id": "x"}, "lab", Context()) is None       # no subject
    ctx = Context(medications={"m1": "Heparin"})
    med = {"resourceType": "MedicationAdministration", "id": "ma1", "subject": {"reference": "Patient/A"},
           "medicationReference": {"reference": "Medication/m1"}, "effectiveDateTime": "2150-01-03"}
    r = row_for(med, "med_admin", ctx)
    assert r[4] == "Heparin" and r[8] == "2150-01-03T00:00:00"


def test_drug_code_resolves_to_name(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO events VALUES ('A','MedicationAdministration','a9','med_admin','Sodium Chloride 0.9%',"
                "1000,NULL,'mL','2150-01-04T10:00:00',NULL,NULL,NULL,'{\"codes\": [\"NS1000\"]}')")
    con.commit()
    t = PatientTools("A", db)
    r = t.get_values("latest", ["NS1000"])
    assert r["concepts"]["NS1000"]["match"] == "code" and r["rows"][0]["value_num"] == 1000
    assert not PatientTools("B", db).exists(["NS1000"])["exists"]                       # code of A only


# ---- dev run 2026-12-15: false zeros from unmatched names, "first" read from newest-first lists, date arithmetic

def test_unmatched_concept_is_not_absence(db):
    t = PatientTools("A", db)
    r = t.get_values("count", ["prescriptions"], kind="lab")
    assert r["unmatched"] == ["prescriptions"] and "not evidence of absence" in r["note"]
    e = t.exists(["warfarin"])                       # B's drug: unmatched for A, still not "exists"
    assert e["exists"] is False and e["unmatched"] == ["warfarin"]
    assert "unmatched" not in t.get_values("count", ["hemoglobin"])          # a matched name has no flag
    assert t.get_values("count", kind="lab")["count"] == 4                     # without concepts: every lab event


def test_list_events_order(db):
    t = PatientTools("A", db)
    assert t.list_events("lab", limit=1)["rows"][0]["time_local"].startswith("2150-01-03")
    o = t.list_events("lab", limit=1, order="oldest")
    assert o["rows"][0]["time_local"].startswith("2150-01-01") and o["order"] == "oldest"
    with pytest.raises(ToolError):
        t.list_events("lab", order="sideways")


def test_relative_window(db):
    t = PatientTools("A", db)
    # 2 days before 2150-01-03 is 2150-01-01: all three hemoglobins
    assert t.get_values("count", ["hemoglobin"], window={"ref": "2150-01-03", "from_ago": "2d"})["count"] == 3
    assert t.get_values("count", ["hemoglobin"], window={"ref": "2150-01-03", "from_ago": "1d"})["count"] == 2
    # months and years, and "to" offsets ("until yesterday")
    assert t.get_values("count", ["hemoglobin"], window={"ref": "2150-02-03", "from_ago": "1m"})["count"] == 1
    assert t.get_values("count", ["hemoglobin"], window={"ref": "2150-01-03", "to_ago": "1d"})["count"] == 2
    assert t.get_values("count", ["hemoglobin"], window={"ref": "2151-01-03", "from_ago": "1y"})["count"] == 1
    r = t.get_values("count", ["hemoglobin"], window={"ref": "2150-01-03", "from_ago": "2d"})
    assert r["window"]["from"] == "2150-01-01"                                 # the computed edge is reported
    with pytest.raises(ToolError):
        t.get_values("count", ["hemoglobin"], window={"from_ago": "2d"})       # an offset needs a reference date
    with pytest.raises(ToolError):
        t.get_values("count", ["hemoglobin"], window={"ref": "2150-01-03", "from_ago": "two days"})
