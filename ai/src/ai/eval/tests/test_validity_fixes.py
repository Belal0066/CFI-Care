"""
Tests for the evaluation-validity fixes: denominators, judge robustness, symmetric strict rule,
blind hand check, threshold loading, preflight gates, dry-run assertions, latency statistics,
power tooling, Block C key and C2. No models, no network.
"""
import importlib.util
import json
import math
from pathlib import Path

import pytest

from eval import score, stats_extra as sx
from eval.common import QUESTION_SET, read_jsonl, write_jsonl

EVAL_DIR = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- scoring denominators and rules

class Judge:
    """Programmable fake: `fail` makes every call return '' like an exhausted judge."""
    def __init__(self, correct=1, null="question answered", verdict="ENTAILED", fail=False):
        self.c, self.n, self.v, self.fail = correct, null, verdict, fail

    def correct(self, q, gold, answer):
        self.last_gold = gold
        return None if self.fail else self.c

    def null_norm(self, q, a):
        return "" if self.fail else self.n

    def must_have(self, s, a):
        return "" if self.fail else self.v


def row(id_="a1", block="A", **kw):
    base = {"id": id_, "block": block, "config": "full", "experiment": "E001", "answer": "Sex is F",
            "context_resource_ids": ["p"], "abstained": False, "llm_calls": [{"prompt_tokens": 3, "completion_tokens": 2}],
            "latency_s": 1.0}
    base.update(kw)
    return base


ITEM_A = {"id": "a1", "block": "A", "question": "q", "expected_answer": "[['F']]", "category": "Patient",
          "gold_resource_ids": ["Patient/p"]}
ITEM_EMPTY = {"id": "a2", "block": "A", "question": "q", "expected_answer": "[[0]]", "answer_kind": "empty",
              "category": "__empty__", "gold_resource_ids": []}


def test_crashed_row_counts_as_wrong_and_is_flagged():
    s = score.score_row(Judge(), row(error="TimeoutError: x", answer=None), ITEM_A)
    assert s["crashed"] and s["correct_bench"] == 0 and s["correct_strict"] == 0


def test_judge_failure_counts_as_wrong_and_is_flagged():
    s = score.score_row(Judge(fail=True), row(), ITEM_A)
    assert s["judge_failed"] and s["correct_bench"] == 0 and s["correct_strict"] == 0


def test_swallowed_llm_error_is_flagged_and_wrong():
    r = row(answer="Error generating drug safety review: boom", llm_calls=[{"error": "APIError: boom"}])
    s = score.score_row(Judge(correct=1), r, ITEM_A)
    assert s["llm_error"] and s["correct_bench"] == 0
    ok = score.score_row(Judge(), row(llm_calls=[{"error": "retried"}, {"prompt_tokens": 1}]), ITEM_A)
    assert ok["llm_error"] and ok["correct_bench"] == 1   # flagged, but a good answer stays good


def test_empty_gold_uses_no_answer_reference_including_zero_marker():
    assert score.gold_is_empty(ITEM_EMPTY) and score.gold_is_empty({"expected_answer": "[[0]]"})
    j = Judge(correct=0)
    s = score.score_row(j, row("a2", answer="The record does not show any", abstained=False), ITEM_EMPTY)
    assert j.last_gold == "no answer"          # upstream: empty gold is judged against "no answer"
    j2 = Judge(null="no answer")
    assert score.score_row(j2, row("a2", answer="none"), ITEM_EMPTY)["correct_bench"] == 1


def test_strict_rule_is_symmetric_across_arms():
    # arm without an abstention flag whose text declines, and arm with a flag: both are wrong under strict
    declining_text = score.score_row(Judge(null="no answer"), row(abstained=False), ITEM_A)
    flagged = score.score_row(Judge(), row(abstained=True), ITEM_A)
    assert declining_text["correct_strict"] == 0 and flagged["correct_strict"] == 0
    assert flagged["correct_strict_flag"] == 0 and declining_text["correct_strict_flag"] == 1  # old rule differs by arm


def test_tool_match_is_exact_and_needs_content():
    assert score.tool_match(["OpenFDA"], ["OpenFDA Error"]) is False
    assert score.tool_match(["OpenFDA"], ["OpenFDA"], [{"source": "OpenFDA", "content": "OpenFDA Error: 404"}]) is False
    assert score.tool_match(["OpenFDA"], ["OpenFDA"], [{"source": "OpenFDA", "content": "{\"warnings\": []}"}]) is True
    assert score.tool_match(["PubMed"], ["PubMed Interaction"]) is False


