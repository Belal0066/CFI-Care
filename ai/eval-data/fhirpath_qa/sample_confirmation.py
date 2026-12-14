#!/usr/bin/env python3
"""Draw the FHIRPath-QA confirmation sample: TEST patients only (eval/data/splits.json), only items
whose published answer reproduced on our data (repro.py, level L3), stratified by template.

Allocation: every template gets floor(n / T) items (or all it has, if fewer); the remaining slots go
to templates by largest remainder of n * available_t / available_total. Items inside a template are
drawn with a seeded RNG. Nothing about a question's text is used to choose it.

Each output row keeps the published fields plus `reference_date` (YYYY-MM-DD from `now`) and
`question_input`, the text both systems receive:
    "Reference date (for relative-time interpretation): YYYY-MM-DD.\n<question>"

    python sample_confirmation.py BENCHMARK_JSONL SPLITS_JSON REPRO_ITEMS_JSONL OUT_JSONL [--n 200 --seed 20261214]
also writes OUT_JSONL.manifest.json (source sha256, seed, counts per template, output sha256).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import defaultdict
from pathlib import Path

PREFIX = "Reference date (for relative-time interpretation): {}.\n"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def allocate(avail: dict[str, int], n: int) -> dict[str, int]:
    T = len(avail)
    base = n // T
    alloc = {t: min(base, c) for t, c in avail.items()}
    left = n - sum(alloc.values())
    total = sum(avail.values())
    rem = sorted(avail, key=lambda t: (-(n * avail[t] / total - alloc[t]), t))
    while left > 0:
        progressed = False
        for t in rem:
            if left and alloc[t] < avail[t]:
                alloc[t] += 1
                left -= 1
                progressed = True
        if not progressed:
            break
    return alloc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("benchmark", type=Path)
    ap.add_argument("splits", type=Path)
    ap.add_argument("repro", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20261214)
    a = ap.parse_args()
    test = set(json.load(open(a.splits))["test"])
    ok = {x["id"] for x in map(json.loads, open(a.repro, encoding="utf-8")) if x.get("L3")}
    pool = defaultdict(list)
    for r in map(json.loads, open(a.benchmark, encoding="utf-8")):
        if r["patient_id_hash"] in test and r["id"] in ok:
            pool[r["question_template_id"]].append(r)
    alloc = allocate({t: len(v) for t, v in pool.items()}, a.n)
    rng = random.Random(a.seed)
    out = []
    for t in sorted(pool):
        items = sorted(pool[t], key=lambda r: r["id"])
        for r in rng.sample(items, alloc[t]):
            d = r["now"][:10]
            out.append(r | {"reference_date": d, "question_input": PREFIX.format(d) + r["question"]})
    out.sort(key=lambda r: r["id"])
    with open(a.out, "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    man = {"source": str(a.benchmark), "source_sha256": sha(a.benchmark), "source_repo": "mooshifrew/fhirpath-qa@3b995f15aac7c56c8e98ea23e87eb34195727ca8",
           "splits_sha256": sha(a.splits), "repro_sha256": sha(a.repro), "seed": a.seed, "n": len(out),
           "patients": len({r["patient_id_hash"] for r in out}), "templates": len(alloc),
           "per_template": alloc, "pool_per_template": {t: len(v) for t, v in sorted(pool.items())},
           "output_sha256": sha(a.out)}
    Path(str(a.out) + ".manifest.json").write_text(json.dumps(man, indent=1))
    print(f"{len(out)} items, {man['patients']} patients, {man['templates']} templates; sha256 {man['output_sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
