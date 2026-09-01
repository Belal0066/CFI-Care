#!/usr/bin/env python3
"""
Block C2 (audit EV P0-1): 12 paraphrased tool questions, a DRAFT for the author to review.

Block C's 12 questions share one template ("This patient is on X ... what does the FDA drug
label say they should watch out for?"), so a router fix tuned on them would be judged on the
questions it was tuned against. C2 re-asks the same clinical content in different words, with
no template, without the words "FDA", "drug label" or "published literature", and in some
cases without "this patient is on". Each C2 item keeps the patient, the expected tool and the
answer key of its parent (`paraphrase_of`), so it inherits the parent's review.

    python -m eval.block_c2 apply    # writes eval/data/block-c2-draft.jsonl from the current Block C key

Author review (about 20 minutes): read each question, check that it is natural, that it does
not leak the tool name, and that the parent's statements still answer it. Then set `status`
to `reviewed`. Use it for: the router-fix check (auto mode must reach MedMCP on C2 too) and
the forced-tool config (full_mcp).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import DATA_DIR, QUESTION_SET, read_jsonl, write_jsonl  # noqa: E402

OUT = DATA_DIR / "block-c2-draft.jsonl"

PARAPHRASES = [
    ("c001", "Should I be careful with allopurinol in this patient given what the chart shows about their kidneys?"),
    ("c002", "The patient takes atorvastatin. With their kidney problems, is there anything in the prescribing information worth knowing?"),
    ("c004", "Any safety concerns with cefepime for this patient, considering their renal function?"),
    ("c005", "What precautions apply to digoxin for this patient, given their kidney status?"),
    ("c006", "This patient is receiving enoxaparin. Which bleeding-related cautions does the product information give?"),
    ("c007", "Is carvedilol a concern for this patient given their heart failure?"),
    ("c008", "Does daptomycin need extra care in this patient with impaired kidney function?"),
    ("c009", "What does the manufacturer's labeling flag for ezetimibe in a patient with these conditions?"),
    ("c010", "Which risks should I keep in mind with furosemide for this patient?"),
    ("c011", "Heparin is on the medication list. Which risks does it carry for someone with this bleeding history?"),
    ("c012", "Is there anything about insulin I should watch given the patient's liver disease?"),
    ("c001", "Is allopurinol dosing affected by this patient's kidney function?"),
]
BANNED = ("fda", "drug label", "published literature", "pubmed", "openfda")


def build(items: list[dict]) -> list[dict]:
    parents = {x["id"]: x for x in items if x["block"] == "C"}
    out = []
    for i, (pid, question) in enumerate(PARAPHRASES, 1):
        p = parents[pid]
        low = question.lower()
        assert not any(b in low for b in BANNED), f"C2 question leaks the tool name: {question}"
        out.append({
            "id": f"c{100 + i}", "block": "C", "source": "authored", "status": "draft", "paraphrase_of": pid,
            "patient_id": p["patient_id"], "question": question, "expected_answer": None, "answer_kind": "long_form",
            "gold_resource_ids": [], "gold_excluded_ids": [], "must_have": p["must_have"],
            "expected_tools": p["expected_tools"], "answerable": True, "category": p["category"],
            "metric": "label_statement_coverage", "exclude_from_scoring": bool(p.get("exclude_from_scoring")),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["apply"])
    ap.add_argument("--questions", type=Path, default=QUESTION_SET)
    args = ap.parse_args()
    items = build(read_jsonl(args.questions))
    write_jsonl(OUT, items)
    print(f"wrote {len(items)} draft C2 items to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
