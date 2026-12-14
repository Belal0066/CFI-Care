#!/usr/bin/env python3
"""Check the rag-v2 record sentences on DEV patients only (eval/data/splits.json).

Renders every resource of the dev patients from the MIMIC NDJSON and reports, per source file:
count, share rendered as "unnamed", share with an id or URL leak, a missing date, and sentence length
(words, median and max). Writes a reading sample of N sentences, stratified by source file, seeded.

    python scripts/check_record_text.py FHIR_NDJSON_DIR SPLITS_JSON OUT_DIR [--sample 50]
"""
from __future__ import annotations

import argparse
import gzip
import json
import random
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.ingestion.record_text import build_context, render  # noqa: E402

CODE_NAME = re.compile(r"\d{6,}|[A-Z0-9/]*\d[A-Z0-9/]*")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PAT_REF = re.compile(r'"Patient/([0-9a-f-]{36})"')
SHARED = ("MimicMedication.ndjson", "MimicMedicationMix.ndjson", "MimicLocation.ndjson", "MimicOrganization.ndjson")


def lines(p: Path):
    with (gzip.open(p, "rt", encoding="utf-8") if p.suffix == ".gz" else open(p, encoding="utf-8")) as f:
        for line in f:
            if line.strip():
                yield line


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fhir_dir", type=Path)
    ap.add_argument("splits", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--seed", type=int, default=20261214)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    dev = set(json.load(open(a.splits))["dev"])
    files = sorted(p for p in a.fhir_dir.rglob("*.ndjson*"))

    # context: shared resources + encounters of dev patients
    ctx_res = []
    for p in files:
        if p.name.startswith(SHARED):
            ctx_res += [json.loads(l) for l in lines(p)]
        elif p.name.startswith(("MimicEncounter", "MimicMedicationRequest")):
            ctx_res += [json.loads(l) for l in lines(p) if set(PAT_REF.findall(l)) & dev]
    ctx = build_context(ctx_res)

    stats = defaultdict(lambda: {"n": 0, "unnamed": 0, "code_name": 0, "leak": 0, "no_date": 0, "words": []})
    pool = defaultdict(list)
    for p in files:
        if p.name.startswith(SHARED):
            continue
        name = p.name.split(".")[0]
        for l in lines(p):
            r = json.loads(l)
            pid = r["id"] if r["resourceType"] == "Patient" else next(iter(PAT_REF.findall(l)), None)
            if pid not in dev:
                continue
            out = render(r, ctx)
            s = stats[name]
            s["n"] += 1
            s["unnamed"] += "unnamed" in out.text
            head = out.text.split(":", 1)[-1].split(",")[0].strip().rstrip(".")
            s["code_name"] += bool(CODE_NAME.fullmatch(head))
            s["leak"] += bool("http" in out.text or UUID.search(out.text))
            s["no_date"] += not out.fields["date"]
            s["words"].append(len(out.text.split()))
            pool[name].append(out.text)

    report = {k: {"n": v["n"], "unnamed": v["unnamed"], "code_name": v["code_name"], "leak": v["leak"], "no_date": v["no_date"],
                  "words_median": st.median(v["words"]), "words_max": max(v["words"])}
              for k, v in sorted(stats.items())}
    (a.out / "record_text_check.json").write_text(json.dumps(report, indent=1))
    rng = random.Random(a.seed)
    names = sorted(pool)
    per = max(1, a.sample // len(names))
    sample = [(n, t) for n in names for t in rng.sample(pool[n], min(per, len(pool[n])))]
    (a.out / "record_text_sample.txt").write_text("".join(f"[{n}] {t}\n" for n, t in sample))
    for k, v in report.items():
        print(f"{k:42s} n={v['n']:7d} unnamed={v['unnamed']:5d} code_name={v['code_name']:5d} leak={v['leak']:3d} no_date={v['no_date']:6d} "
              f"words med={v['words_median']} max={v['words_max']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
