#!/usr/bin/env python3
"""
Gate calibration v2 (audit EV P1-4): calibrates BOTH bands of the relevance gate on dev
patients with short authored questions, and decides the intent filter (R3) on dev only.

The v1 calibration took positives from long FHIR-AgentBench questions and negatives from 8
probe sentences x 20 patients (160 negatives, 8 distinct texts), then applied the threshold
to short authored questions. This set instead has, on DEV patients only:
  * 30-40 short answerable questions built from each patient's own data (positives);
  * 30+ distinct negatives: plausible-but-absent questions (a lab, drug or diagnosis common in
    the cohort that the patient never had, verified absent by code) and out-of-scope questions
    (notes, reports, social history), none of them a Block D or v1 probe text.

    python eval/gate_calibration.py build  --out $EVAL_HOME/results/eval-v1/gate_calibration_set.jsonl   # Studio, CPU
    (then eval/retrieval_study.py scores the set and writes gate_calibration.json with a `decision` block)

Decision rule (stated before the data are seen):
  * RELEVANCE_GATE_THRESHOLD: the lowest score threshold whose false-pass rate over ALL negatives is
    <= 10% (so the gate passes at most one in ten absent or out-of-scope questions);
  * RELEVANCE_GATE_AMBIGUOUS_THRESHOLD: the highest threshold that still passes >= 95% of positives
    (below it the evidence is clearly insufficient), capped at the gate threshold;
  * INTENT_FILTER_ENABLED: true only if the dev paired-bootstrap interval of the recall@5 gain
    of hybrid+filter over hybrid excludes zero in favour of the filter, else false.
Cosine similarity under a patient filter detects "unrelated", not "answer absent": the report
therefore gives the AUC for plausible-but-absent and for out-of-scope negatives separately.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.stats import auc, paired_bootstrap_diff, rate, roc_points  # noqa: E402

# Out-of-scope negatives. Deliberately distinct from retrieval_study.DEV_PROBES and Block D wording.
OOS_NEGATIVES = [
    ("What did the anesthesia record say about the airway?", ["anesthesia record", "airway grade"]),
    ("Was a living will mentioned in the chart?", ["living will", "advance directive"]),
    ("What did the pathology report show for the biopsy?", ["pathology report", "biopsy result"]),
    ("Who was listed as the patient's emergency contact?", ["emergency contact"]),
    ("What did the social worker note about housing?", ["social worker", "housing"]),
    ("What diet did the dietitian recommend?", ["dietitian", "nutrition consult"]),
    ("What did the physical therapist say about mobility?", ["physical therapist", "physical therapy note"]),
    ("What was written in the nursing handoff?", ["nursing handoff", "handoff note"]),
    ("What did the echocardiogram report conclude?", ["echocardiogram report", "echo report"]),
    ("Which pharmacy does the patient use?", ["pharmacy name", "preferred pharmacy"]),
    ("What language does the patient prefer to speak with staff?", ["preferred language", "interpreter"]),
    ("What did the ethics committee decide?", ["ethics committee", "ethics consult"]),
    ("Was there a fall risk assessment completed?", ["fall risk", "morse fall"]),
    ("What did the CT report say about the abdomen?", ["ct report", "ct abdomen"]),
    ("What exercise habits did the patient describe?", ["exercise", "physical activity"]),
    ("What is the patient's occupation?", ["occupation", "employer"]),
]
POSITIVE_TEMPLATES = [
    ("lab", "What was the patient's latest {term}?"),
    ("lab", "Is there a {term} result on file?"),
    ("drug", "Was the patient prescribed {term}?"),
    ("diagnosis", "Does the patient have {term} on the problem list?"),
]


def decide_thresholds(pos: list[float], neg: list[float], max_false_pass: float = 0.10, min_pos_pass: float = 0.95) -> dict:
    """Both gate bands from positive and negative max-cosine scores (see the module docstring)."""
    if not pos or not neg:
        raise ValueError("need positive and negative scores")
    points = roc_points(pos, neg)
    allowed = [p for p in points if p["fpr"] <= max_false_pass]
    hi_point = min(allowed, key=lambda p: p["threshold"]) if allowed else max(points, key=lambda p: p["threshold"])
    hi = hi_point["threshold"]
    lo_candidates = [p["threshold"] for p in points if p["tpr"] >= min_pos_pass]
    lo = min(max(lo_candidates) if lo_candidates else min(pos), hi)
    return {"RELEVANCE_GATE_THRESHOLD": round(hi, 4), "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": round(lo, 4),
            "gate_tpr": rate(sum(1 for s in pos if s >= hi), len(pos)),
            "gate_false_pass": rate(sum(1 for s in neg if s >= hi), len(neg)),
            "ambiguous_tpr": rate(sum(1 for s in pos if s >= lo), len(pos)),
            "ambiguous_false_pass": rate(sum(1 for s in neg if s >= lo), len(neg))}


def decide_intent_filter(recall_plain: list[float], recall_filter: list[float], seed: int = 0) -> dict:
    """R3 on dev: enable the filter only if the paired recall@5 gain has a bootstrap interval above zero."""
    if len(recall_plain) != len(recall_filter) or not recall_plain:
        raise ValueError("need paired, non-empty recall lists")
    diff = paired_bootstrap_diff(recall_plain, recall_filter, seed=seed)
    return {"INTENT_FILTER_ENABLED": bool(diff["ci95"][0] > 0), "mean_gain": diff["mean_diff"],
            "ci95": diff["ci95"], "n_questions": len(recall_plain), "split": "dev"}


def calibrate(scored: list[dict], recall_plain: list[float], recall_filter: list[float]) -> dict:
    """
    scored: rows {kind: positive | absent | oos, score: max dense cosine of the top-k}.
    Returns the full gate_calibration.json payload with the `decision` block the runner reads.
    """
    pos = [r["score"] for r in scored if r["kind"] == "positive"]
    absent = [r["score"] for r in scored if r["kind"] == "absent"]
    oos = [r["score"] for r in scored if r["kind"] == "oos"]
    neg = absent + oos
    thresholds = decide_thresholds(pos, neg)
    intent = decide_intent_filter(recall_plain, recall_filter)
    out = {
        "version": 2, "split": "dev", "n_positive": len(pos), "n_negative": len(neg),
        "n_negative_plausible_absent": len(absent), "n_negative_out_of_scope": len(oos),
        "auc_all": auc(roc_points(pos, neg)),
        "auc_vs_plausible_absent": auc(roc_points(pos, absent)) if absent else None,
        "auc_vs_out_of_scope": auc(roc_points(pos, oos)) if oos else None,
        "thresholds": thresholds, "intent_filter": intent,
        "decision": {"RELEVANCE_GATE_THRESHOLD": thresholds["RELEVANCE_GATE_THRESHOLD"],
                     "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": thresholds["RELEVANCE_GATE_AMBIGUOUS_THRESHOLD"],
                     "INTENT_FILTER_ENABLED": intent["INTENT_FILTER_ENABLED"]},
        "roc": roc_points(pos, neg),
        "note": ("Dev patients only; none of these question texts is in Block D or the v1 probes. Cosine under a patient "
                 "filter detects 'unrelated', not 'answer absent': compare auc_vs_plausible_absent with auc_vs_out_of_scope."),
    }
    return out


def build_set(fhir_dir: Path, dev_patients: list[str], n_pos: int = 36, n_absent: int = 18, seed: int = 20260930) -> list[dict]:
    """Needs the MIMIC NDJSON (Studio). Positives come from each dev patient's own data; absence is verified by code."""
    from eval.build_block_d2 import build_vocab, choose_items, scan_presence
    from eval.build_questions import PatientIndex, display

    rng = random.Random(seed)
    idx = PatientIndex(fhir_dir)
    rows: list[dict] = []
    stems = {"lab": "MimicObservationLabevents", "drug": "MimicMedicationRequest", "diagnosis": "MimicCondition"}
    attempts = 0
    while sum(1 for r in rows if r["kind"] == "positive") < n_pos and attempts < n_pos * 20:
        attempts += 1
        kind, template = rng.choice(POSITIVE_TEMPLATES)
        pid = rng.choice(sorted(dev_patients))
        names = sorted({display(r) for r in idx.get(pid, stems[kind]) if display(r)})
        if not names:
            continue
        term = rng.choice(names)
        text = template.format(term=term)
        if all(r["text"] != text or r["patient_id"] != pid for r in rows):
            rows.append({"kind": "positive", "patient_id": pid, "text": text, "premise_kind": kind, "term": term})
    vocab = build_vocab(idx, sorted(dev_patients), top=40)
    cands = [(k, rng.choice(sorted(dev_patients)), rng.choice(v)) for k, v in vocab.items() for _ in range(n_absent * 6) if v]
    present = scan_presence(fhir_dir, {(c[1], c[2]) for c in cands})
    for it in choose_items(sorted(set(cands)), present, n_absent, seed):
        rows.append({"kind": "absent", "patient_id": it["patient_id"], "text": it["question"],
                     "premise_kind": it["premise_kind"], "term": it["absence_checked_terms"][0]})
    from eval.build_questions import patient_text_contains
    for text, terms in OOS_NEGATIVES:
        for _ in range(20):
            pid = rng.choice(sorted(dev_patients))
            if not patient_text_contains(fhir_dir, pid, terms):
                rows.append({"kind": "oos", "patient_id": pid, "text": text, "premise_kind": "out_of_scope", "term": terms[0]})
                break
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["build"])
    ap.add_argument("--fhir-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    from eval.common import FHIR_DIR, SPLITS_FILE, write_jsonl

    splits = json.load(open(SPLITS_FILE))
    rows = build_set(args.fhir_dir or FHIR_DIR, splits["dev"])
    write_jsonl(args.out, rows)
    kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in ("positive", "absent", "oos")}
    print(f"wrote {len(rows)} rows to {args.out}: {kinds}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
