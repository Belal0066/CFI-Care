#!/usr/bin/env python3
"""Draw the FHIRPath-QA confirmation set by the rule frozen in ai/docs/METRICS_v2.md section 2:
draw first, verify every drawn item with no time cap, replace only true failures.

  draw    -> OUT/candidates.jsonl (every pool item with its template, size bucket and seeded rank) and
             OUT/draw.jsonl (the first 200 by the rule). Uses no verification result.
  verify  -> runs octofhir-fhirpath (no time cap, type-pruned bundles) on drawn items, replaces true
             failures (different answer or engine error) from the same template and bucket in seeded
             order, and writes OUT/confirm.jsonl, OUT/verification.jsonl and OUT/manifest.json.

Pool: test patients (eval/data/splits.json) present in our index. Size buckets from index record counts:
S < 2928, M 2928..8970, L >= 8971. Question texts are never printed.

    python sample_confirmation.py draw   BENCHMARK SPLITS PATIENT_SIZES OUT [--n 200 --seed 20261214]
    python sample_confirmation.py verify OUT BUNDLE_DIR FHIRPATH_EXE [--workers 4]
PATIENT_SIZES: rag_patients.json ({"patients": [{"id", "total"}]}).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from repro import compare, needed_types, pruned_bundle  # noqa: E402

PREFIX = "Reference date (for relative-time interpretation): {}.\n"
CUT_M, CUT_L = 2928, 8971
ORDER = ("L", "M", "S")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def bucket(n: int) -> str:
    return "L" if n >= CUT_L else "M" if n >= CUT_M else "S"


def allocate(avail: dict[str, int], n: int) -> dict[str, int]:
    T = len(avail)
    alloc = {t: min(n // T, c) for t, c in avail.items()}
    total = sum(avail.values())
    rem = sorted(avail, key=lambda t: (-(n * avail[t] / total - alloc[t]), t))
    left = n - sum(alloc.values())
    while left > 0:
        moved = False
        for t in rem:
            if left and alloc[t] < avail[t]:
                alloc[t] += 1
                left -= 1
                moved = True
        if not moved:
            break
    return alloc


def template_order(items: list[dict], seed: int, template: str) -> list[dict]:
    """Seeded order inside each bucket, then round-robin L, M, S (skipping empty buckets)."""
    per = {b: sorted((r for r in items if r["size_bucket"] == b), key=lambda r: r["id"]) for b in ORDER}
    for b in ORDER:
        random.Random(f"{seed}:{template}:{b}").shuffle(per[b])
    out, i = [], 0
    while any(per.values()):
        b = ORDER[i % 3]
        if per[b]:
            out.append(per[b].pop(0))
        i += 1
    return out


def cmd_draw(a) -> int:
    a.out.mkdir(parents=True, exist_ok=True)
    test = set(json.load(open(a.splits))["test"])
    size = {p["id"]: p["total"] for p in json.load(open(a.sizes))["patients"]}
    pool = defaultdict(list)
    for r in map(json.loads, open(a.benchmark, encoding="utf-8")):
        pid = r["patient_id_hash"]
        if pid in test and pid in size:
            d = r["now"][:10]
            pool[r["question_template_id"]].append(r | {
                "size_bucket": bucket(size[pid]), "patient_records": size[pid],
                "reference_date": d, "question_input": PREFIX.format(d) + r["question"]})
    alloc = allocate({t: len(v) for t, v in pool.items()}, a.n)
    cands, draw = [], []
    for t in sorted(pool):
        for rank, r in enumerate(template_order(pool[t], a.seed, t)):
            row = r | {"template_rank": rank}
            cands.append(row)
            if rank < alloc[t]:
                draw.append(row)
    for name, rows in (("candidates.jsonl", cands), ("draw.jsonl", draw)):
        with open(a.out / name, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    man = {"rule": "ai/docs/METRICS_v2.md section 2", "seed": a.seed, "n": len(draw),
           "source_sha256": sha(a.benchmark), "splits_sha256": sha(a.splits), "sizes_sha256": sha(a.sizes),
           "cuts": {"M": CUT_M, "L": CUT_L}, "alloc": alloc,
           "draw_by_bucket": {b: sum(r["size_bucket"] == b for r in draw) for b in ORDER},
           "pool_by_bucket": {b: sum(r["size_bucket"] == b for r in cands) for b in ORDER},
           "draw_sha256": sha(a.out / "draw.jsonl"), "candidates_sha256": sha(a.out / "candidates.jsonl")}
    (a.out / "draw_manifest.json").write_text(json.dumps(man, indent=1))
    print(f"drew {len(draw)} of {len(cands)} ({len(alloc)} templates); by bucket {man['draw_by_bucket']}; "
          f"pool by bucket {man['pool_by_bucket']}")
    return 0


def cmd_verify(a) -> int:
    cands = [json.loads(l) for l in open(a.out / "candidates.jsonl", encoding="utf-8")]
    draw_ids = [json.loads(l)["id"] for l in open(a.out / "draw.jsonl", encoding="utf-8")]
    by_id = {r["id"]: r for r in cands}
    cache = a.out / "pruned"
    cache.mkdir(exist_ok=True)
    vfile = a.out / "verification.jsonl"
    done = {}
    if vfile.exists():  # resume
        for l in open(vfile, encoding="utf-8"):
            x = json.loads(l)
            done[x["id"]] = x

    def verify(r: dict) -> dict:
        if r["id"] in done:
            return done[r["id"]]
        b = pruned_bundle(a.bundles / f"{r['patient_id_hash']}.json", needed_types(r["query"]), cache)
        p = subprocess.run([a.exe, "evaluate", r["query"], "--input", str(b), "--output-format", "raw"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            x = {"id": r["id"], "ok": False, "reason": "engine_error", "detail": (p.stderr or "")[-200:]}
        else:
            ours = p.stdout.removesuffix("\n")
            ok = compare(ours, r["answer"])["L3"]
            x = {"id": r["id"], "ok": ok, "reason": None if ok else "different_answer", "ours": ours[:500]}
        x |= {"template": r["question_template_id"], "size_bucket": r["size_bucket"]}
        with open(vfile, "a", encoding="utf-8") as f:
            f.write(json.dumps(x) + "\n")
        done[r["id"]] = x
        return x

    # candidates per template, in seeded order per bucket
    per_tb = defaultdict(list)
    for r in sorted(cands, key=lambda r: (r["question_template_id"], r["template_rank"])):
        per_tb[(r["question_template_id"], r["size_bucket"])].append(r["id"])
    per_t = defaultdict(list)
    for r in sorted(cands, key=lambda r: (r["question_template_id"], r["template_rank"])):
        per_t[r["question_template_id"]].append(r["id"])
    pool_n = {t: len(v) for t, v in per_t.items()}
    total, n_target = sum(pool_n.values()), len(draw_ids)
    alloc = dict(json.loads((a.out / "draw_manifest.json").read_text())["alloc"])
    used = set(draw_ids)
    final, replacements = [], []
    pending = list(draw_ids)
    with ThreadPoolExecutor(a.workers) as ex:
        while pending:
            results = list(ex.map(lambda i: verify(by_id[i]), pending))
            nxt = []
            for i, x in zip(pending, results):
                if x["ok"]:
                    final.append(i)
                    continue
                r = by_id[i]
                t, b = r["question_template_id"], r["size_bucket"]
                order = [b] + [o for o in ORDER[ORDER.index(b) + 1:] + ORDER[:ORDER.index(b)]]
                rep = next((c for bb in order for c in per_tb[(t, bb)] if c not in used), None)
                moved_to = None
                if rep is None:  # template exhausted: slot to the template with the largest remaining remainder
                    alloc[t] -= 1
                    open_t = [u for u in per_t if any(c not in used for c in per_t[u])]
                    if open_t:
                        moved_to = min(open_t, key=lambda u: (-(n_target * pool_n[u] / total - alloc[u]), u))
                        alloc[moved_to] += 1
                        rep = next(c for c in per_t[moved_to] if c not in used)
                replacements.append({"failed": i, "template": t, "bucket": b, "reason": x["reason"], "replacement": rep,
                                     "replacement_bucket": by_id[rep]["size_bucket"] if rep else None,
                                     "slot_moved_to_template": moved_to})
                if rep:
                    used.add(rep)
                    nxt.append(rep)
            pending = nxt
    short = len(draw_ids) - len(final)
    rows = sorted((by_id[i] for i in final), key=lambda r: r["id"])
    with open(a.out / "confirm.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    rep_by_bucket = defaultdict(int)
    for x in replacements:
        rep_by_bucket[x["bucket"]] += 1
    man = {"n_final": len(rows), "short_of_target": short,
           "note_short": "the whole pool ran out of verifiable items" if short else None,
           "final_alloc": alloc,
           "verified_total": len(done), "replacements": len(replacements), "replacements_by_bucket": dict(rep_by_bucket),
           "final_by_bucket": {b: sum(r["size_bucket"] == b for r in rows) for b in ORDER},
           "engine": "octofhir-fhirpath v0.4.24 release asset (reports 0.4.23), no time cap, type-pruned bundles",
           "confirm_sha256": sha(a.out / "confirm.jsonl"), "replacement_log": replacements}
    (a.out / "manifest.json").write_text(json.dumps(man, indent=1))
    print(f"final {len(rows)}; replacements {len(replacements)} by bucket {dict(rep_by_bucket)}; short {short}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("benchmark", type=Path)
    d.add_argument("splits", type=Path)
    d.add_argument("sizes", type=Path)
    d.add_argument("out", type=Path)
    d.add_argument("--n", type=int, default=200)
    d.add_argument("--seed", type=int, default=20261214)
    v = sub.add_parser("verify")
    v.add_argument("out", type=Path)
    v.add_argument("bundles", type=Path)
    v.add_argument("exe")
    v.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    return cmd_draw(a) if a.cmd == "draw" else cmd_verify(a)


if __name__ == "__main__":
    raise SystemExit(main())
