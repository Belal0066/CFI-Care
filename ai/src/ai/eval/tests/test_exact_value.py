"""Planted-mistake tests for the exact-value extractor (METRICS_v2 section 7)."""
import json

import pytest

from eval.exact_value import Vocab, clean, find_datetimes, gold_drugs, score

VOCAB = Vocab({
    "lab": ["Glucose", "Glucose, Urine", "RDW", "Creatinine", "GRAM STAIN"],
    "procedure": ["Chest X-Ray", "Triage: emergency center (procedure)"],
    "specimen": ["Blood", "Urine"], "careunit": ["Emergency Department", "Med/Surg/Trauma"],
    "diagnosis": ["Pure hypercholesterolemia", "Dehydration", "Acute kidney failure, unspecified"],
    "organism": ["YEAST", "STAPH AUREUS COAG +"], "micro_test": ["Blood Culture, Routine"],
    "output": ["Foley"], "admission_type": ["Patient encounter procedure"], "sex": [],
    "drug_alias_groups": [["00056017075", "WARF2", "Warfarin"], ["00121054410", "DOCU100L", "Docusate Sodium"],
                          ["00000000001", "HEPA5I", "Heparin"]],
    "drug_names": ["Warfarin", "Docusate Sodium", "Heparin", "Ondansetron", "0.9% Sodium Chloride", "HYDROmorphone"],
    "drug_mixes": {},
})
T = lambda typ, **kw: {"answer_type": typ, **kw}
CONF = "\n\n---\n**Confidence:** 0.91 (retrieval 0.8)"


def s(answer, gold, spec, tmpl="x"):
    return score(answer, gold, spec, tmpl, VOCAB)


CASES = [
    # (answer, gold, spec, template, expected_correct)
    ("The patient had 7 hospital visits.", [7], T("count"), "x", 1),
    ("The patient had 8 hospital visits.", [7], T("count"), "x", 0),                       # planted: off by one
    ("Patient 10002430 had 2 ICU stays.", [2], T("count"), "x", 1),                        # subject id ignored
    ("On 2150-03-04 the patient was seen twice.", [2], T("count"), "x", 1),                # date ignored, word
    ("The patient has not had any ICU visits.", [0], T("count"), "x", 1),
    ("Yes, warfarin was prescribed.", [True], T("boolean"), "x", 1),
    ("No, there is no record of it.", [True], T("boolean"), "x", 0),                       # planted: flipped
    ("The patient has never been diagnosed with it.", [False], T("boolean"), "x", 1),
    ("The most recent glucose was 38.30 mg/dL.", [38.3], T("number", precision="gold"), "x", 1),
    ("The most recent value was 38.27.", [38.3], T("number", precision="gold"), "x", 1),   # rounds to gold
    ("The most recent value was 38.4.", [38.3], T("number", precision="gold"), "x", 0),    # planted
    ("The latest value, on 2155-01-09 18:49, was 73.", [73], T("number", precision="gold"), "x", 1),
    ("The dose was 1,000 mg.", [1000], T("number", precision="gold"), "x", 1),
    ("The weight was 154 lb.", [70, "kg"], T("quantity", precision="gold"), "x", 1),        # UCUM conversion
    ("The weight was 160 lb.", [70, "kg"], T("quantity", precision="gold"), "x", 0),        # planted
    ("The weight was 70.3 kg.", [70.3], T("quantity", precision="gold"), "x", 1),
    ("It was on 2155-01-09 at 18:49.", ["2155-01-09T18:49:00-05:00"], T("timestamp", precision="minute"), "x", 1),
    ("It was on January 9, 2155 at 6:49 PM.", ["2155-01-09T18:49:00-05:00"], T("timestamp", precision="minute"), "x", 1),
    ("It was at 18:49 on 2155-01-09.", ["2155-01-09T18:49:00-05:00"], T("timestamp", precision="minute"), "x", 1),
    ("It was on 2155-01-09 at 18:50.", ["2155-01-09T18:49:00-05:00"], T("timestamp", precision="minute"), "x", 0),  # planted
    ("It was on 2155-01-09.", ["2155-01-09T18:49:00-05:00"], T("timestamp", precision="minute"), "x", 0),  # minute needed
    ("It was on 2111-11-15.", ["2111-11-15T00:00:00-05:00"], T("timestamp", precision="minute"), "x", 1),  # midnight = date
    ("Born 2062-02-12.", ["2062-02-12"], T("timestamp", precision="date"), "x", 1),
    ("It began on 2116-06-27 08:00.", [{"start": "2116-06-27T08:00:00-04:00", "end": "2116-06-28T00:00:00-04:00"}],
     T("timestamp", precision="minute"), "x", 1),
    ("The most recent lab test was Glucose.", ["Glucose"], T("name"), "lab-name", 1),
    ("The most recent lab test was Glucose, Urine.", ["Glucose"], T("name"), "lab-name", 0),  # planted: longer name
    ("The most recent lab test was RDW, after Creatinine.", ["RDW"], T("name"), "lab-name", 0),  # planted: extra name
    ("It was a GRAM STAIN.", ["GRAM STAIN"], T("name"), "lab-name", 1),
    ("The procedure was Triage: emergency center.", ["Triage: emergency center (procedure)"], T("name"), "procedure-name", 1),
    ("The patient is a woman.", ["female"], T("name"), "patient-gender", 1),
    ("The patient is male.", ["female"], T("name"), "patient-gender", 0),                  # planted
    ("Warfarin was prescribed.", ["00056017075", "WARF2", "Warfarin"], T("drug"), "drug-name", 1),
    ("The order was WARF2.", ["00056017075", "WARF2", "Warfarin"], T("drug"), "drug-name", 1),   # alias
    ("Heparin was prescribed.", ["00056017075", "WARF2", "Warfarin"], T("drug"), "drug-name", 0),  # planted
    ("Warfarin and heparin were prescribed.", ["00056017075", "WARF2", "Warfarin"], T("drug"), "drug-name", 0),  # extra drug
    ("Ondansetron was prescribed.", ["Ondansetron"], T("drug"), "drug-name", 1),
    ("HYDROmorphone in 0.9% Sodium Chloride was given.",
     ["HYDROmorphone--HYDR20/100NS--61553020648_0.9% Sodium Chloride--NS100H"], T("drug"), "drug-name", 1),
    ("Diagnoses:\n- Pure hypercholesterolemia\n- Dehydration", ["Pure hypercholesterolemia", "Dehydration"],
     T("list", list_item="name"), "diagnosis-name", 1),
    ("Diagnoses:\n- Pure hypercholesterolemia", ["Pure hypercholesterolemia", "Dehydration"],
     T("list", list_item="name"), "diagnosis-name", 0),                                      # planted: missing item
    ("Admitted 2155-05-08 17:05.", ["2155-05-08T17:05:00-04:00"], T("list", list_item="timestamp", precision="minute"),
     "list-admission-times", 1),
]


