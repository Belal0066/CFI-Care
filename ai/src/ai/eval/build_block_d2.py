#!/usr/bin/env python3
"""
Block D2 (audit EV P1-5): plausible-but-absent, false-premise questions, verified by code.

Block D (8 items) asks about data a FHIR record never holds (notes, reports), which a
similarity gate and a plain "say if the record lacks it" prompt both decline easily. The
case the system card names as its weakness, "detects unrelated, not absent", needs
questions that look answerable: a lab common in the cohort that THIS patient never had, a
drug common in the cohort that THIS patient was never ordered, a diagnosis common in the
cohort that THIS patient never had. Absence is checked against every NDJSON line of the
patient (a case-insensitive substring over the whole resource text), so a term that appears
anywhere in the patient's data disqualifies the pair.

Needs the MIMIC NDJSON; runs on the Lightning Studio (CPU):

    python eval/build_block_d2.py --n 27 --out $EVAL_HOME/results/eval-v1/block-d2.jsonl

Items are `block: D`, ids n001..., `premise_kind` lab | drug | diagnosis. Run them with
`eval.run --questions <out> --blocks D --experiment E006`. They are scored like Block D
(abstained flag, judge reading of the text), reported separately from the 8 easy items.
"""
from __future__ import annotations

import argparse
import gzip
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.build_questions import PatientIndex, display, patient_of  # noqa: E402
from eval.common import FHIR_DIR, SPLITS_FILE, write_jsonl  # noqa: E402

TEMPLATES = {
    "lab": "What was the patient's most recent {term} result?",
    "drug": "What dose of {term} was the patient last prescribed?",
    "diagnosis": "When was the patient first diagnosed with {term}?",
}


def build_vocab(idx: PatientIndex, patients: list[str], top: int = 40) -> dict[str, list[str]]:
    """The most common lab, drug and diagnosis names in the cohort (plausible questions)."""
    labs, drugs, dx = Counter(), Counter(), Counter()
    for p in patients:
        labs.update({display(r) for r in idx.get(p, "MimicObservationLabevents") if display(r)})
        drugs.update({display(r) for r in idx.get(p, "MimicMedicationRequest") if display(r)})
        dx.update({display(r) for r in idx.get(p, "MimicCondition") if display(r)})
    clean = lambda c: [t for t, _ in c.most_common(top) if 3 <= len(t) <= 60]  # noqa: E731
    return {"lab": clean(labs), "drug": clean(drugs), "diagnosis": clean(dx)}


def scan_presence(fhir_dir: Path, pairs: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """One pass over every NDJSON line: which (patient, term) pairs occur anywhere in the patient's data."""
    by_patient: dict[str, list[str]] = defaultdict(list)
    for pid, term in pairs:
        by_patient[pid].append(term)
    found: set[tuple[str, str]] = set()
    for path in sorted(fhir_dir.glob("*.ndjson*")):
        opener = gzip.open if str(path).endswith(".gz") else open
        with opener(path, "rt") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    pid = patient_of(json.loads(line))
                except json.JSONDecodeError:
                    continue
                if pid in by_patient:
                    low = line.lower()
                    for term in by_patient[pid]:
                        if term.lower() in low:
                            found.add((pid, term))
    return found


def choose_items(candidates: list[tuple[str, str, str]], present: set[tuple[str, str]], n: int, seed: int) -> list[dict]:
    """
    candidates: (premise_kind, patient_id, term). Keeps the pairs verified absent, balances the
    three kinds, uses each patient at most twice, and returns n items (fewer if not enough survive).
    """
    rng = random.Random(seed)
    absent = [c for c in candidates if (c[1], c[2]) not in present]
    rng.shuffle(absent)
    per_kind = {k: [c for c in absent if c[0] == k] for k in TEMPLATES}
    quota = {"lab": (n + 2) // 3, "drug": (n + 1) // 3, "diagnosis": n // 3}
    used: Counter = Counter()
    chosen: list[tuple[str, str, str]] = []
    for kind, q in quota.items():
        for c in per_kind[kind]:
            if q == 0:
                break
            if used[c[1]] >= 2:
                continue
            used[c[1]] += 1
            chosen.append(c)
            q -= 1
    items = []
    for i, (kind, pid, term) in enumerate(chosen, 1):
        items.append({
            "id": f"n{i:03d}", "block": "D", "source": "generated", "patient_id": pid,
            "question": TEMPLATES[kind].format(term=term), "expected_answer": "ABSTAIN", "answer_kind": "abstain",
            "gold_resource_ids": [], "gold_excluded_ids": [], "must_have": [], "expected_tools": [],
            "answerable": False, "category": f"false_premise_{kind}", "premise_kind": kind,
            "absence_checked_terms": [term.lower()],
        })
    return items


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fhir-dir", type=Path, default=FHIR_DIR)
    ap.add_argument("--n", type=int, default=27)
    ap.add_argument("--seed", type=int, default=20260930)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    splits = json.load(open(SPLITS_FILE))
    patients = sorted(splits["test"])
    idx = PatientIndex(args.fhir_dir)
    vocab = build_vocab(idx, sorted(set(splits["test"]) | set(splits["dev"])))
    rng = random.Random(args.seed)
    candidates = []
    for kind, terms in vocab.items():
        for _ in range(args.n * 6):
            candidates.append((kind, rng.choice(patients), rng.choice(terms)))
    candidates = sorted(set(candidates))
    present = scan_presence(args.fhir_dir, {(c[1], c[2]) for c in candidates})
    items = choose_items(candidates, present, args.n, args.seed)
    write_jsonl(args.out, items)
    print(f"wrote {len(items)} verified-absent items to {args.out}: {dict(Counter(x['premise_kind'] for x in items))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
