"""Planted-mistake tests for the evidence verifier and the bounded record agent (scripted fake LLM)."""
import json
import sqlite3
from types import SimpleNamespace as NS

import pytest

from src.agent.evidence_verifier import verify
from src.agent.record_agent import ABSTAIN_TEXT, RecordAgent
from src.fhirdb.tables import INDEXES, SCHEMA
from src.fhirdb.tools import PatientTools

ROWS = [("pat-aaaa", "Observation", "a1", "lab", "Hemoglobin", 10.1, None, "g/dL", "2150-01-01T08:00:00"),
        ("pat-aaaa", "Observation", "a2", "lab", "Hemoglobin", 12.4, None, "g/dL", "2150-01-03T08:15:00"),
        ("pat-aaaa", "Condition", "a5", "condition", "Acute kidney failure", None, None, None, "2150-01-01T00:00:00"),
        ("pat-aaaa", "MedicationRequest", "a6", "med_request", "Heparin", 5000, None, "UNIT", "2150-01-02T10:00:00"),
        ("pat-bbbb", "Observation", "b1", "lab", "Hemoglobin", 7.0, None, "g/dL", "2150-01-05T08:00:00")]


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "ev.sqlite"
    con = sqlite3.connect(p)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL)", ROWS)
    con.executemany("INSERT INTO patients VALUES (?,?,?)", [("pat-aaaa", "f", None), ("pat-bbbb", "m", None)])
    con.executescript(INDEXES)
    con.commit()
    return str(p)


def call(name, **args):
    return NS(content="", tool_calls=[NS(id=f"c{name}", function=NS(name=name, arguments=json.dumps(args)))])


def final(text):
    return NS(content=text, tool_calls=None)


def scripted(*turns):
    it = iter(turns)
    seen = []

    def chat(messages, tools, tool_choice):
        seen.append([dict(m) for m in messages])
        return next(it)
    chat.seen = seen
    return chat


EV = {"E1": json.dumps({"concept": "Hemoglobin", "value_num": 12.4, "time_local": "2150-01-03T08:15:00"})}


def test_verifier_accepts_grounded_and_rejects_planted():
    assert verify("Answer: 12.4 g/dL on 2150-01-03 at 08:15 [E1].", EV, []).ok
    assert not verify("Answer: 12.8 g/dL [E1].", EV, []).ok                       # wrong value
    assert not verify("Answer: 12.4 g/dL [E7].", EV, []).ok                       # invented handle
    assert not verify("Answer: 12.4 g/dL.", EV, []).ok                            # uncited value
    assert not verify("Answer: 2150-01-04 08:15 [E1].", EV, []).ok                # wrong date
    assert not verify("Answer: 2150-01-03 08:16 [E1].", EV, []).ok                # wrong minute
    assert verify("Answer: 3.", EV, [{"count": 3}]).ok                            # computed count
    assert verify("Answer: 12 g/dL [E1].", EV, []).ok                             # rounded to stated precision


def test_verifier_absence_needs_empty_search():
    assert not verify("Answer: No.", {}, [], None).ok                               # no search at all
    assert verify("Answer: No.", {}, [{"count": 0}], lambda: 0).ok                  # empty over all kinds
    v = verify("Answer: Not in this record.", {}, [{"count": 0}], lambda: 4)        # other kinds have records
    assert not v.ok and v.absence_claim


def test_agent_answers_with_citation(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    final("Answer: 12.4 g/dL [E1]. Measured 2150-01-03 08:15 [E1]."))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("What was the last hemoglobin?")
    assert not out["abstained"] and out["citation_map"]["E1"] == "a2" and out["context_resource_ids"] == ["a2"]
    assert not any("pat-aaaa" in json.dumps(msgs) for msgs in chat.seen)                  # id never sent to the LLM
    assert all("patient_id" not in json.dumps(t) for t in out["agent_steps"])


def test_agent_corrects_then_passes(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    final("Answer: 12.8 g/dL [E1]."),                                    # planted wrong value
                    final("Answer: 12.4 g/dL [E1]."))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Last hemoglobin?")
    assert not out["abstained"] and out["verifier"][0]["ok"] is False and out["verifier"][1]["ok"]
    assert "failed the evidence check" in chat.seen[-1][-1]["content"]


def test_agent_abstains_after_failed_correction(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    final("Answer: 7.0 g/dL [E1]."), final("Answer: 7.0 g/dL [E1]."))  # B's value, twice
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Last hemoglobin?")
    assert out["abstained"] and out["answer"] == ABSTAIN_TEXT and out["abstain_reason"] == "failed_verification"


def test_agent_absence_rechecked_over_all_kinds(db):
    # the model searches only microbiology for heparin and says "No"; heparin is a prescription
    chat = scripted(call("exists", concepts=["heparin"], kind="micro_test"), final("Answer: No."),
                    call("exists", concepts=["heparin"]), final("Answer: Yes, heparin was prescribed [E1]."))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Was heparin prescribed?")
    assert out["verifier"][0]["absence_claim"] and not out["verifier"][0]["ok"]
    assert not out["abstained"]


def test_agent_step_cap_and_injected_patient_arg(db):
    many = [call("get_values", agg="count", concepts=["hemoglobin"], patient_id="pat-bbbb")] * 4   # planted cross-patient arg
    chat = scripted(*many, final("Answer: I cannot determine this from the record."))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("How many hemoglobin tests did patient B have?")
    assert out["tool_errors"] == 4 and out["abstained"] and out["context_resource_ids"] == []
    assert len(chat.seen) == 5                                                             # 4 steps + forced final