@pytest.mark.parametrize("answer,gold,spec,tmpl,want", CASES)
def test_planted(answer, gold, spec, tmpl, want):
    got = s(answer + CONF, gold, spec, tmpl)          # the confidence block must never be read
    assert got["correct"] == want, got


def test_partial_list_f1():
    got = s("Pure hypercholesterolemia", ["Pure hypercholesterolemia", "Dehydration"],
            T("list", list_item="name"), "diagnosis-name")
    assert got["correct"] == 0 and abs(got["f1"] - 2 / 3) < 1e-9


@pytest.mark.parametrize("answer,status", [
    ("I don't have enough verified evidence in this patient's record to answer that confidently.", "abstained"),
    ("I couldn't find relevant data in this patient's record for that question.", "abstained"),
    ("Error generating the answer: timeout", "error"),
    ("", "no_value"),
    ("The record shows several encounters.", "no_value"),
])
def test_non_answers_are_wrong(answer, status):
    got = s(answer, [3], T("count"))
    assert got["status"] == status and got["correct"] == 0


def test_answer_line_wins_over_prose():
    got = s("The patient had 2 visits in 2150 and 3 in 2151.\nAnswer: 5", [5], T("count"))
    assert got["correct"] == 1


def test_confidence_and_citations_do_not_leak_numbers():
    got = s("Glucose was 73 [R1] [Observation/3f2a]." + CONF, [73], T("number", precision="gold"))
    assert got["correct"] == 1 and clean("x [12] y") == "x y"


def test_gold_drug_grouping():
    g = gold_drugs(["00056017075", "WARF2", "Warfarin", "Ondansetron"])
    assert [d["id"] for d in g] == ["warfarin", "ondansetron"]


def test_dates_are_not_numbers():
    assert [d[2] for d in find_datetimes("on 3/14/2150 and 2150-03-15")] == [(2150, 3, 14), (2150, 3, 15)]


def test_gold_as_answer_scores_one_on_dev_shapes():
    """Every gold, written as the plainest answer, must score 1."""
    plain = [
        ([116], T("count"), "x", "116"), ([True], T("boolean"), "x", "Yes."), ([False], T("boolean"), "x", "No."),
        (["Emergency Department"], T("name"), "careunit", "Emergency Department"),
        (["Blood"], T("name"), "specimen-name", "Blood"), (["Foley"], T("name"), "output-name", "Foley"),
        (["YEAST"], T("list", list_item="name"), "organism-name", "YEAST"),
        (["2182-01-07T23:25:00-05:00"], T("timestamp", precision="minute"), "x", "2182-01-07T23:25:00-05:00"),
        ([5.4], T("number", precision="gold"), "x", "5.4"), ([88, "kg"], T("quantity", precision="gold"), "x", "88 kg"),
        (["00121054410", "DOCU100L", "Docusate Sodium"], T("drug"), "drug-name", "Docusate Sodium"),
    ]
    for gold, spec, tmpl, ans in plain:
        assert s(ans, gold, spec, tmpl)["correct"] == 1, (gold, ans)


