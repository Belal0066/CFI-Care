#!/usr/bin/env python3
"""
Draws the enlarged Block A set (audit EV P1-1): 150-200 FHIR-AgentBench items from the
benchmark's TEST split, restricted to the eval TEST patients (eval/data/splits.json), sampled
proportionally to the benchmark's own distribution over primary gold resource type. Needs the
benchmark CSV, so it runs on the Lightning Studio (CPU), not on a laptop:

    python eval/sample_block_a.py --n 200 --out $EVAL_HOME/results/eval-v1/block-a-large.jsonl

Items already in Block A (a001-a020) are excluded. No more than `--template-cap` (default 8%)
of the sample may come from one question template, so the set is not 30 paraphrases of one
question. Answers and gold ids are the benchmark's own; no LLM is involved.
Run it with `eval.run --questions <out> --blocks A --experiment E004` for `full` and `naive_rag`;
the pre-registered primary test is E004 (see ai/docs/EVAL.md).

    power table for the chosen n:  python eval/sample_block_a.py --power-table 200
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.build_questions import agentbench_question_text, load_agentbench, primary_type  # noqa: E402
from eval.common import AGENTBENCH_CSV, QUESTION_SET, SPLITS_FILE, read_jsonl, write_jsonl  # noqa: E402
from eval.stats import wilson  # noqa: E402
from eval.stats_extra import mcnemar_power  # noqa: E402


def allocate_proportional(counts: dict[str, int], n: int) -> dict[str, int]:
    """Largest-remainder allocation of n draws over strata, never exceeding a stratum's size."""
    total = sum(counts.values())
    n = min(n, total)
    raw = {k: n * v / total for k, v in counts.items()}
    alloc = {k: min(counts[k], int(raw[k])) for k in counts}
    order = sorted(counts, key=lambda k: raw[k] - int(raw[k]), reverse=True)
    while sum(alloc.values()) < n:
        progressed = False
        for k in order:
            if sum(alloc.values()) >= n:
                break
            if alloc[k] < counts[k]:
                alloc[k] += 1
                progressed = True
        if not progressed:
            break
    return alloc


def sample_large(bench: list[dict], test_patients: set[str], exclude_qids: set[str], n: int,
                 seed: int = 20260930, template_cap: float = 0.08) -> list[dict]:
    pool = [r for r in bench if r["bench_split"] == "test" and r["patient_id"] in test_patients
            and r["question_id"] not in exclude_qids]
    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in sorted(pool, key=lambda r: r["question_id"]):
        by_type[primary_type(r)].append(r)
    alloc = allocate_proportional({t: len(v) for t, v in by_type.items()}, n)
    rng = random.Random(seed)
    cap = max(1, int(template_cap * n))
    per_template: Counter = Counter()
    chosen: list[dict] = []
    for t in sorted(by_type):
        rows = by_type[t][:]
        rng.shuffle(rows)
        taken = 0
        for r in rows:
            if taken >= alloc[t]:
                break
            if per_template[r["template"]] >= cap:
                continue
            per_template[r["template"]] += 1
            chosen.append(r)
            taken += 1
    return chosen


def to_items(rows: list[dict]) -> list[dict]:
    items = []
    for i, r in enumerate(sorted(rows, key=lambda r: r["question_id"]), 1):
        empty = not r["gold"] and not r["gold_excluded"]
        items.append({
            "id": f"l{i:03d}", "block": "A", "source": "FHIR-AgentBench", "source_question_id": r["question_id"],
            "patient_id": r["patient_id"], "question": agentbench_question_text(r), "question_original": r["question_raw"],
            "expected_answer": r["true_answer"], "answer_kind": "empty" if empty else "value",
            "gold_resource_ids": [f"{t}/{x}" for t, ids in sorted(r["gold"].items()) for x in ids],
            "gold_excluded_ids": [f"{t}/{x}" for t, ids in sorted(r["gold_excluded"].items()) for x in ids],
            "must_have": [], "expected_tools": [], "answerable": True, "category": primary_type(r),
        })
    return items


def power_table(ns=(30, 50, 100, 150, 200), gains=(0.05, 0.10, 0.15, 0.20, 0.25, 0.30)) -> dict:
    """Exact McNemar power (better arm also breaks 5% of items) and Wilson half-width at 50% and 70%."""
    out = {}
    for n in ns:
        row = {f"+{int(g * 100)}": round(mcnemar_power(n, g), 2) for g in gains}
        gain80 = next((g / 100 for g in range(1, 60) if mcnemar_power(n, g / 100) >= 0.80), None)
        w50, w70 = wilson(n // 2, n), wilson(round(0.7 * n), n)
        row["smallest_net_gain_80pct_power"] = gain80
        row["wilson_ci_at_50pct"] = [round(w50[0], 3), round(w50[1], 3)]
        row["wilson_ci_at_70pct"] = [round(w70[0], 3), round(w70[1], 3)]
        out[str(n)] = row
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agentbench-csv", type=Path, default=AGENTBENCH_CSV)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20260930)
    ap.add_argument("--template-cap", type=float, default=0.08)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--power-table", type=int, default=None, help="print the power table (no data needed) and exit")
    args = ap.parse_args()

    if args.power_table:
        print(json.dumps(power_table((30, 50, 100, 150, args.power_table)), indent=1))
        return 0
    if args.out is None:
        ap.error("--out is required")
    splits = json.load(open(SPLITS_FILE))
    used = {x["source_question_id"] for x in read_jsonl(QUESTION_SET) if x.get("source_question_id")}
    rows = sample_large(load_agentbench(args.agentbench_csv), set(splits["test"]), used, args.n, args.seed, args.template_cap)
    items = to_items(rows)
    write_jsonl(args.out, items)
    print(f"wrote {len(items)} items to {args.out}")
    print("by type:", dict(Counter(x["category"] for x in items)))
    print("distinct templates:", len({r["template"] for r in rows}), "patients:", len({x["patient_id"] for x in items}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
