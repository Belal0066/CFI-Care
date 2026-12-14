#!/usr/bin/env python3
"""Re-run every FHIRPath-QA query on bundles built from OUR NDJSON (build_bundles.py) with the engine
FHIRPath-QA used (octofhir-fhirpath 0.4.24, `evaluate QUERY --input BUNDLE --output-format raw`),
and compare with the published answers. Mechanical: question texts are never read or printed.

Comparison levels (each includes the ones above it):
  L0 exact     the engine's raw stdout equals the published answer string
  L1 json      both parse as JSON and are equal
  L2 values    element-wise after normalisation: strings stripped; numbers as exact decimals
               (1.0 == 1); date-times with an offset compared as UTC instants; date-only and
               offset-less values compared as written
  L3 unordered L2 compared as multisets (order ignored)
Failure categories for items that fail L3: no_bundle, engine_error, ours_empty, theirs_empty, differ.

    python repro.py BENCHMARK_JSONL BUNDLE_DIR FHIRPATH_EXE OUT_DIR [--workers 3]
writes OUT_DIR/repro_items.jsonl (id, template, patient, levels, category, our output) and
OUT_DIR/repro_summary.json (counts overall, by our split and by template).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


def parse(s: str):
    try:
        v = json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return None
    return v if isinstance(v, list) else [v]


def norm(x):
    if isinstance(x, bool) or x is None:
        return ("b", x)
    if isinstance(x, (int, float)):
        return ("n", Decimal(str(x)).normalize())
    if isinstance(x, str):
        s = x.strip()
        try:
            return ("n", Decimal(s).normalize()) if s and s.lstrip("-").replace(".", "", 1).isdigit() else _dt(s)
        except InvalidOperation:
            return ("s", s)
    return ("j", json.dumps(x, sort_keys=True))


def _dt(s: str):
    if len(s) >= 19 and s[4] == "-" and "T" in s:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if d.tzinfo is not None:
                return ("t", d.astimezone(timezone.utc).isoformat())
            return ("t0", d.isoformat())
        except ValueError:
            pass
    return ("s", s)


def compare(ours: str, theirs: str) -> dict:
    lv = {"L0": ours == theirs}
    po, pt = parse(ours), parse(theirs)
    lv["L1"] = lv["L0"] or (po is not None and po == pt)
    if po is None or pt is None:
        lv["L2"] = lv["L1"]
        lv["L3"] = lv["L1"]
        return lv
    no, nt = [norm(x) for x in po], [norm(x) for x in pt]
    lv["L2"] = lv["L1"] or no == nt
    lv["L3"] = lv["L2"] or Counter(no) == Counter(nt)
    return lv


RESOLVE_TYPES = {"medicationReference": {"Medication"}, "encounter": {"Encounter"}, "context": {"Encounter"},
                 "specimen": {"Specimen"}, "hasMember": {"Observation"}, "derivedFrom": {"Observation"},
                 "location": {"Location"}}
ALWAYS = {"Medication", "Location", "Organization"}


def needed_types(query: str):
    """Resource types a query can reach: its resourceType guards, what it resolve()s, and the small
    shared types. None if the query reads Bundle.entry without a resourceType guard (then use the
    full bundle)."""
    acc = len(re.findall(r"Bundle\.entry\.resource", query))
    guards = re.findall(r"Bundle\.entry\.resource\.where\(resourceType\s*=\s*'(\w+)'", query)
    if acc != len(guards) or re.search(r"Bundle\.entry(?!\.resource)", query):
        return None
    t = set(guards) | ALWAYS
    for m in re.findall(r"(\w+)\.resolve\(\)", query):
        if m not in RESOLVE_TYPES:
            return None
        t |= RESOLVE_TYPES[m]
    return frozenset(t)


_prune_lock = threading.Lock()


def pruned_bundle(full: Path, types, cache: Path) -> Path:
    if types is None:
        return full
    out = cache / f"{full.stem}__{'-'.join(sorted(types))}.json"
    with _prune_lock:
        if not out.exists():
            b = json.loads(full.read_text(encoding="utf-8"))
            b["entry"] = [e for e in b["entry"] if e["resource"]["resourceType"] in types]
            out.write_text(json.dumps(b), encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("benchmark", type=Path)
    ap.add_argument("bundles", type=Path)
    ap.add_argument("exe")
    ap.add_argument("out", type=Path)
    ap.add_argument("--splits", type=Path, default=None, help="eval/data/splits.json, to report by our split")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--prune", action="store_true", help="give each query a bundle of only the types it can reach")
    ap.add_argument("--limit", type=int, default=None, help="first N rows only (timing)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(l) for l in open(a.benchmark, encoding="utf-8")][: a.limit]
    cache = a.out / "pruned"
    cache.mkdir(exist_ok=True)
    split_of = {}
    if a.splits:
        sp = json.load(open(a.splits))
        split_of = {p: "dev" for p in sp["dev"]} | {p: "test" for p in sp["test"]}

    def run(r: dict) -> dict:
        pid = r["patient_id_hash"]
        out = {"id": r["id"], "template": r["question_template_id"], "patient": pid,
               "split": split_of.get(pid, "not_in_index")}
        b = a.bundles / f"{pid}.json"
        if not b.exists():
            return out | {"category": "no_bundle", "L3": False}
        if a.prune:
            b = pruned_bundle(b, needed_types(r["query"]), cache)
            out["pruned"] = b.name != f"{pid}.json"
        try:
            p = subprocess.run([a.exe, "evaluate", r["query"], "--input", str(b), "--output-format", "raw"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=a.timeout)
        except subprocess.TimeoutExpired:
            return out | {"category": "engine_error", "error": "timeout", "L3": False}
        if p.returncode != 0:
            return out | {"category": "engine_error", "error": (p.stderr or "")[-300:], "L3": False}
        ours = p.stdout.removesuffix("\n")
        lv = compare(ours, r["answer"])
        cat = None
        if not lv["L3"]:
            po, pt = parse(ours), parse(r["answer"])
            cat = "ours_empty" if po == [] else "theirs_empty" if pt == [] else "differ"
        return out | lv | {"category": cat, "ours": ours[:2000], "theirs": r["answer"][:2000]}

    with ThreadPoolExecutor(a.workers) as ex:
        res = list(ex.map(run, rows))
    with open(a.out / "repro_items.jsonl", "w", encoding="utf-8") as f:
        for x in res:
            f.write(json.dumps(x) + "\n")

    def tally(items):
        c = Counter()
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
    summary = {"all": tally(res), "by_split": {k: tally(v) for k, v in by_split.items()},
               "by_template": {k: tally(v) for k, v in sorted(by_tmpl.items())}}
    (a.out / "repro_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({"all": summary["all"], "by_split": summary["by_split"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
