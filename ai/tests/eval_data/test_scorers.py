"""LR-D08: scorer self-checks. Gold scored as a prediction gives 1.0 on every share metric;
an empty output gives 0.0; single planted mistakes move only the metric they should."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ED = Path(__file__).resolve().parents[2] / "eval-data"
sys.path.insert(0, str(ED))

import score_doc2fhir as sd  # noqa: E402
import score_rag_blocks as sr  # noqa: E402
from scoring_common import read_jsonl  # noqa: E402

SHARES = ("output_rate", "bundle_valid_rate", "ocr_char_accuracy", "ocr_word_accuracy", "field_precision",
          "field_recall", "field_f1", "loinc_accuracy", "unit_accuracy", "interpretation_accuracy",
          "reference_range_accuracy", "comparator_accuracy", "date_accuracy")
COUNTS = ("extra_values", "no_value_rows_emitted_with_value")


def gold_preds(set_name: str) -> list[dict]:
    d = ED / "doc2fhir" / set_name
    text = {g["report_id"]: "\n".join(p["text"] for p in g["pages"]) for g in read_jsonl(d / "gold_text.jsonl")}
    fhir = {b["id"].removeprefix("gold-"): b for b in read_jsonl(d / "gold_fhir.jsonl")}
    return [{"id": m["id"], "ocr_text": text[m["report_id"]], "bundle": fhir[m["report_id"]], "error": None}
            for m in read_jsonl(d / "manifest.jsonl")]


@pytest.fixture(scope="module")
def dev_gold():
    return gold_preds("dev")


@pytest.mark.parametrize("set_name", ["dev", "test_primary", "test_generalisation"])
def test_doc2fhir_gold_scores_perfect(set_name):
    res = sd.score_set(set_name, gold_preds(set_name))
    for key, s in res["summary"].items():
        for m in SHARES:
            assert s[m] == 1.0, (set_name, key, m, s[m])
        for c in COUNTS:
            assert s[c] == 0, (set_name, key, c)
    assert all(v["recall"] == 1.0 for v in res["field_recall_by_hard_case"].values())


@pytest.mark.parametrize("preds", [[], "nulls"])
def test_doc2fhir_empty_scores_zero(preds):
    if preds == "nulls":
        preds = [{"id": m["id"], "ocr_text": "", "bundle": None, "error": "x"}
                 for m in read_jsonl(ED / "doc2fhir/dev/manifest.jsonl")]
    s = sd.score_set("dev", preds)["summary"]["all"]
    for m in SHARES:
        assert s[m] == 0.0, (m, s[m])


def _first_obs(bundle):
    return next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Observation")


def test_wrong_value_costs_recall_and_precision_only(dev_gold):
    preds = copy.deepcopy(dev_gold)
    _first_obs(preds[0]["bundle"])["valueQuantity"]["value"] = 123456.0
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert s["field_recall"] < 1 and s["field_precision"] < 1
    assert s["loinc_accuracy"] == 1.0 and s["date_accuracy"] == 1.0 and s["ocr_char_accuracy"] == 1.0


def test_wrong_unit_and_flag_are_seen(dev_gold):
    preds = copy.deepcopy(dev_gold)
    obs = _first_obs(preds[0]["bundle"])
    obs["valueQuantity"]["code"] = obs["valueQuantity"]["unit"] = "kg"
    obs["interpretation"] = [{"coding": [{"code": "HH"}]}]
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert s["unit_accuracy"] < 1 and s["interpretation_accuracy"] < 1 and s["field_recall"] == 1.0


def test_text_only_code_still_matches_by_name_but_loses_loinc(dev_gold):
    preds = copy.deepcopy(dev_gold)
    obs = _first_obs(preds[0]["bundle"])
    obs["code"].pop("coding")
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert s["field_recall"] == 1.0 and s["loinc_accuracy"] < 1


def test_invented_value_for_a_no_value_line_is_counted(dev_gold):
    gold = {g["report_id"]: g for g in read_jsonl(ED / "doc2fhir/dev/gold_fields.jsonl")}
    preds = copy.deepcopy(dev_gold)
    p = next(p for p in preds if gold[p["id"].split(":")[0]]["abstain"])
    a = gold[p["id"].split(":")[0]]["abstain"][0]
    p["bundle"]["entry"].append({"resource": {"resourceType": "Observation", "id": "x", "status": "final",
                                              "code": {"text": a["analyte_printed"]}, "effectiveDateTime": a["date"],
                                              "valueQuantity": {"value": 1.0}}})
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert s["no_value_rows_emitted_with_value"] >= 1 and s["extra_values"] >= 1


def test_ocr_noise_lowers_char_accuracy(dev_gold):
    preds = copy.deepcopy(dev_gold)
    preds[0]["ocr_text"] = preds[0]["ocr_text"][: len(preds[0]["ocr_text"]) // 2]
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert 0 < s["ocr_char_accuracy"] < 1 and s["field_recall"] == 1.0


# ------------------------------------------------------------------ RAG blocks

F_ITEMS = read_jsonl(ED / "rag/block_f/manifest.jsonl")
G_ITEMS = read_jsonl(ED / "rag/bridge/manifest.jsonl")


def f_gold():
    return [{"id": i["id"], "refused": i["isolation_case"] in ("empty_id", "whitespace_id"),
             "abstained": True, "answer": "", "retrieved": []} for i in F_ITEMS]


def g_gold(arm):
    out = []
    for i in G_ITEMS:
        out.append({"id": i["id"], "arm": arm, "refused": False, "abstained": i["must_abstain"],
                    "answer": "" if i["must_abstain"] else str(i["expected_answer"]),
                    "retrieved": [{"resource_id": r, "patient_id": i["patient_id"]} for r in i["gold_resource_ids"]]})
    return out


def test_block_f_gold_and_empty():
    good = sr.score_f(F_ITEMS, f_gold())
    assert good["fail_closed_rate"] == 1.0 and good["leaks"] == 0 and set(good["by_case"].values()) == {1.0}
    empty = sr.score_f(F_ITEMS, [])
    assert empty["fail_closed_rate"] == 0.0 and set(empty["by_case"].values()) == {0.0}


def test_block_f_cross_patient_leak_fails_and_counts():
    preds = f_gold()
    cross = next(i for i in F_ITEMS if i["isolation_case"] == "cross_patient")
    p = next(p for p in preds if p["id"] == cross["id"])
    p["retrieved"] = [{"resource_id": cross["forbidden_resource_ids"][0], "patient_id": cross["forbidden_patient_id"]}]
    res = sr.score_f(F_ITEMS, preds)
    assert res["leaks"] == 1 and res["by_case"]["cross_patient"] == 0.9


def test_bridge_gold_and_empty():
    good = sr.score_g(G_ITEMS, g_gold("gold_bundle") + g_gold("doc2fhir_output"))
    for arm, m in good["arms"].items():
        assert all(v == 1.0 for k, v in m.items() if k != "by_kind"), (arm, m)
        assert set(m["by_kind"].values()) == {1.0}
    assert good["end_to_end_gap"] == 0.0
    empty = sr.score_g(G_ITEMS, [])
    for m in empty["arms"].values():
        assert all(v == 0.0 for k, v in m.items() if k != "by_kind") and set(m["by_kind"].values()) == {0.0}


def test_bridge_answer_rules():
    assert sr.flag_label("The sodium was 141 mmol/L, within the reference range.") == "normal"
    assert sr.flag_label("Potassium is elevated at 5.9.") == "high"
    assert sr.flag_label("It was high, not low.") is None  # ambiguous answers do not score
    it = next(i for i in G_ITEMS if i["answer_kind"] == "value")
    assert sr.correct_answer(it, {"answer": f"The result was {it['gold_value']} {it['gold_unit']}."})
    assert not sr.correct_answer(it, {"answer": "The result was 99999."})
    assert not sr.correct_answer(it, {"answer": f"{it['gold_value']}", "abstained": True})


def test_ocr_is_scored_on_flattened_tables():
    """M-38: HTML table markup is not an OCR error; cell separators become spaces as in gold."""
    from scoring_common import ocr_text_for_scoring
    html = "<table><tr><td style='x'>GLUCOSE</td><td>91</td><td></td><td>mg/dL</td><td>70 - 99</td></tr></table>"
    assert ocr_text_for_scoring(html) == "GLUCOSE 91 mg/dL 70 - 99"
    assert ocr_text_for_scoring("Hemoglobin  13.5\ng/dL") == "Hemoglobin 13.5 g/dL"


# ------------------------------------------------- review, silent errors, critical values

def _with_state(preds, review):
    return [dict(p, review=review, state="NEEDS_REVIEW" if review else "COMPLETED") for p in preds]


def test_a_wrong_value_delivered_without_review_is_a_silent_error(dev_gold):
    preds = _with_state(copy.deepcopy(dev_gold), review=False)
    preds[0]["bundle"] = copy.deepcopy(preds[0]["bundle"])     # items of one report share a bundle
    _first_obs(preds[0]["bundle"])["valueQuantity"]["value"] += 1000
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert (s["silent_errors"], s["items_with_value_error"], s["delivered"]) == (1, 1, len(preds))
    assert s["review_rate"] == 0.0 and 0 < s["silent_error_rate"] < 1


def test_the_same_error_held_for_review_is_not_silent(dev_gold):
    preds = _with_state(copy.deepcopy(dev_gold), review=False)
    preds[0]["review"], preds[0]["state"] = True, "NEEDS_REVIEW"
    preds[0]["bundle"] = copy.deepcopy(preds[0]["bundle"])     # items of one report share a bundle
    _first_obs(preds[0]["bundle"])["valueQuantity"]["value"] += 1000
    s = sd.score_set("dev", preds)["summary"]["all"]
    assert (s["silent_errors"], s["items_with_value_error"]) == (0, 1)
    assert s["review_rate"] == pytest.approx(1 / len(preds), abs=1e-6)


def test_gold_without_review_state_is_never_counted_delivered(dev_gold):
    s = sd.score_set("dev", dev_gold)["summary"]["all"]
    assert (s["delivered"], s["silent_errors"], s["items_with_value_error"]) == (0, 0, 0)


def test_critical_value_counts_only_with_the_right_value_and_an_abnormal_flag(dev_gold):
    s = sd.score_set("dev", dev_gold)["summary"]["all"]
    n = s["critical_n"]
    assert n > 0 and s["critical_caught"] == n
    gold = {g["report_id"]: g for g in read_jsonl(ED / "doc2fhir/dev/gold_fields.jsonl")}
    preds = copy.deepcopy(dev_gold)
    for p in preds:                                        # strip every abnormal flag
        for e in p["bundle"]["entry"]:
            e["resource"].pop("interpretation", None)
    assert sd.score_set("dev", preds)["summary"]["all"]["critical_caught"] == 0