def test_score_keeps_the_last_row_per_id(tmp_path):
    """A crashed item rerun on resume appends a second row; only the newest one is scored (as score.py does)."""
    import argparse

    from eval.exact_value import cmd_score
    w = lambda p, rows: p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    w(tmp_path / "items.jsonl", [{"id": "a", "answer": "[116]", "question_template_id": "x", "question": "q"},
                                 {"id": "b", "answer": "[5]", "question_template_id": "x", "question": "q"}])
    w(tmp_path / "rows.jsonl", [{"id": "a", "error": "mcp_search: ConnectError"}, {"id": "b", "answer": "5"},
                                {"id": "a", "answer": "116"}])
    (tmp_path / "types.json").write_text(json.dumps({"x": {**T("count"), "breakdown": "S"}}))
    (tmp_path / "vocab.json").write_text("{}")
    a = argparse.Namespace(items=tmp_path / "items.jsonl", rows=tmp_path / "rows.jsonl", types=tmp_path / "types.json",
                           vocab=tmp_path / "vocab.json", out=tmp_path / "out.jsonl")
    assert cmd_score(a) == 0
    out = [json.loads(l) for l in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert sorted((r["id"], r["status"], r["correct"]) for r in out) == [("a", "ok", 1), ("b", "ok", 1)]


# ---- dev hand check 2026-12-15: three error classes found blind on the baseline's 50 dev answers

def test_question_echo_is_not_the_answer():
    q = "Reference date: 2115-10-13. Identify the first Reticulocyte Count, Absolute since 563 days ago."
    a = ("The first measurement since 563 days prior to the reference date of 2115-10-13 is the one on 2115-10-02. "
         "The result of this test was 0.12 m/uL.")
    assert score(a, [0.12], T("number", precision="gold"), "x", Vocab({}), question=q)["correct"] == 1
    q2 = "Reference date: 2187-08-03. Give the date of the last Education Learner measurement until last month."
    a2 = "The last measurement until last month (relative to the reference date of 2187-08-03) occurred on 2187-07-30."
    r = score(a2, ["2187-07-30"], T("timestamp", precision="minute"), "x", Vocab({}), question=q2)
    assert r["correct"] == 1 and r["extracted"][0] == (2187, 7, 30)
    q3 = "How many hospital visits did the patient have in the last 8 years?"
    assert score("In the last 8 years the patient had 7 visits.", [7], T("count"), "x", Vocab({}), question=q3)["correct"] == 1


def test_echo_is_kept_when_it_is_the_only_value():
    q = "How many visits in the last 2 years?"
    assert score("2.", [2], T("count"), "x", Vocab({}), question=q)["correct"] == 1
    assert score("There were 2 visits in the last 2 years.", [2], T("count"), "x", Vocab({}), question=q)["correct"] == 1


def test_time_stated_after_the_date():
    a = ("The last time was on 2125-02-28. On this date, a Lidocaine 5% Patch was ordered. "
         "The request was authored at 02:32:06 and valid from 08:00:00 to 12:00:00.")
    spec = T("timestamp", precision="minute")
    assert score(a, ["2125-02-28T02:32:06-05:00"], spec, "x", Vocab({}))["correct"] == 1
    # a later clock after another date belongs to that date, not this one
    b = "The last time was on 2125-02-28. A different order on 2125-03-01 was at 02:32."
    assert score(b, ["2125-02-28T02:32:06-05:00"], spec, "x", Vocab({}))["correct"] == 0
    # a date with no time anywhere still fails minute precision
    assert score("It was on 2187-07-30.", ["2187-07-30T08:00:00-04:00"], spec, "x", Vocab({}))["correct"] == 0


def test_event_outside_the_asked_window_is_not_a_yes():
    a = ("Based on the provided records, the patient received a lab test for Polys on 2114-03-23. "
         "This test occurred prior to the specified start date of 04/2114. "
         "There are no records of a Polys lab test between 04/2114 and the reference date of 2116-07-05.")
    assert score(a, [False], T("boolean"), "x", Vocab({}))["correct"] == 1
    # a leading Yes/No still wins, and an in-window yes is unaffected
    y = "Yes. The patient received a Polys test on 2115-01-02, before the reference date of 2116-07-05."
    assert score(y, [True], T("boolean"), "x", Vocab({}))["correct"] == 1
    assert score("The patient received a Polys test on 2115-01-02.", [True], T("boolean"), "x", Vocab({}))["correct"] == 1
