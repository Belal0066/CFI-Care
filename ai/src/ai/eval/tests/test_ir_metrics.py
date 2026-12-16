"""Planted-mistake tests: values worked out by hand, then the same numbers from an independent library (ranx)."""
import json
import random
import sys
from collections import Counter
from math import log2
from types import SimpleNamespace

import pytest

from eval.gold_audit import answer_values, audit, evidence_type, value_in
from eval.ir_metrics import GROUPS, group_of, main, question_metrics, report, to_markdown
from eval.retrieval_wins import metrics as old_metrics

R20 = [f"d{i}" for i in range(1, 21)]


def test_values_by_hand():
    m = question_metrics(R20, ["d2", "d4", "d15", "x"])          # ranks 2, 4, 15; x never found; R = 4
    assert m["recall@5"] == 2 / 4 and m["recall@20"] == 3 / 4
    assert m["success@5"] == 0 and m["success@20"] == 0
    assert m["mrr@10"] == 1 / 2 and m["precision@20"] == 3 / 20 and m["r_precision"] == 2 / 4
    assert m["ndcg@10"] == pytest.approx((1 / log2(3) + 1 / log2(5)) / (1 + 1 / log2(3) + 1 / log2(4) + 1 / log2(5)))


def test_success_needs_every_gold_record():
    assert question_metrics(R20, ["d1", "d6"])["success@5"] == 0           # one of two is not success
    assert question_metrics(R20, ["d1", "d6"])["success@20"] == 1
    assert question_metrics(R20, ["d1", "d5"])["success@5"] == 1           # the cut includes rank 5
    assert question_metrics(R20, ["d21"])["success@20"] == 0


def test_cut_at_ten_for_mrr_and_ndcg():
    assert question_metrics(R20, ["d10"])["mrr@10"] == 1 / 10
    m = question_metrics(R20, ["d11"])
    assert m["mrr@10"] == 0 and m["ndcg@10"] == 0 and m["recall@20"] == 1


def test_short_ranking_keeps_k_in_the_denominator():
    m = question_metrics(["d1"], ["d1"])
    assert m["precision@20"] == 1 / 20 and m["ndcg@10"] == 1


def test_more_gold_than_the_cut():
    gold = [f"d{i}" for i in range(1, 31)]                                  # R = 30, ranking only 20 deep
    m = question_metrics(R20, gold)
    assert m["recall@20"] == 20 / 30 and m["success@20"] == 0 and m["ndcg@10"] == 1
    assert m["r_precision"] is None                                         # never guessed from a shorter ranking
    deep = ["z"] + [f"d{i}" for i in range(1, 30)]
    d = question_metrics(R20, gold, deep)
    assert d["r_precision"] == 29 / 30 and d["recall@20"] == m["recall@20"]     # deep is used for R-Precision only


def test_bad_input_is_refused():
    with pytest.raises(ValueError):
        question_metrics(R20, [])
    with pytest.raises(ValueError):
        question_metrics(["d1", "d1"], ["d1"])


def test_groups_cover_every_size_once():
    assert [group_of(n) for n in (1, 2, 5, 6, 20, 21, 729)] == ["1", "2-5", "2-5", "6-20", "6-20", "21+", "21+"]


def sys_(rows):
    return {q: {"gold": g, "ranking": r} for q, g, r in rows}


def test_macro_average_weights_questions_not_records():
    rep = report({"a": sys_([("q1", ["d1"], R20), ("q2", [f"x{i}" for i in range(9)] + ["d1"], R20)])})
    assert rep["primary"]["recall@5"]["a"]["mean"] == 0.55                  # (1 + 0.1) / 2, not 2 / 11
    assert rep["by_gold_records"]["1"]["n"] == 1 and rep["by_gold_records"]["6-20"]["n"] == 1
    assert rep["by_gold_records"]["2-5"] == {"n": 0, "metrics": {}} and sum(v["n"] for v in rep["by_gold_records"].values()) == 2


def test_ceiling_shows_what_is_possible():
    t = report({"a": sys_([("q", [f"d{i}" for i in range(1, 11)], R20)])})["primary"]
    assert t["recall@5"]["ceiling"] == 0.5 and t["success@5"]["ceiling"] == 0 and t["success@20"]["ceiling"] == 1


