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
        return next(it, turns[-1])   # a model that keeps giving its last answer
    chat.seen = seen
    return chat


EV = {"E1": json.dumps({"concept": "Hemoglobin", "value_num": 12.4, "time_local": "2150-01-03T08:15:00"})}


def test_verifier_accepts_grounded_and_rejects_planted():
    assert verify("Answer: 12.4 g/dL on 2150-01-03 at 08:15 [E1].", EV, []).ok
    assert not verify("Answer: 12.8 g/dL [E1].", EV, []).ok                       # wrong value
    assert not verify("Answer: 12.4 g/dL [E7].", EV, []).ok                       # invented handle
    assert verify("Answer: 12.4 g/dL.", EV, []).ok                                # uncited, bound to the record holding it
    assert not verify("Answer: 12.6 g/dL.", EV, []).ok                            # uncited and in no record
    assert not verify("Answer: 2150-01-04 08:15 [E1].", EV, []).ok                # wrong date
    assert not verify("Answer: 2150-01-03 08:16 [E1].", EV, []).ok                # wrong minute
    assert verify("Answer: 3.", EV, [{"count": 3}]).ok                            # computed count
    assert verify("Answer: 12 g/dL [E1].", EV, []).ok                             # rounded to stated precision


def test_verifier_absence_needs_empty_search():
    assert not verify("Answer: No.", {}, [], None).ok                               # no search at all
    assert verify("Answer: No.", {}, [{"count": 0}], lambda: 0).ok                  # empty over all kinds
    v = verify("Answer: Not in this record.", {}, [{"count": 0}], lambda: 4)        # other kinds have records
    assert not v.ok and v.absence_claim













# ---- provenance binding (dev run 2026-12-15: 13 correct answers rejected by the verifier, 20 wrong ones caught)

K = {"E1": json.dumps({"concept": "Potassium", "value_num": 4.3, "unit": "mEq/L", "time_local": "2145-12-09T03:46:00"}),
     "E2": json.dumps({"concept": "Potassium", "value_num": 3.9, "unit": "mEq/L", "time_local": "2145-12-01T05:00:00"})}
CALL_LATEST = {"tool": "get_values", "args": {"agg": "latest", "concepts": ["potassium"]}, "handles": ["E1"]}
CALL_FIRST = {"tool": "get_values", "args": {"agg": "first", "concepts": ["potassium"]}, "handles": ["E2"]}


def test_query_parameters_are_not_claims():
    q = "Reference date: 2146-08-01. In 2146, how many diagnoses did the patient have since 563 days ago?"
    a = "Answer: 3. Since 563 days before 2146-08-01, in 2146, the patient had 3 diagnoses."
    assert verify(a, {}, [{"count": 3}], question=q).ok
    # a window edge the agent itself passed to a tool is a parameter too
    calls = [{"tool": "get_values", "args": {"agg": "count", "window": {"from": "2153-01-01", "to": "2153-12-31"}},
              "handles": []}]
    assert verify("Answer: 19 prescriptions between 2153-01-01 and 2153-12-31.", {}, [{"count": 19}], calls=calls).ok
    # but a date that is neither a parameter nor in any record is still rejected
    assert not verify("Answer: 3, the last on 2146-05-05.", {}, [{"count": 3}], question=q).ok


def test_bindings_are_recorded():
    v = verify("Answer: 4.3 mEq/L on 2145-12-09 03:46.", K, [], calls=[CALL_LATEST], question="What was the last potassium?")
    assert v.ok
    b = {x["value"]: x for x in v.bindings}
    assert b["4.3"]["source"] == "record" and b["4.3"]["handles"] == ["E1"]
    assert b["2145-12-09 03:46"]["handles"] == ["E1"]


def test_timestamps_keep_their_minutes():
    assert not verify("Answer: 4.3 mEq/L on 2145-12-09 03:47.", K, []).ok
    assert not verify("Answer: 4.3 mEq/L on 2145-12-01 03:46.", K, []).ok          # day of one record, time of another
    assert verify("Answer: 4.3 mEq/L on 2145-12-09.", K, []).ok                    # a date without time is fine
    assert verify("Answer: 4.3 mEq/L, measured on 2145-12-09 at 03:46.", K, []).ok  # separate clock time
    # a clock is paired with a date only when the sentence has one date (no invented date-time pairs)
    assert verify("Answer: on 2145-12-01 and 2145-12-09, the first at 05:00.", K, []).ok


def test_numbers_inside_units_and_plain_messages():
    ev = {"E1": json.dumps({"concept": "Furosemide", "value_text": "40mg IV", "time_local": "2142-01-01T09:00:00"})}
    assert verify("Answer: 40 mg [E1].", ev, []).ok
    v = verify("Answer: 80 mg [E1].", ev, [])
    assert not v.ok and any("80" in p and "E+" not in p for p in v.problems)
    assert not verify("Answer: 40 mg [E1].", {"E1": json.dumps({"concept": "FURO40I"})}, []).ok   # a code is not a dose


def test_intent_first_vs_latest():
    calls = [CALL_LATEST, CALL_FIRST]
    assert verify("Answer: 3.9 mEq/L.", K, [], calls=calls, question="What was the first potassium since 2145-11?").ok
    v = verify("Answer: 4.3 mEq/L.", K, [], calls=calls, question="What was the first potassium since 2145-11?")
    assert not v.ok and any("latest" in p for p in v.problems)
    v = verify("Answer: 3.9 mEq/L.", K, [], calls=calls, question="What was the most recent potassium?")
    assert not v.ok and any("first" in p for p in v.problems)
    # no stated intent: either is accepted
    assert verify("Answer: 4.3 mEq/L.", K, [], calls=calls, question="What potassium value was recorded?").ok