def test_recall_over_actual_context_not_sliced_to_five():
    ctx = ["x1", "x2", "x3", "x4", "x5", "gold"]   # retry widened the context to 10; gold is rank 6
    assert score.recall(["Observation/gold"], ctx, 5) == (0.0, False)
    assert score.recall(["Observation/gold"], ctx) == (1.0, True)


class FlakyClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0
        outer = self

        class _C:
            def create(self_inner, **kw):
                outer.calls += 1
                r = outer.replies.pop(0)
                if isinstance(r, Exception):
                    raise r
                msg = type("M", (), {"content": r})
                return type("R", (), {"choices": [type("Ch", (), {"message": msg})]})
        self.chat = type("Chat", (), {"completions": _C()})


def make_judge(tmp_path, replies, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "x")
    monkeypatch.setattr(score, "JUDGE_BACKOFF_S", 0.0)
    j = score.Judge(tmp_path / "cache.jsonl")
    j.client = FlakyClient(replies)
    return j


def test_judge_backs_off_and_does_not_cache_failures(tmp_path, monkeypatch):
    j = make_judge(tmp_path, [RuntimeError("429"), RuntimeError("429"), "1"], monkeypatch)
    assert j.ask("p", {"0", "1"}) == "1" and j.client.calls == 3
    j2 = make_judge(tmp_path, [RuntimeError("x")] * 4, monkeypatch)
    assert j2.ask("p2", {"0", "1"}) == "" and j2.failures == 1
    assert not any(not r["output"] for r in read_jsonl(tmp_path / "cache.jsonl"))   # no empty entry cached
    j3 = make_judge(tmp_path, ["0"], monkeypatch)
    assert j3.ask("p2", {"0", "1"}) == "0"       # the failed prompt is retried, not served from cache


def test_judge_cache_key_includes_reasoning_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "low")
    j = make_judge(tmp_path, ["1"], monkeypatch)
    j.ask("p", {"0", "1"})
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    j.client = FlakyClient(["0"])
    assert j.ask("p", {"0", "1"}) == "0"


# ---------------------------------------------------------------- report: attempted vs scored

def test_summary_prints_attempted_next_to_scored_and_counts_failures_wrong():
    from eval import report

    rows = [score.score_row(Judge(), row("a1"), ITEM_A),
            score.score_row(Judge(), row("a3", error="boom", answer=None), dict(ITEM_A, id="a3")),
            score.score_row(Judge(fail=True), row("a4"), dict(ITEM_A, id="a4"))]
    s = report.summarize(rows)
    assert (s["n_attempted"], s["n_scored"], s["n_crashed_counted_wrong"], s["n_judge_failed_counted_wrong"]) == (3, 1, 1, 1)
    assert s["accuracy_bench_A"]["k"] == 1 and s["accuracy_bench_A"]["n"] == 3


def test_excluded_items_leave_both_counts():
    from eval import report

    r = score.score_row(Judge(), row("c1", "C", evidence_sources=["OpenFDA"]),
                        {"id": "c1", "block": "C", "question": "q", "expected_tools": ["OpenFDA"], "exclude_from_scoring": True,
                         "must_have": [{"statement": "s", "source": {}}]})
    assert report.summarize([r])["n_attempted"] == 0


def test_e002_paired_comparison_is_reported(tmp_path):
    from eval import report

    def rows(cfg, ok):
        return [{**score.score_row(Judge(correct=c), row(f"a{i}"), dict(ITEM_A, id=f"a{i}")), "config": cfg}
                for i, c in enumerate(ok)]
    write_jsonl(tmp_path / "E001__full.jsonl", rows("full", [1, 1, 1, 0]))
    write_jsonl(tmp_path / "E002__e002_dense.jsonl", rows("e002_dense", [1, 0, 0, 0]))
    rep = report.build_report(tmp_path, tmp_path)
    key = next(k for k in rep if k.startswith("E002"))
    assert rep[key]["A+B strict accuracy"]["fixed"] == 2 and rep[key]["A+B strict accuracy"]["status"] == "exploratory"


