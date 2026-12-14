#!/usr/bin/env python3
"""Candidate pairs between FHIRPath-QA templates and FHIR-AgentBench templates, for a hand count of
how many templates the two benchmarks share (both derive from EHRSQL). Uses template texts only:
FHIRPath-QA's id2question_templates.json (one template sentence per template id) and the `template` column
of FHIR-AgentBench's CSV. No benchmark question is read.

Similarity: token Jaccard after lowercasing and replacing placeholders ({...}, [...], <...>) and
numbers with one token; a list value is scored by its best paraphrase. Writes the
top 3 FHIR-AgentBench templates per FHIRPath-QA template to a review sheet; the match/no-match label
is added by hand and is the reported number.

    python template_overlap.py id2question_templates.json AGENTBENCH_CSV OUT_TSV
"""
from __future__ import annotations

import csv
import json
import re
import sys

PH = re.compile(r"\{[^}]*\}|\[[^\]]*\]|<[^>]*>|\b\d+(\.\d+)?\b")
TOK = re.compile(r"[a-z]+")


def toks(s: str) -> frozenset:
    return frozenset(TOK.findall(PH.sub(" ph ", s.lower())))


def jac(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def main() -> int:
    fp_path, ab_path, out = sys.argv[1:4]
    fp = json.load(open(fp_path, encoding="utf-8"))
    csv.field_size_limit(10**9)
    ab = sorted({r["template"] for r in csv.DictReader(open(ab_path, encoding="utf-8")) if r.get("template")})
    abt = [(t, toks(t)) for t in ab]
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["fpqa_template_id", "fpqa_example_paraphrase", "rank", "score", "agentbench_template", "match(y/n)"])
        for tid, paras in sorted(fp.items()):
            paras = [paras] if isinstance(paras, str) else paras
            pt = [toks(p) for p in paras]
            scored = sorted(((max(jac(p, t) for p in pt), s) for s, t in abt), reverse=True)[:3]
            for rank, (sc, s) in enumerate(scored, 1):
                w.writerow([tid, paras[0] if rank == 1 else "", rank, f"{sc:.2f}", s, ""])
    print(f"{len(fp)} FHIRPath-QA templates x {len(ab)} FHIR-AgentBench templates -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
