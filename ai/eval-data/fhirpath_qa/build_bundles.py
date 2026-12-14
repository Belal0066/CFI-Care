#!/usr/bin/env python3
"""Build one FHIR collection Bundle per patient from the MIMIC-IV FHIR demo NDJSON, to approximate
the Patient/$everything bundles FHIRPath-QA evaluated its queries on.

FHIRPath-QA (mooshifrew/fhirpath-qa @ 3b995f15) exported, from a HAPI server loaded with the demo
2.1.0 NDJSON: Patient/$everything with _include Encounter:location, Encounter:service-provider,
Encounter:participant-individual, Observation:specimen, MedicationAdministration:request and
_revinclude Provenance:target, saved as a "collection" bundle. HAPI's $everything also returns the
resources the compartment resources reference. This script takes:
  * every resource whose JSON references Patient/<id> (the patient compartment), plus the Patient;
  * every resource referenced from those (one level: Medication, Location, Organization, ...).
Entry order is NDJSON file order, which may differ from HAPI's; queries that take .first() without
.sort() would show that as a mismatch in repro.py.

    python build_bundles.py FHIR_NDJSON_DIR OUT_DIR [--patients uuid,uuid,...]
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path

PAT_REF = re.compile(r'"Patient/([0-9a-f-]{36})"')
ANY_REF = re.compile(r'"reference"\s*:\s*"([A-Za-z]+)/([^"/]+)"')


def ndjson_files(d: Path):
    return sorted(p for p in d.rglob("*") if p.name.endswith((".ndjson", ".ndjson.gz")))


def open_text(p: Path):
    return gzip.open(p, "rt", encoding="utf-8") if p.suffix == ".gz" else open(p, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fhir_dir", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--patients", default="", help="comma-separated Patient ids (default: all)")
    a = ap.parse_args()
    want = set(filter(None, a.patients.split(",")))
    a.out_dir.mkdir(parents=True, exist_ok=True)
    tmp = a.out_dir / "_lines"
    tmp.mkdir(exist_ok=True)

    # pass 1: route each line to its patient's temp file; keep non-patient resources in memory by key
    shared: dict[tuple[str, str], str] = {}
    refs: dict[str, set[tuple[str, str]]] = defaultdict(set)
    handles: dict[str, object] = {}
    counts: dict[str, int] = defaultdict(int)
    for f in ndjson_files(a.fhir_dir):
        with open_text(f) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                pids = {r["id"]} if r["resourceType"] == "Patient" else set(PAT_REF.findall(line))
                if not pids:
                    shared[(r["resourceType"], r["id"])] = line
                    continue
                for pid in pids:
                    if want and pid not in want:
                        continue
                    if pid not in handles:
                        handles[pid] = open(tmp / f"{pid}.ndjson", "w", encoding="utf-8")
                    handles[pid].write(line + "\n")
                    counts[pid] += 1
                    for t, i in ANY_REF.findall(line):
                        if t != "Patient":
                            refs[pid].add((t, i))
    for h in handles.values():
        h.close()

    # pass 2: write bundles
    summary = {}
    for pid in sorted(handles):
        entries, seen = [], set()
        for line in open(tmp / f"{pid}.ndjson", encoding="utf-8"):
            r = json.loads(line)
            k = (r["resourceType"], r["id"])
            if k not in seen:
                seen.add(k)
                entries.append({"resource": r})
        added = 0
        for k in sorted(refs[pid]):
            if k not in seen and k in shared:
                seen.add(k)
                entries.append({"resource": json.loads(shared[k])})
                added += 1
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": entries}
        (a.out_dir / f"{pid}.json").write_text(json.dumps(bundle), encoding="utf-8")
        (tmp / f"{pid}.ndjson").unlink()
        summary[pid] = {"compartment": counts[pid], "referenced_added": added, "entries": len(entries)}
    tmp.rmdir()
    (a.out_dir / "_summary.json").write_text(json.dumps(summary, indent=1))
    print(f"{len(summary)} bundles; shared resources seen {len(shared)}; "
          f"entries min {min(s['entries'] for s in summary.values())} max {max(s['entries'] for s in summary.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