def test_primary_test_is_labelled(tmp_path):
    from eval import report

    for cfg, ok in (("naive_rag", [0, 0, 0, 0, 0, 0, 0, 1]), ("full", [1] * 8)):
        write_jsonl(tmp_path / f"E004__{cfg}.jsonl",
                    [{**score.score_row(Judge(correct=c), row(f"l{i}"), dict(ITEM_A, id=f"l{i}")), "config": cfg}
                     for i, c in enumerate(ok)])
    rep = report.build_report(tmp_path, tmp_path)
    assert rep["E004 PRIMARY"]["A bench accuracy, naive_rag -> full"]["status"].startswith("PRIMARY")
    assert "E004" in rep["pre_registered_primary_test"]


# ---------------------------------------------------------------- blind hand check

def _scored_pool(tmp_path, n_each=40):
    items = {}
    for arm, cfg in (("E001__full", "full"), ("E001__naive_rag", "naive_rag")):
        scores, runs = [], []
        for i in range(n_each):
            qid = f"a{i:03d}"
            items[qid] = {"id": qid, "block": "A", "question": f"q{i}", "expected_answer": "x"}
            declined = i % 4 == 0
            scores.append({"id": qid, "block": "A", "crashed": False, "declined": declined, "judged_raw": i % 2,
                           "answer": f"ans {cfg} {i}", "faithfulness": 1.0})
            runs.append({"id": qid, "context_texts": ["ctx"]})
        write_jsonl(tmp_path / "scores" / f"{arm}.jsonl", scores)
        write_jsonl(tmp_path / "runs" / f"{arm}.jsonl", runs)
    items["c1"] = {"id": "c1", "block": "C", "question": "q", "must_have": [{"statement": "s"}]}
    write_jsonl(tmp_path / "scores" / "E001__full.jsonl", read_jsonl(tmp_path / "scores" / "E001__full.jsonl") + [
        {"id": "c1", "block": "C", "crashed": False, "declined": False, "answer": "a", "must_have_verdicts": ["ENTAILED"]}])
    return items


def test_hand_check_is_blind_stratified_and_ab_only(tmp_path):
    from eval import handcheck

    items = _scored_pool(tmp_path)
    summary = handcheck.build_sheets(tmp_path / "scores", tmp_path / "runs", items, n=60)
    assert summary["correctness"] == 60
    assert set(summary["strata"]) == {f"{a}|{s}" for a in handcheck.ARMS for s in ("answered", "declined")}
    assert all(v >= 10 for v in summary["strata"].values())          # both arms, answered and declined
    sheet = read_jsonl(tmp_path / "scores" / "hand_check_correctness.jsonl")
    for r in sheet:
        assert set(r) == {"hc_id", "question", "reference_answer", "answer", "human_correct"}   # no judge, arm or id column
    assert not any(r["question"] == "q" for r in sheet)               # Block C never enters the correctness sheet
    mh = read_jsonl(tmp_path / "scores" / "hand_check_musthave.jsonl")
    assert mh and set(mh[0]) == {"hc_id", "statement", "answer", "human_verdict"}
    assert read_jsonl(tmp_path / "scores" / "hand_check_faithfulness.jsonl")


def test_stratified_sample_redistributes_small_strata():
    pool = [{"arm": "a", "declined": False, "i": i} for i in range(50)] + [{"arm": "b", "declined": True, "i": i} for i in range(3)]
    got = handcheck_sample(pool, 20)
    assert len(got) == 20 and sum(1 for r in got if r["declined"]) == 3


def handcheck_sample(pool, n):
    from eval.handcheck import stratified_sample
    return stratified_sample(pool, n)


def test_analyze_computes_kappa_with_ci_and_ignores_unlabelled(tmp_path):
    from eval import handcheck

    items = _scored_pool(tmp_path, n_each=60)
    handcheck.build_sheets(tmp_path / "scores", tmp_path / "runs", items, n=100)
    key = {k["hc_id"]: k for k in read_jsonl(tmp_path / "scores" / "hand_check_key.jsonl")}
    sheet = read_jsonl(tmp_path / "scores" / "hand_check_correctness.jsonl")
    for i, r in enumerate(sheet):
        r["human_correct"] = key[r["hc_id"]]["judge_correct"] if i % 10 else 1 - key[r["hc_id"]]["judge_correct"]
    sheet[0]["human_correct"] = None
    write_jsonl(tmp_path / "scores" / "hand_check_correctness.jsonl", sheet)
    out = handcheck.analyze(tmp_path / "scores")["correctness"]
    assert out["n"] == 99 and out["dropped_unlabelled_or_judge_failed"] == 1
    lo, hi = out["kappa_ci95"]
    assert lo < out["cohen_kappa"] < hi and out["cohen_kappa"] > 0.7
    assert "gwet_ac1" in out and out["confusion"]


