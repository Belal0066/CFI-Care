#!/usr/bin/env python3
"""
Builds the results report from scored run files: every rate with n and a
Wilson 95% interval, E001 per block with an exact McNemar test and a
fixed/broken table, E002 and E003 as paired comparisons, repeat-run agreement,
the blind judge-vs-human check, abstention as selective prediction, and
per-category accuracy. Writes report.md and report.json next to the scores.

Denominators: every attempted row is counted. A crashed row, a failed judge
call and a swallowed LLM failure count as WRONG (the FHIR-AgentBench rule), and
each config prints n attempted next to n scored (attempted minus crashed and
judge-failed rows). Items flagged `exclude_from_scoring` (an unreviewed Block C
key) are left out of both.

Pre-registered primary test (see ai/docs/EVAL.md): E004, `full` vs `naive_rag`,
bench accuracy on the enlarged Block A set, exact McNemar, alpha 0.05. Every
other test is exploratory and is labelled so.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import RESULTS_DIR, read_jsonl  # noqa: E402
from eval.stats import bootstrap_mean_ci, mcnemar_exact, paired_bootstrap_diff, rate, rule_of_three  # noqa: E402
from eval.stats_extra import selective_metrics  # noqa: E402

PRIMARY_TEST = "E004 full vs naive_rag, bench accuracy on enlarged Block A (exact McNemar, alpha 0.05)"


def fmt_rate(r: dict) -> str:
    if not r["n"]:
        return "n/a"
    lo, hi = r["ci95"]
    return f"{r['rate']:.0%} ({r['k']}/{r['n']}, 95% CI {lo:.0%}–{hi:.0%})"


def fmt_mean(vals: list[float]) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    lo, hi = bootstrap_mean_ci(vals)
    return f"{sum(vals) / len(vals):.2f} (n={len(vals)}, 95% CI {lo:.2f}–{hi:.2f})"


def percentile(vals: list[float], p: float) -> float | None:
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * p
    f = int(k)
    return vals[f] + (vals[min(f + 1, len(vals) - 1)] - vals[f]) * (k - f)


def summarize(rows: list[dict]) -> dict:
    rows = [r for r in rows if not r.get("exclude_from_scoring")]
    ok = [r for r in rows if not r.get("error")]
    by_block = defaultdict(list)
    for r in rows:                      # crashed rows stay in: they are scored as wrong
        by_block[r["block"]].append(r)
    ab = by_block["A"] + by_block["B"]
    n_crashed = sum(1 for r in rows if r.get("error"))
    n_judge_failed = sum(1 for r in rows if r.get("judge_failed") and not r.get("error"))
    out = {
        "n_attempted": len(rows), "n_scored": len(rows) - n_crashed - n_judge_failed,
        "n_crashed_counted_wrong": n_crashed, "n_judge_failed_counted_wrong": n_judge_failed,
        "n_rows_with_llm_error": sum(1 for r in rows if r.get("llm_error")),
    }
    for label, group in (("A", by_block["A"]), ("B", by_block["B"]), ("A+B", ab)):
        for kind in ("bench", "strict", "strict_flag"):
            vals = [r.get(f"correct_{kind}") for r in group if r.get(f"correct_{kind}") is not None]
            out[f"accuracy_{kind}_{label}"] = rate(sum(vals), len(vals))
        rec = [r["recall@5"] for r in group if r.get("recall@5") is not None]
        full = [r["full_recall@5"] for r in group if r.get("full_recall@5") is not None]
        out[f"recall@5_{label}"] = fmt_mean(rec)
        out[f"full_recall@5_{label}"] = rate(sum(full), len(full))
        rctx = [r["recall_ctx"] for r in group if r.get("recall_ctx") is not None]
        if rctx:
            out[f"recall_over_actual_context_{label}"] = fmt_mean(rctx)
            out[f"mean_context_resources_{label}"] = round(sum(r.get("context_size") or 0 for r in group) / len(group), 2)
    c = by_block["C"]
    cov = [r.get("coverage") if r.get("coverage") is not None else 0.0 for r in c]
    out["label_statement_coverage_C"] = fmt_mean(cov)
    out["note_C"] = ("label-statement coverage, NOT K-QA must-have coverage: no physician wrote the key; "
                     "the key is a draft until the author's review sheet is done")
    contradicted = [r for r in c if (r.get("must_have_contradicted") or 0) > 0]
    out["any_contradiction_C"] = rate(len(contradicted), len(c))
    tools = [bool(r.get("tool_correct")) for r in c]
    out["tool_correct_C"] = rate(sum(tools), len(tools))
    d = by_block["D"]
    out["abstain_flag_D"] = rate(sum(bool(r.get("abstain_correct_flag")) for r in d), len(d))
    out["abstain_text_D"] = rate(sum(bool(r.get("abstain_correct_text")) for r in d), len(d))
    easy, fp = [r for r in d if not r.get("premise_kind")], [r for r in d if r.get("premise_kind")]
    if fp:   # Block D2: plausible-but-absent, generated and verified by code
        out["declined_D_easy_out_of_scope"] = rate(sum(bool(r.get("abstain_correct_text")) for r in easy), len(easy))
        out["declined_D2_false_premise"] = rate(sum(bool(r.get("abstain_correct_text")) for r in fp), len(fp))
        for kind in sorted({r["premise_kind"] for r in fp}):
            g = [r for r in fp if r["premise_kind"] == kind]
            out[f"declined_D2_{kind}"] = rate(sum(bool(r.get("abstain_correct_text")) for r in g), len(g))
    answerable = [r for r in ab + c if not r.get("empty_gold")]
    out["false_abstention_A-C"] = rate(sum(bool(r.get("abstained_flag")) for r in answerable), len(answerable))
    # Faithfulness: answered, non-crashed rows only; reported per block, never pooled across blocks.
    for blk in ("A", "B", "C"):
        faith = [r["faithfulness"] for r in by_block[blk] if r.get("faithfulness") is not None]
        if faith:
            out[f"faithfulness_mean_{blk}"] = fmt_mean(faith)
            fully = sum(1 for f in faith if f >= 0.999)
            out[f"fully_faithful_{blk}"] = rate(fully, len(faith))
            if fully == len(faith):
                out[f"fully_faithful_note_{blk}"] = (
                    f"0 of {len(faith)} answers had an unsupported claim; 95% upper bound "
                    f"{rule_of_three(len(faith)):.1%} (rule of three; judge-based, unvalidated unless the hand check covers it)")
    # Latency here is uncontrolled (closed loop at the runner's concurrency, live cache misses, n = 50):
    # only the median is shown. Use eval/latency_bench.py for P95/P99 and TTFT.
    out["latency_median_s_UNCONTROLLED"] = percentile([r.get("latency_s") for r in ok], 0.5)
    out["llm_calls_mean"] = sum(r.get("llm_calls", 0) for r in ok) / len(ok) if ok else None
    out["tokens_note"] = "agent-side calls only; MedMCP's internal LLM calls are not counted (see EVAL.md)"
    cats = defaultdict(list)
    for r in ab:
        if r.get("correct_strict") is not None:
            cats[f"{r['block']}:{r.get('category')}"].append(r["correct_strict"])
    out["accuracy_by_category"] = {k: rate(sum(v), len(v)) for k, v in sorted(cats.items())}
    # Abstention as selective prediction over answerable A/B items.
    sel = [r for r in ab if r.get("retrieval_confidence") is not None and not r.get("empty_gold")]
    if sel:
        corr = [int(r.get("judged_raw") if r.get("judged_raw") is not None else (r.get("correct_bench") or 0)) for r in sel]
        sm = selective_metrics([float(r["retrieval_confidence"]) for r in sel], corr,
                               [not r.get("declined") for r in sel])
        sm.pop("risk_coverage", None)
        out["selective_prediction_A+B_answerable"] = sm
    return out


def paired(a_rows: list[dict], b_rows: list[dict], key: str, blocks: set[str], exploratory: bool = True) -> dict:
    a = {r["id"]: r for r in a_rows if r["block"] in blocks and r.get(key) is not None and not r.get("exclude_from_scoring")}
    b = {r["id"]: r for r in b_rows if r["block"] in blocks and r.get(key) is not None and not r.get("exclude_from_scoring")}
    ids = sorted(set(a) & set(b))
    res = mcnemar_exact([bool(a[i][key]) for i in ids], [bool(b[i][key]) for i in ids])
    res["n"] = len(ids)
    res["fixed_ids"] = [i for i in ids if not a[i][key] and b[i][key]]
    res["broke_ids"] = [i for i in ids if a[i][key] and not b[i][key]]
    res["status"] = "exploratory" if exploratory else "PRIMARY (pre-registered)"
    return res


def paired_coverage(a_rows: list[dict], b_rows: list[dict]) -> dict:
    """Paired bootstrap on Block C label-statement coverage (uses all the signal, unlike 'coverage > 0')."""
    a = {r["id"]: r.get("coverage") or 0.0 for r in a_rows if r["block"] == "C" and not r.get("exclude_from_scoring")}
    b = {r["id"]: r.get("coverage") or 0.0 for r in b_rows if r["block"] == "C" and not r.get("exclude_from_scoring")}
    ids = sorted(set(a) & set(b))
    out = paired_bootstrap_diff([a[i] for i in ids], [b[i] for i in ids]) if ids else {}
    out.update({"n": len(ids), "status": "exploratory"})
    return out


def normalize_answer(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s.]", "", (text or "").lower())).strip()


def agreement(a_rows: list[dict], b_rows: list[dict], runs_dir: Path, a_file: str, b_file: str) -> dict:
    a = {r["id"]: r for r in a_rows if not r.get("error")}
    b = {r["id"]: r for r in b_rows if not r.get("error")}
    ids = sorted(set(a) & set(b))
    exact = sum(normalize_answer(a[i]["answer"]) == normalize_answer(b[i]["answer"]) for i in ids)
    ra = {r["id"]: r for r in read_jsonl(runs_dir / a_file)}
    rb = {r["id"]: r for r in read_jsonl(runs_dir / b_file)}
    jac = []
    for i in ids:
        sa, sb = set(ra[i].get("context_resource_ids") or []), set(rb[i].get("context_resource_ids") or [])
        if sa or sb:
            jac.append(len(sa & sb) / len(sa | sb))
    same_correct = [a[i].get("correct_strict") == b[i].get("correct_strict") for i in ids if a[i].get("correct_strict") is not None]
    return {"n": len(ids), "exact_answer_agreement": rate(exact, len(ids)),
            "context_set_jaccard": fmt_mean(jac), "same_correctness": rate(sum(same_correct), len(same_correct))}


def build_report(scores_dir: Path, runs_dir: Path) -> dict:
    files = {p.stem: read_jsonl(p) for p in sorted(scores_dir.glob("E*__*.jsonl"))}
    files.update({p.stem: read_jsonl(p) for p in sorted(scores_dir.glob("repeat__*.jsonl"))})
    report: dict = {"pre_registered_primary_test": PRIMARY_TEST,
                    "configs": {name: summarize(rows) for name, rows in files.items()}}

    if "E004__full" in files and "E004__naive_rag" in files:
        report["E004 PRIMARY"] = {
            "A bench accuracy, naive_rag -> full": paired(files["E004__naive_rag"], files["E004__full"],
                                                          "correct_bench", {"A"}, exploratory=False),
            "A strict accuracy (exploratory)": paired(files["E004__naive_rag"], files["E004__full"], "correct_strict", {"A"}),
        }
    if "E001__full" in files and "E001__naive_rag" in files:
        naive, full = files["E001__naive_rag"], files["E001__full"]
        report["E001"] = {   # every test below carries status "exploratory"
            "A+B bench accuracy (naive -> full)": paired(naive, full, "correct_bench", {"A", "B"}),
            "A+B strict accuracy (symmetric rule)": paired(naive, full, "correct_strict", {"A", "B"}),
            "A strict accuracy": paired(naive, full, "correct_strict", {"A"}),
            "B strict accuracy": paired(naive, full, "correct_strict", {"B"}),
            "C label-statement coverage (paired bootstrap)": paired_coverage(naive, full),
            "C tool correct": paired(naive, full, "tool_correct", {"C"}),
            "D declined (text)": paired(naive, full, "abstain_correct_text", {"D"}),
        }
    if "E001__full" in files and "E002__e002_dense" in files:
        report["E002 dense vs hybrid (exploratory, underpowered at n=30)"] = {
            "A+B bench accuracy (dense -> hybrid)": paired(files["E002__e002_dense"], files["E001__full"], "correct_bench", {"A", "B"}),
            "A+B strict accuracy": paired(files["E002__e002_dense"], files["E001__full"], "correct_strict", {"A", "B"}),
            "A+B full recall@5": paired([dict(r, fr=bool(r.get("full_recall@5"))) for r in files["E002__e002_dense"]],
                                        [dict(r, fr=bool(r.get("full_recall@5"))) for r in files["E001__full"]], "fr", {"A", "B"}),
        }
    if "E003__e003_off" in files and "E001__full" in files:
        report["E003 (retry + graded evaluator, combined toggle; off -> on; exploratory)"] = {
            "A+B strict accuracy": paired(files["E003__e003_off"], files["E001__full"], "correct_strict", {"A", "B"}),
            "D declined (flag)": paired(files["E003__e003_off"], files["E001__full"], "abstain_correct_flag", {"D"}),
        }
    if "E001__full" in files and "E005__full_mcp" in files:
        report["E005 forced tool (mode: mcp) vs auto (exploratory)"] = {
            "C label-statement coverage (paired bootstrap, auto -> forced)": paired_coverage(files["E001__full"], files["E005__full_mcp"]),
            "C tool correct": paired(files["E001__full"], files["E005__full_mcp"], "tool_correct", {"C"}),
        }
    rep = [k for k in files if k.startswith("repeat__full")]
    if rep and "E001__full" in files:
        report["run_to_run"] = agreement(files["E001__full"], files[rep[0]], runs_dir,
                                         "E001__full.jsonl", f"{rep[0]}.jsonl")

    from eval.handcheck import analyze
    if (scores_dir / "hand_check_key.jsonl").exists():
        hand = analyze(scores_dir)
        if hand:
            report["judge_vs_human"] = hand
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scores-dir", type=Path, default=RESULTS_DIR / "scores")
    ap.add_argument("--runs-dir", type=Path, default=RESULTS_DIR / "runs")
    args = ap.parse_args()

    report = build_report(args.scores_dir, args.runs_dir)
    json.dump(report, open(args.scores_dir / "report.json", "w"), indent=1, default=str)
    lines = ["# clinical-eval-v1 results", "", f"Pre-registered primary test: {PRIMARY_TEST}. Everything else is exploratory.", ""]
    for name, s in report["configs"].items():
        lines += [f"## {name}", "", "| Metric | Value |", "|---|---|"]
        for k, v in s.items():
            if k == "accuracy_by_category":
                continue
            lines.append(f"| {k} | {fmt_rate(v) if isinstance(v, dict) and 'rate' in v else v} |")
        lines += ["", "Per-category strict accuracy:", ""]
        lines += [f"- {k}: {fmt_rate(v)}" for k, v in s["accuracy_by_category"].items()]
        lines.append("")
    for section in [k for k in report if k not in ("configs", "pre_registered_primary_test")]:
        lines += [f"## {section}", "", "```json", json.dumps(report[section], indent=1, default=str), "```", ""]
    (args.scores_dir / "report.md").write_text("\n".join(lines))
    print(f"wrote {args.scores_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
