#!/usr/bin/env python3
"""Same check as repro.py, with fhirpathpy (pinned 2.1.0) instead of octofhir-fhirpath, because the
Rust CLI re-parses the bundle per query and took over 12 minutes for one query on the largest
patient. Each patient's bundle is loaded once and all its queries run on it. Results use the same
comparison levels (repro.compare). Engine agreement with octofhir is measured separately
(--octo N: run both engines on N queries from the smallest patients and compare their outputs).

    ~/cfi/venvs/fhirpath/bin/python repro_py.py BENCHMARK_JSONL BUNDLE_DIR OUT_DIR --splits SPLITS [--workers 4]
        [--octo 60 --octo-exe PATH]
Question texts are never read or printed.
"""
from __future__ import annotations

import argparse
import json
import signal
import subprocess
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from repro import compare, needed_types, parse, pruned_bundle  # noqa: E402

TIMEOUT_S = 120


class _Timeout(Exception):
    pass


def _alarm(*_):
    raise _Timeout()


def to_json(v) -> str:
    def conv(x):
        if isinstance(x, (str, int, float, bool)) or x is None:
            return x
        if isinstance(x, (list, tuple)):
            return [conv(i) for i in x]
        if isinstance(x, dict):
            return {k: conv(i) for k, i in x.items()}
        return str(x)
    return json.dumps(conv(v if isinstance(v, list) else [v]), ensure_ascii=False)


def run_patient(args):
    pid, items, bundle_dir = args
    from fhirpathpy import evaluate
    signal.signal(signal.SIGALRM, _alarm)
    b = Path(bundle_dir) / f"{pid}.json"
    if not b.exists():
        return [{"id": r["id"], "category": "no_bundle", "L3": False} for r in items]
    bundle = json.loads(b.read_text(encoding="utf-8"))
    out = []
    for r in items:
        signal.alarm(TIMEOUT_S)
        try:
            ours = to_json(evaluate(bundle, r["query"]))
            err = None
        except _Timeout:
            ours, err = None, "timeout"
        except Exception as e:  # engine error
            ours, err = None, f"{type(e).__name__}: {str(e)[:200]}"
        finally:
            signal.alarm(0)
        if err:
            out.append({"id": r["id"], "category": "engine_error", "error": err, "L3": False})
            continue
        lv = compare(ours, r["answer"])
        cat = None
        if not lv["L3"]:
            po, pt = parse(ours), parse(r["answer"])
            cat = "ours_empty" if po == [] else "theirs_empty" if pt == [] else "differ"
        out.append({"id": r["id"], **lv, "category": cat, "ours": ours[:2000], "theirs": r["answer"][:2000]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("benchmark", type=Path)
    ap.add_argument("bundles", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--splits", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--octo", type=int, default=0)
    ap.add_argument("--octo-exe", default="")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(l) for l in open(a.benchmark, encoding="utf-8")]
    sp = json.load(open(a.splits))
    split_of = {p: "dev" for p in sp["dev"]} | {p: "test" for p in sp["test"]}
    meta = {r["id"]: {"template": r["question_template_id"], "patient": r["patient_id_hash"],
                      "split": split_of.get(r["patient_id_hash"], "not_in_index")} for r in rows}
    by_pid = defaultdict(list)
    for r in rows:
        by_pid[r["patient_id_hash"]].append(r)
    jobs = sorted(((p, it, str(a.bundles)) for p, it in by_pid.items()), key=lambda j: -len(j[1]))
    with Pool(a.workers) as pool:
        res = [x for part in pool.imap_unordered(run_patient, jobs) for x in part]
    res = [meta[x["id"]] | x for x in res]
    res.sort(key=lambda x: x["id"])
    with open(a.out / "repro_items.jsonl", "w", encoding="utf-8") as f:
        for x in res:
            f.write(json.dumps(x) + "\n")

    def tally(items):
        c = defaultdict(int)
        for x in items:
            c["n"] += 1
            for L in ("L0", "L1", "L2", "L3"):
                c[L] += bool(x.get(L))
            if x.get("category"):
                c["fail_" + x["category"]] += 1
        return dict(c)

    by_split, by_tmpl = defaultdict(list), defaultdict(list)
    for x in res:
        by_split[x["split"]].append(x)
        by_tmpl[x["template"]].append(x)
    summary = {"engine": "fhirpathpy 2.1.0", "all": tally(res), "by_split": {k: tally(v) for k, v in by_split.items()},
               "by_template": {k: tally(v) for k, v in sorted(by_tmpl.items())}}

    if a.octo:  # engine agreement on the smallest patients, where the Rust CLI is fast enough
        summ = json.load(open(a.bundles / "_summary.json"))
        small = sorted((p for p in summ if p in by_pid), key=lambda p: summ[p]["entries"])
        ours_by_id = {x["id"]: x.get("ours") for x in res}
        picked = [r for p in small for r in by_pid[p]][: a.octo]
        cache = a.out / "pruned"
        cache.mkdir(exist_ok=True)
        agree, n = 0, 0
        dis = []
        for r in picked:
            b = pruned_bundle(a.bundles / f"{r['patient_id_hash']}.json", needed_types(r["query"]), cache)
            p = subprocess.run([a.octo_exe, "evaluate", r["query"], "--input", str(b), "--output-format", "raw"],
                               capture_output=True, text=True, timeout=600)
            py = ours_by_id.get(r["id"])
            if p.returncode != 0 or py is None:
                dis.append({"id": r["id"], "why": "error", "octo_rc": p.returncode, "py": py is not None})
                n += 1
                continue
            same = compare(py, p.stdout.removesuffix("\n"))["L3"]
            agree += same
            n += 1
            if not same:
                dis.append({"id": r["id"], "template": r["question_template_id"], "octo": p.stdout[:300], "py": py[:300]})
        summary["engine_agreement"] = {"n": n, "agree_L3": agree, "patients": len({r["patient_id_hash"] for r in picked}),
                                       "disagreements": dis[:40]}
    (a.out / "repro_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: summary[k] for k in ("engine", "all", "by_split")}, indent=1))
    if a.octo:
        e = summary["engine_agreement"]
        print(f"engine agreement: {e['agree_L3']}/{e['n']} on {e['patients']} smallest patients")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