# ---------------------------------------------------------------- thresholds and preflight

def calib(path, hi=0.55, lo=0.4, intent=False):
    path.write_text(json.dumps({"decision": {"RELEVANCE_GATE_THRESHOLD": hi, "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": lo,
                                             "INTENT_FILTER_ENABLED": intent}}))
    return path


def test_calibration_reaches_the_runner_env(tmp_path):
    from eval import thresholds as t

    c = t.load_calibration(calib(tmp_path / "g.json"))
    env = t.resolve_env({"RELEVANCE_GATE_THRESHOLD": "from_calibration", "INTENT_FILTER_ENABLED": "from_calibration",
                         "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": "from_calibration", "X": "1"}, c)
    assert env == {"RELEVANCE_GATE_THRESHOLD": "0.55", "INTENT_FILTER_ENABLED": "false",
                   "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": "0.4", "X": "1"}


def test_calibration_rejects_missing_placeholder_and_inverted(tmp_path):
    from eval import thresholds as t

    with pytest.raises(t.CalibrationError):
        t.load_calibration(tmp_path / "missing.json")
    with pytest.raises(t.CalibrationError):
        t.load_calibration(calib(tmp_path / "p.json", 0.60, 0.50))      # the placeholders are not a calibration
    with pytest.raises(t.CalibrationError):
        t.load_calibration(calib(tmp_path / "i.json", 0.3, 0.4))
    (tmp_path / "old.json").write_text(json.dumps({"youden_best": {"threshold": 0.5}}))   # v1 file has no decision block
    with pytest.raises(t.CalibrationError):
        t.load_calibration(tmp_path / "old.json")
    with pytest.raises(t.CalibrationError):
        t.resolve_env({"RELEVANCE_GATE_THRESHOLD": "from_calibration"}, None)


def test_runner_refuses_to_start_without_calibration(monkeypatch, tmp_path, capsys):
    from eval import run

    monkeypatch.setenv("EVAL_CALIBRATION_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr("sys.argv", ["run", "--config", str(EVAL_DIR / "configs" / "full.yaml"), "--experiment", "x",
                                     "--out-dir", str(tmp_path)])
    assert run.main() == 2
    assert "Refusing to start" in capsys.readouterr().out


def test_placeholder_detection_and_shipped_configs(tmp_path):
    from eval import thresholds as t

    assert t.placeholder_problems({"RELEVANCE_GATE_THRESHOLD": "0.60"})
    assert t.placeholder_problems({"RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": "0.5"})
    assert not t.placeholder_problems({"RELEVANCE_GATE_THRESHOLD": "0.43"})
    c = t.load_calibration(calib(tmp_path / "g.json"))
    assert t.check_configs(EVAL_DIR / "configs", c) == []                # shipped configs resolve from calibration
    bad = tmp_path / "cfg"
    bad.mkdir()
    (bad / "x.yaml").write_text("name: x\npipeline: graph\nenv:\n  RELEVANCE_GATE_THRESHOLD: '0.60'\n")
    assert t.check_configs(bad, c)