def test_systems_must_share_questions_and_gold():
    a = sys_([("q1", ["d1"], R20), ("q2", ["d2"], R20)])
    with pytest.raises(ValueError, match="same questions"):
        report({"a": a, "b": sys_([("q1", ["d1"], R20)])})
    with pytest.raises(ValueError, match="same gold"):
        report({"a": a, "b": sys_([("q1", ["d1"], R20), ("q2", ["d3"], R20)])})


def test_paired_counts_have_the_right_direction():
    a = sys_([("q1", ["d1"], ["z", "d1"]), ("q2", ["d1"], ["d1"])])
    b = sys_([("q1", ["d1"], ["d1"]), ("q2", ["d1"], ["d1"])])
    d = report({"a": a, "b": b})["paired_vs_a"]["b"]["mrr@10"]
    assert (d["better"], d["worse"]) == (1, 0)


def random_runs(n=60, seed=3):
    rng, out = random.Random(seed), []
    for i in range(n):
        pool = [f"d{j}" for j in range(60)]
        out.append((f"q{i:03d}", rng.sample(pool, rng.choice([1, 1, 1, 2, 4, 9, 20])), rng.sample(pool, 20)))
    return out


def test_same_numbers_as_ranx():
    ranx = pytest.importorskip("ranx")
    rows = random_runs()
    q = ranx.Qrels({i: {d: 1 for d in g} for i, g, _ in rows})
    r = ranx.Run({i: {d: 100 - k for k, d in enumerate(rk)} for i, _, rk in rows})
    for ours, theirs in (("recall@5", "recall@5"), ("recall@20", "recall@20"), ("mrr@10", "mrr@10"), ("ndcg@10", "ndcg@10"),
                         ("precision@20", "precision@20"), ("r_precision", "r-precision")):
        mean = sum(question_metrics(rk, g)[ours] for _, g, rk in rows) / len(rows)
        assert mean == pytest.approx(ranx.evaluate(q, r, theirs)), ours


def test_same_numbers_as_the_earlier_report():
    rows = random_runs()
    old = old_metrics([{"gold": g, "configs": {"base@20": rk}, "plan": dict.fromkeys(("types", "date_from", "concepts", "order"))}
                       for _, g, rk in rows])["configs"]["base@20"]
    new = report({"a": sys_(rows)})["primary"]
    for o, n in (("recall@5", "recall@5"), ("recall@20", "recall@20"), ("full_recall@5", "success@5"), ("full_recall@20", "success@20"), ("mrr@10", "mrr@10")):
        assert new[n]["a"]["mean"] == old[o]["mean"] and new[n]["a"]["ci95"] == old[o]["ci95"]


def test_command_line_keeps_only_common_questions_and_prints_tables(tmp_path):
    def w(name, qs):
        (tmp_path / name).write_text("".join(json.dumps({"qid": q, "gold": ["d1"], "configs": {"c": R20}}) + "\n" for q in qs))
        return f"{name[0]}={tmp_path / name}:c"
    argv, sys.argv = sys.argv, ["x", "--system", w("a.jsonl", ["q1", "q2"]), "--system", w("b.jsonl", ["q1"]), "--common", "--out", str(tmp_path / "o.json")]
    try:
        main()
    finally:
        sys.argv = argv
    assert json.loads((tmp_path / "o.json").read_text())["n"] == 1 and "| recall@5 | 1.000" in (tmp_path / "o.md").read_text()


