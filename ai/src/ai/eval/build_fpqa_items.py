"""
Runner items (block "Q") from FHIRPath-QA rows, with one input rule for every arm and both sets:

    question = "Reference date (for relative-time interpretation): YYYY-MM-DD.\\n" + strip_patient_identifiers(question)

(the reference-date line is the logged input-format deviation for the baseline; the subject id is
removed as for every FHIR-AgentBench item). The `question_input` field written by
eval-data/fhirpath_qa/sample_confirmation.py is not used: runner items come only from here.

    dev-handcheck: N items from DEV patients only (extractor hand check, METRICS_v2 section 1),
                   seeded, round-robin over answer types so every type is covered.
    confirm:       every row of a verified confirm.jsonl, unchanged order.

    python eval/build_fpqa_items.py dev-handcheck BENCHMARK SPLITS TYPES OUT.jsonl [--n 50 --seed 20261214]
    python eval/build_fpqa_items.py confirm CONFIRM.jsonl TYPES OUT.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.common import strip_patient_identifiers  # noqa: E402

PREFIX = "Reference date (for relative-time interpretation): {}.\n"


def to_item(r: dict, types: dict, prefix_id: str) -> dict:
    d = r["now"][:10]
    t = r["question_template_id"]
    return {"id": f"{prefix_id}{r['id']}", "block": "Q", "source": "FHIRPath-QA@3b995f15",
            "source_question_id": r["id"], "patient_id": r["patient_id_hash"],
            "question": PREFIX.format(d) + strip_patient_identifiers(r["question"]),
            "question_original": r["question"], "reference_date": d, "question_template_id": t,
            "answer": r["answer"], "answer_type": types[t]["answer_type"], "breakdown": types[t]["breakdown"]}


def dev_handcheck(rows, dev: set, types: dict, n: int, seed: int) -> list[dict]:
    by = defaultdict(list)
    for r in sorted((r for r in rows if r["patient_id_hash"] in dev), key=lambda r: str(r["id"])):
        by[types[r["question_template_id"]]["answer_type"]].append(r)
    rng = random.Random(seed)
    for k in sorted(by):
        rng.shuffle(by[k])
    keys, out, i = sorted(by), [], 0
    while len(out) < n and any(by.values()):
        k = keys[i % len(keys)]
        if by[k]:
            out.append(by[k].pop())
        i += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("dev-handcheck")
    h.add_argument("benchmark", type=Path)
    h.add_argument("splits", type=Path)
    h.add_argument("types", type=Path)
    h.add_argument("out", type=Path)
    h.add_argument("--n", type=int, default=50)
    h.add_argument("--seed", type=int, default=20261214)
    c = sub.add_parser("confirm")
    c.add_argument("confirm", type=Path)
    c.add_argument("types", type=Path)
    c.add_argument("out", type=Path)
    a = ap.parse_args()
    types = json.loads(a.types.read_text())
    if a.cmd == "dev-handcheck":
        rows = [json.loads(line) for line in open(a.benchmark, encoding="utf-8")]
        dev = set(json.loads(a.splits.read_text())["dev"])
        items = [to_item(r, types, "qd-") for r in dev_handcheck(rows, dev, types, a.n, a.seed)]
    else:
        items = [to_item(json.loads(line), types, "qc-") for line in open(a.confirm, encoding="utf-8")]
    with open(a.out, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    by = defaultdict(int)
    for it in items:
        by[it["answer_type"]] += 1
    print(f"{len(items)} items -> {a.out}; by answer type {dict(sorted(by.items()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