def load_preflight():
    spec = importlib.util.spec_from_file_location("preflight_mod", EVAL_DIR / "docker" / "preflight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_preflight_session_gates(tmp_path):
    pf = load_preflight()
    cache = tmp_path / "cache"
    (cache / "ab").mkdir(parents=True)
    (cache / "ab" / "k.json").write_text("{}")
    good = calib(tmp_path / "g.json")
    args = dict(config_dir=EVAL_DIR / "configs", served="medgemma-2-26b-a4b", cache_mode="strict", cache_dir=cache, calibration_path=good)
    assert pf.check_session_gates("session", "abc1234", **args) == []
    assert pf.check_session_gates("session", "unknown", **args)
    assert pf.check_session_gates("session", "abc-dirty", **args)
    assert pf.check_session_gates("session", "abc1234", **{**args, "cache_mode": "replay"})
    assert pf.check_session_gates("session", "abc1234", **{**args, "served": "medgemma-4b"})
    assert pf.check_session_gates("session", "abc1234", **{**args, "cache_dir": tmp_path / "empty"})
    assert pf.check_session_gates("session", "abc1234", **{**args, "calibration_path": tmp_path / "none.json"})
    assert pf.check_session_gates("dry", "unknown", **{**args, "served": "medgemma-4b", "cache_mode": "record"}) == []


# ---------------------------------------------------------------- dry-run assertions

def dry_row(id_, block, **kw):
    r = {"id": id_, "block": block, "answer": "text", "llm_calls": [{"prompt_tokens": 5, "completion_tokens": 3}],
         "path": ["classify", "generate"], "abstained": False, "mcp_called": False}
    r.update(kw)
    return r


def test_dry_run_check_passes_a_functional_run_and_catches_broken_ones():
    from eval.dryrun_check import check_dry_run

    runs = {"dryrun__full": [dry_row("a1", "A"), dry_row("d1", "D", abstained=True)],
            "dryrun__full_mcp": [dry_row(f"c{i}", "C", mcp_called=True, evidence_items=[{"source": "OpenFDA", "content": "{}"}])
                                 for i in range(3)]}
    scores = {k: [{"id": r["id"], "block": r["block"], "correct_bench": 1, "coverage": 0.5} for r in v] for k, v in runs.items()}
    assert check_dry_run(runs, scores, ("full_mcp",)) == []
    assert check_dry_run(runs, None, ("full_mcp",))                      # scorer never run
    empty = {"dryrun__full": [dry_row("a1", "A", answer=""), dry_row("d1", "D", abstained=True)]}
    assert any("empty answers" in f for f in check_dry_run(empty, None))
    never = {"dryrun__full": [dry_row("a1", "A"), dry_row("d1", "D", abstained=False)]}
    assert any("abstained" in f for f in check_dry_run(never, None))
    no_tool = {"dryrun__full_mcp": [dry_row(f"c{i}", "C") for i in range(3)]}
    assert any("forced-tool" in f for f in check_dry_run(no_tool, None, ("full_mcp",)))
    no_tokens = {"dryrun__full": [dry_row("a1", "A", llm_calls=[{}]), dry_row("d1", "D", abstained=True)]}
    assert any("token counts" in f for f in check_dry_run(no_tokens, None))
    judged_bad = {k: [dict(s, judge_failed=True) for s in v] for k, v in scores.items()}
    assert any("judge failures" in f for f in check_dry_run(runs, judged_bad, ("full_mcp",)))


# ---------------------------------------------------------------- latency statistics

def test_collect_stream_measures_ttft_and_usage():
    from eval.latency_bench import collect_stream

    ticks = iter([0.5, 1.5])      # first token at 0.5s, stream ends at 1.5s
    chunk = lambda text=None, usage=None: type("Ch", (), {  # noqa: E731
        "model": "m", "usage": usage, "choices": [type("C", (), {"delta": type("D", (), {"content": text}), "finish_reason": None})] if usage is None else []})
    usage = type("U", (), {"prompt_tokens": 100, "completion_tokens": 20})
    got = collect_stream(iter([chunk(""), chunk("Hel"), chunk("lo"), chunk(usage=usage)]), 0.0, clock=lambda: next(ticks))
    assert got["text"] == "Hello" and got["ttft_s"] == 0.5 and got["end_s"] == 1.5 and got["usage"].completion_tokens == 20


def test_request_summary_uses_the_last_call_as_the_final_generation():
    from eval.latency_bench import summarize_request

    calls = [{"start": 1.0, "end": 2.0, "ttft_s": 0.3, "prompt_tokens": 50, "completion_tokens": 10},
             {"start": 4.0, "end": 8.0, "ttft_s": 1.0, "prompt_tokens": 2000, "completion_tokens": 120}]
    s = summarize_request(calls, 0.0, 8.5)
    assert s["e2e_s"] == 8.5 and s["ttft_s"] == pytest.approx(5.0) and s["pre_generation_s"] == 4.0
    assert s["decode_tokens_per_s"] == pytest.approx(120 / 3.0)
    assert s["prefill_tokens_per_s_proxy"] == pytest.approx(2000.0)
    assert summarize_request([{"error": "x", "start": 0, "end": 1}], 0, 1)["llm_errors"] == 1


def test_percentile_reliability_and_p99_withheld_below_299():
    from eval.latency_bench import dist

    d = dist([float(i) for i in range(100)])
    assert d["p99"] is None and "299" in d["p99_note"]
    assert d["p95"]["reliable"] and d["p50"]["ci95"][0] <= d["p50"]["value"] <= d["p50"]["ci95"][1]
    d2 = dist([float(i) for i in range(40)])
    assert not d2["p95"]["reliable"]
    d3 = dist([float(i) for i in range(300)])
    assert d3["p99"]["reliable"]


def test_cost_per_query_and_knee():
    from eval.latency_bench import cost_per_query, knee, summarize_level

    assert cost_per_query(3.6, 1.0) == pytest.approx(0.001)
    assert cost_per_query(3.6, 0) is None
    def level(c, e2e, wall):
        return summarize_level([{"e2e_s": e2e + i * 0.01, "completion_tokens": 100} for i in range(60)], wall, c)
    lv = [level(1, 3.0, 180), level(4, 6.0, 90), level(8, 14.0, 70)]
    k = knee(lv, 10.0)
    assert k["concurrency"] == 4 and k["requests_per_s"] == pytest.approx(60 / 90)
    assert knee(lv, 1.0) is None


def test_prometheus_counter_parse():
    from eval.latency_bench import parse_prometheus_counters

    text = '# HELP x\nsglang:prompt_tokens_total{model_name="m"} 120.0\nsglang:generation_tokens_total{model_name="m"} 30\nother 5\n'
    assert parse_prometheus_counters(text, ("sglang:prompt_tokens_total", "sglang:generation_tokens_total")) == {
        "sglang:prompt_tokens_total": 120.0, "sglang:generation_tokens_total": 30.0}


def test_stage_breakdown():
    from eval.latency_bench import stage_breakdown

    rows = [{"node_latency": [{"node": "rag_retrieve", "s": 1.0}, {"node": "generate", "s": 4.0}]},
            {"node_latency": [{"node": "rag_retrieve", "s": 3.0}, {"node": "generate", "s": 6.0}]}]
    assert stage_breakdown(rows)["generate"]["median_s"] == 5.0


def test_latency_bench_refuses_non_strict_cache(monkeypatch, tmp_path):
    from eval import latency_bench

    monkeypatch.setenv("MCP_HTTP_CACHE_MODE", "replay")
    monkeypatch.setattr("sys.argv", ["lb", "--gpu-price-per-hour", "3", "--out-dir", str(tmp_path)])
    assert latency_bench.main() == 2


# ---------------------------------------------------------------- power, Block A sampling, D2, gate calibration

def test_power_table_new_n():
    from eval.sample_block_a import power_table

    t = power_table((200,))["200"]
    assert t["+10"] >= 0.85 and t["smallest_net_gain_80pct_power"] <= 0.09
    assert t["wilson_ci_at_50pct"][1] - t["wilson_ci_at_50pct"][0] < 0.15


def _bench(n):
    rows = []
    for i in range(n):
        t = ["Observation", "MedicationRequest", "Encounter"][i % 3]
        rows.append({"question_id": f"q{i}", "bench_split": "test", "patient_id": f"p{i % 20}", "template": f"t{i % 40}",
                     "gold": {t: [f"id{i}"]}, "gold_excluded": {}, "question_raw": "What?", "assumption": "", "true_answer": "x"})
    rows.append({"question_id": "train", "bench_split": "train", "patient_id": "p1", "template": "z", "gold": {"Encounter": ["e"]},
                 "gold_excluded": {}, "question_raw": "?", "assumption": "", "true_answer": "x"})
    return rows


def test_block_a_large_sampling_respects_split_patients_and_proportions():
    from eval.sample_block_a import allocate_proportional, sample_large, to_items

    assert allocate_proportional({"a": 60, "b": 30, "c": 10}, 20) == {"a": 12, "b": 6, "c": 2}
    assert sum(allocate_proportional({"a": 3, "b": 1}, 10).values()) == 4          # never exceeds the pool
    rows = sample_large(_bench(300), {f"p{i}" for i in range(10)}, {"q0", "q3"}, 60, template_cap=0.1)
    assert len(rows) == 60
    assert all(r["patient_id"] in {f"p{i}" for i in range(10)} and r["bench_split"] == "test" for r in rows)
    assert not {r["question_id"] for r in rows} & {"q0", "q3", "train"}
    from collections import Counter
    assert max(Counter(r["template"] for r in rows).values()) <= 6
    items = to_items(rows)
    assert items[0]["id"] == "l001" and all(i["block"] == "A" and i["answer_kind"] == "value" for i in items)
    assert sample_large(_bench(300), {f"p{i}" for i in range(10)}, set(), 60) == sample_large(_bench(300), {f"p{i}" for i in range(10)}, set(), 60)


def test_block_d2_keeps_only_verified_absent_pairs():
    from eval.build_block_d2 import choose_items

    cands = [(k, f"p{i}", f"term{k}{i}") for k in ("lab", "drug", "diagnosis") for i in range(12)]
    present = {(c[1], c[2]) for c in cands if c[1] in ("p0", "p1", "p2")}
    items = choose_items(cands, present, 9, seed=1)
    assert len(items) == 9
    assert not {(i["patient_id"], i["absence_checked_terms"][0]) for i in items} & {(p, t.lower()) for p, t in present}
    assert {i["premise_kind"] for i in items} == {"lab", "drug", "diagnosis"}
    assert all(i["block"] == "D" and i["answerable"] is False for i in items)


def test_gate_decision_bands_and_intent_filter():
    from eval.gate_calibration import calibrate, decide_intent_filter, decide_thresholds

    pos = [0.9 - 0.01 * i for i in range(30)]                     # 0.90 .. 0.61
    neg = [0.2 + 0.015 * i for i in range(32)]                    # 0.20 .. 0.665
    d = decide_thresholds(pos, neg)
    assert d["gate_false_pass"]["rate"] <= 0.10 and d["RELEVANCE_GATE_AMBIGUOUS_THRESHOLD"] <= d["RELEVANCE_GATE_THRESHOLD"]
    assert d["ambiguous_tpr"]["rate"] >= 0.95
    assert decide_intent_filter([0.5] * 40, [0.5] * 40)["INTENT_FILTER_ENABLED"] is False
    assert decide_intent_filter([0.2] * 40, [0.3] * 20 + [0.4] * 20)["INTENT_FILTER_ENABLED"] is True
    scored = [{"kind": "positive", "score": s} for s in pos] + [{"kind": "absent", "score": s} for s in neg[:16]] + \
             [{"kind": "oos", "score": s} for s in neg[16:]]
    out = calibrate(scored, [0.4] * 10, [0.4] * 10)
    assert out["decision"].keys() == {"RELEVANCE_GATE_THRESHOLD", "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD", "INTENT_FILTER_ENABLED"}
    assert out["auc_vs_plausible_absent"] is not None and out["n_negative"] == 32


def test_gate_negative_texts_are_distinct_from_block_d_and_v1_probes():
    from eval.build_questions import D_PROBES
    from eval.gate_calibration import OOS_NEGATIVES
    from eval.retrieval_study import DEV_PROBES

    texts = [t for t, _ in OOS_NEGATIVES]
    assert len(set(texts)) == len(texts) >= 16
    assert not set(texts) & ({q for q, _, _ in D_PROBES} | set(DEV_PROBES))


# ---------------------------------------------------------------- Block C key and C2

def test_block_c_key_v2_invariants():
    items = [x for x in read_jsonl(QUESTION_SET) if x["block"] == "C"]
    assert len(items) == 12
    for x in items:
        assert x["status"] == "draft", "the author must re-review the rewritten key"
        assert 2 <= len(x["must_have"]) <= 4
        stmts = [m["statement"] for m in x["must_have"]]
        assert len(set(stmts)) == len(stmts)
        for m in x["must_have"]:
            assert m["verification"] in ("needs_review", "fetched 2026-11-17") and m["source_quote"]
            assert "( 5." not in m["statement"] and "5.3 " not in m["statement"]      # no section-number debris
    c009 = next(x for x in items if x["id"] == "c009")
    assert "simvastatin" not in json.dumps(c009).lower().replace("ezetimibe + simvastatin", "")
    assert all(m["source"]["set_id"] == "109a22f4-a7cb-96c6-e063-6394a90ad7f6" for m in c009["must_have"])
    assert next(x for x in items if x["id"] == "c003")["exclude_from_scoring"]
    c011 = next(x for x in items if x["id"] == "c011")
    stmts = json.dumps([m["statement"] for m in c011["must_have"]]).lower()
    assert "benzyl" not in stmts and "pediatric" not in stmts and "vial" not in stmts
    assert next(x for x in items if x["id"] == "c012")["expected_tools"] == ["OpenFDA"]


def test_block_c_sheet_and_key_are_idempotent_and_reviewable():
    from eval import block_c_key

    once = block_c_key.apply_key(read_jsonl(QUESTION_SET))
    assert block_c_key.apply_key(once) == once
    sheet = block_c_key.review_sheet(once)
    assert sheet.count("[ ] OK") == sum(len(x["must_have"]) for x in once if x["block"] == "C")


def test_block_c2_drafts():
    from eval import block_c2

    items = block_c2.build(read_jsonl(QUESTION_SET))
    assert len(items) == 12 and all(x["status"] == "draft" for x in items)
    parents = {x["id"]: x for x in read_jsonl(QUESTION_SET)}
    for x in items:
        p = parents[x["paraphrase_of"]]
        assert x["patient_id"] == p["patient_id"] and x["expected_tools"] == p["expected_tools"]
        assert x["question"] != p["question"] and "label say they should watch" not in x["question"]
    assert len({x["question"] for x in items}) == 12
    assert [json.loads(l) for l in (EVAL_DIR / "data" / "block-c2-draft.jsonl").read_text().splitlines()] == items


def test_forced_tool_config_and_calibrated_configs():
    import yaml

    cfg = yaml.safe_load((EVAL_DIR / "configs" / "full_mcp.yaml").read_text())
    assert cfg["mode"] == "mcp" and cfg["pipeline"] == "graph"
    full = yaml.safe_load((EVAL_DIR / "configs" / "full.yaml").read_text())
    assert {k: v for k, v in cfg["env"].items()} == full["env"]        # identical to full except the mode


def test_no_em_dashes_in_new_or_changed_text():
    bad = []
    for p in list(EVAL_DIR.glob("*.py")) + list((EVAL_DIR / "docker").glob("*")) + list((EVAL_DIR / "configs").glob("*")) + \
            list((EVAL_DIR / "tests").glob("*.py")) + [EVAL_DIR / "data" / "block_c_review_sheet.txt"]:
        # judge_prompts.py is byte-identical to upstream FHIR-AgentBench and keeps its own punctuation.
        if p.is_file() and p.name != "judge_prompts.py" and chr(0x2014) in p.read_text():
            bad.append(p.name)
    assert not bad, bad


def test_lr_b09_tools_use_the_configured_llm_url(monkeypatch):
    # LR-B09: no hidden "sglang" host default; the graph's URL is the one checked.
    import inspect
    from eval import latency_bench
    from eval.docker import preflight

    for mod in (latency_bench, preflight):
        assert "http://sglang:30000" not in inspect.getsource(mod)
    text = "vllm:prompt_tokens_total{model=\"m\"} 10\nllamacpp:tokens_predicted_total 4\n"
    got = latency_bench.parse_prometheus_counters(text, ("vllm:prompt_tokens_total", "llamacpp:tokens_predicted_total"))
    assert got == {"vllm:prompt_tokens_total": 10.0, "llamacpp:tokens_predicted_total": 4.0}


def test_runner_refuses_items_for_another_index(monkeypatch, tmp_path, capsys):
    """RAG audit A10: a bridge item run against the MIMIC collection finds nothing and abstains."""
    from eval import run

    q = tmp_path / "q.jsonl"
    q.write_text(json.dumps({"id": "G-001", "block": "G", "index": "bridge_lab_v1", "question": "x"}) + "\n")
    monkeypatch.setenv("EVAL_CALIBRATION_FILE", str(calib(tmp_path / "c.json")))
    monkeypatch.setenv("QDRANT_COLLECTION_NAME", "mimic_demo_fhir")
    monkeypatch.setattr("sys.argv", ["run", "--config", str(EVAL_DIR / "configs" / "full.yaml"), "--experiment", "x",
                                     "--out-dir", str(tmp_path), "--questions", str(q), "--blocks", "G"])
    assert run.main() == 2
    assert "bridge_lab_v1" in capsys.readouterr().out