def test_exists_times_are_computed_results():
    agg = [{"count": 5, "first_time": "2146-02-03T10:00:00", "last_time": "2146-11-30T08:00:00"}]
    assert verify("Answer: Yes, first documented on 2146-02-03.", {}, agg).ok


# ---- agent level, typed final answer (the model references tool results; code renders the answer)

def fa(**args):
    return call("final_answer", **args)


def test_agent_answers_with_citation(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    fa(kind="value", call="C1", rows=["E1"], field="value"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("What was the last hemoglobin?")
    assert not out["abstained"] and out["answer"] == "Answer: 12.4 g/dL [E1]"
    assert out["citation_map"]["E1"] == "a2" and out["context_resource_ids"] == ["a2"]
    assert not any("pat-aaaa" in json.dumps(msgs) for msgs in chat.seen)                  # id never sent to the LLM
    assert all("patient_id" not in json.dumps(t) for t in out["agent_steps"])


def test_agent_corrects_then_passes(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    fa(kind="value", call="C1", rows=["E9"], field="value"),            # planted invented handle
                    fa(kind="value", call="C1", rows=["E1"], field="value"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Last hemoglobin?")
    assert not out["abstained"] and out["verifier"][0]["ok"] is False and out["verifier"][1]["ok"]
    assert "rejected" in chat.seen[-1][-1]["content"]


def test_agent_abstains_after_failed_correction(db):
    chat = scripted(call("get_values", agg="latest", concepts=["hemoglobin"]),
                    fa(kind="value", call="C1", rows=["E9"], field="value"), fa(kind="value", call="C1", rows=["E9"], field="value"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Last hemoglobin?")
    assert out["abstained"] and out["answer"] == ABSTAIN_TEXT and out["abstain_reason"] == "failed_validation"


def test_agent_absence_rechecked_over_all_kinds(db):
    # the model searches only microbiology for heparin and says "no"; heparin is a prescription
    chat = scripted(call("exists", concepts=["heparin"], kind="micro_test"), fa(kind="boolean", call="C1"),
                    call("exists", concepts=["heparin"]), fa(kind="boolean", call="C2"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Was heparin ever given?")
    assert any("other record kinds" in p for p in out["verifier"][0]["problems"])
    assert not out["abstained"] and out["answer"] == "Answer: Yes."


def test_agent_step_cap_and_injected_patient_arg(db):
    many = [call("get_values", agg="count", concepts=["hemoglobin"], patient_id="pat-bbbb")] * 4   # planted cross-patient arg
    chat = scripted(*many, fa(kind="cannot_determine"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("How many hemoglobin tests did patient B have?")
    assert out["tool_errors"] == 4 and out["abstained"] and out["context_resource_ids"] == []
    assert len(chat.seen) == 5                                                             # 4 steps + final


def test_kind_only_absence_is_not_widened(db):
    # no ED visit: the kind itself is the claim's scope; other kinds' records are irrelevant
    chat = scripted(call("exists", kind="encounter_ed"), fa(kind="not_in_record", call="C1"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Did the patient visit the ED?")
    assert not out["abstained"] and out["answer"] == "Answer: Not in this record."


def test_empty_list_events_gives_a_derived_no(db):
    chat = scripted(call("list_events", kind="procedure"), fa(kind="boolean", call="C1"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("Did the patient have any procedure?")
    assert not out["abstained"] and out["answer"] == "Answer: No."


def test_identical_repeat_call_is_memoised(db):
    t = PatientTools("pat-aaaa", db)
    c = call("get_values", agg="latest", concepts=["hemoglobin"])
    chat = scripted(c, c, c, fa(kind="value", call="C1", rows=["E1"], field="value"))
    out = RecordAgent(t, chat).answer("What was the last hemoglobin?")
    assert len(t.calls) == 1 and not out["abstained"]
    assert sum(1 for s in out["agent_steps"] if s.get("repeat")) == 2


def test_unmatched_concept_cannot_support_absence_or_count(db):
    chat = scripted(call("get_values", agg="count", concepts=["zorbatrol"], kind="med_request"),
                    fa(kind="count", call="C1"), fa(kind="not_in_record", call="C1"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("How many zorbatrol orders?")
    assert out["abstained"]
    assert any("matched no record name" in p for p in out["verifier"][0]["problems"])


def test_first_from_a_newest_first_list_is_rejected(db):
    chat = scripted(call("list_events", kind="lab", limit=1), fa(kind="value", call="C1", rows=["E1"], field="value"),
                    fa(kind="value", call="C1", rows=["E1"], field="value"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("What was the first lab value?")
    assert out["abstained"] and any("first" in p for p in out["verifier"][0]["problems"])
    chat = scripted(call("list_events", kind="lab", limit=1, order="oldest"), fa(kind="value", call="C1", rows=["E1"], field="value"))
    out = RecordAgent(PatientTools("pat-aaaa", db), chat).answer("What was the first lab value?")
    assert not out["abstained"] and out["answer"].startswith("Answer: 10.1")