# --- the deeper search never changes the top 20 ---------------------------------------------------------------------
def test_deep_search_only_for_large_gold_and_top20_kept(tmp_path, monkeypatch):
    from eval.recall_heldout import FINAL, add_deep                      # the real modules need a vector database client
    monkeypatch.setitem(sys.modules, "src.retrieval.service", SimpleNamespace(HybridRetriever=lambda: "r"))
    monkeypatch.setitem(sys.modules, "src.retrieval.planned_search", SimpleNamespace(planned_ids=None))
    monkeypatch.setitem(sys.modules, "src.retrieval.query_plan", SimpleNamespace(
        ConceptIndex=SimpleNamespace(load=lambda p: "c"), plan=lambda t, c: "plan"))
    calls = []

    def search(r, pid, text, k, p, steps):
        calls.append((pid, k, p))
        return [f"n{i}" for i in range(k)]
    rows = [{"qid": "q1", "patient_id": "p1", "gold": ["d1"], "configs": {n: R20 for n in FINAL}},
            {"qid": "q2", "patient_id": "p2", "gold": [f"d{i}" for i in range(25)], "configs": {n: R20 for n in FINAL}}]
    out = add_deep(rows, {"q1": "a", "q2": "b"}, tmp_path / "c", tmp_path / "o.jsonl", search)
    assert "deep" not in out[0] and all(len(v) == 25 for v in out[1]["deep"].values())
    assert out[1]["configs"] == rows[1]["configs"] and calls == [("p2", 25, None), ("p2", 25, "plan")]


# --- gold audit -----------------------------------------------------------------------------------------------------
def test_evidence_types():
    assert evidence_type("Has_verb patient {patient_id} received any lab test [time_filter_global1]?") == "existence"
    assert evidence_type("Has_verb there been any organism found in the [time_filter_exact1] {spec_name} test?") == "existence"
    assert evidence_type("What was the [agg_function] {lab_name} value of patient {patient_id}?") == "selection"
    assert evidence_type("Is the value of {lab_name} [time_filter_exact2] measured less than [time_filter_exact1]?") == "complete"
    assert evidence_type("Count the number of hospital visits of patient {patient_id}.") == "complete"


def test_answer_values_and_matching():
    assert answer_values("[['2142-08-30 15:08:00']]") == ["2142-08-30 15:08:00"] and answer_values("[[33.]]") == ["33."]
    assert value_in("33.", "value 33 mg") and not value_in("33.", "value 133 mg") and not value_in("33.", "value 3.3 mg")
    assert value_in("2142-08-30 15:08:00", "2142-08-30T15:08:00-04:00") and not value_in("2142-08-30 15:08:00", "2142-08-30T15:09:00")


def obs(i, v, pid="p"):
    return {"resourceType": "Observation", "id": i, "subject": {"reference": f"Patient/{pid}"}, "v": v}


def row(**k):
    return {"question_id": "q", "patient_id": "p", "template": "What was the [time_filter_exact1] value of {lab_name}?",
            "true_answer": "[[7.0]]", "gold": {"Observation": ["a"]}, "gold_excluded": {}} | k


def test_audit_finds_planted_gold_problems():
    text = lambda r: f"lab {r['v']}"                                                                        # noqa: E731
    recs = {"a": obs("a", 7.0), "b": obs("b", 9.0), "o": obs("o", 7.0, "other"),
            "m": {"resourceType": "MedicationRequest", "id": "m", "subject": {"reference": "Patient/p"}, "v": 7, "medicationReference": {"reference": "Medication/mix"}}}
    one = lambda copies=(), parts=None, **k: audit([row(**k)], recs, text, Counter(dict(copies)) + Counter(                  # noqa: E731
        {("p", r["resourceType"], text(r)): 1 for r in recs.values()}), parts)[0]
    assert one()["answer_in_gold"] is True and one()["missing"] == one()["other_patient"] == one()["equal_copies"] == 0
    assert one(gold={"Observation": ["b"]})["answer_in_gold"] is False
    assert one(gold={"Observation": ["a", "gone"]})["missing"] == 1
    assert one(gold={"Observation": ["o"]}, patient_id="p")["other_patient"] == 1
    assert one(copies={("p", "Observation", "lab 7.0"): 1})["equal_copies"] == 1
    med = {"gold": {"MedicationRequest": ["m"]}, "gold_excluded": {"Medication": ["mix", "part"]}}
    assert one(**med)["unsearchable_not_named"] == 1 and one(parts={"mix": {"part"}}, **med)["unsearchable_not_named"] == 0
    assert one(template="Count the number of visits", true_answer="[[2]]")["count_matches"] is False
