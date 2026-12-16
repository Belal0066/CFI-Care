"""
Does the benchmark's gold list hold the complete evidence a question needs? Checked per question, by code, no LLM.

FHIR-AgentBench's gold ids are the records its SQL answer touched, which is not always what a reader needs. Evidence type:

  complete    the listed records are the evidence: a named lookup, a sum, a count, a comparison of two values
  selection   first / last / highest / lowest: only the winning record is listed, not those that show it is the winner
  existence   a yes/no "was there any": every matching record is listed, although one is enough to answer yes

Checks: `missing` gold ids not in our FHIR files; `other_patient` gold ids of another patient; `unsearchable` gold records of
types with no patient (Medication, Location), which the patient-filtered index cannot return, so they were removed from
the gold, and `unsearchable_not_named` those that no remaining gold record points to; `answer_in_gold` whether the answer is written in the gold records (single-value answers only); `equal_copies`
other records of the patient with the same rendered text as a gold record (equally good evidence, scored as a miss).

    python -m eval.gold_audit --questions QIDS.txt --agentbench-csv CSV --fhir-dir DIR --out audit.jsonl
Prints totals only, so it is safe on held-out questions.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import re
from collections import Counter
from pathlib import Path

from eval.build_questions import load_agentbench
from eval.common import write_jsonl

NO_SINGLE_VALUE = re.compile(r"^(Has_verb|Is the|Count|What is the change|What was the total)|length of|unit_average|change in", re.I)


def evidence_type(template: str) -> str:
    if template.startswith("Has_verb"):
        return "existence"
    if re.match(r"(Count|What was the total|What is the change|Is the)", template):
        return "complete"
    if re.search(r"\[(time_filter_exact\d|sort|agg_function)\]", template):
        return "selection"
    return "complete"


def answer_values(true_answer: str) -> list[str]:
    """Scalars of the benchmark's printed answer: [['2142-08-30 15:08:00']] or [[70.3]]."""
    quoted = [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", true_answer)]
    return quoted or re.findall(r"-?\d+\.?\d*", true_answer)


def value_in(value: str, text: str) -> bool:
    if m := re.match(r"(\d{4}-\d\d-\d\d) (\d\d:\d\d)", value):
        return m.group(1) in text and m.group(2) in text
    if re.fullmatch(r"-?\d+\.?\d*", value):
        return any(abs(float(x) - float(value)) < 1e-6 for x in re.findall(r"(?<![\d-])-?\d+(?:\.\d+)?", text))
    return value.casefold() in text.casefold()


def patient_of(r: dict) -> str | None:
    if r.get("resourceType") == "Patient":
        return r["id"]
    return ((r.get("subject") or r.get("patient") or {}).get("reference") or "").split("/")[-1] or None


def med_refs(r: dict, parts: dict[str, set[str]]) -> set[str]:
    """Shared records a gold record points to; the index writes the medication's name into the order itself."""
    refs = [r.get("medicationReference")] + [x.get("location") for x in r.get("location") or []]
    ids = {x["reference"].split("/")[-1] for x in refs if x and x.get("reference")}
    return ids | {p for i in ids for p in parts.get(i, ())}       # a mix is named by its ingredients


def audit(questions: list[dict], records: dict[str, dict], text_of, copies: Counter, parts: dict | None = None) -> list[dict]:
    """questions: load_agentbench rows; records: id -> FHIR record; copies: (patient, type, text) -> number of records;
    parts: medication mix id -> ids of its ingredients."""
    out = []
    for q in questions:
        ids = sorted({x for v in q["gold"].values() for x in v})
        extra = sorted({x for v in q["gold_excluded"].values() for x in v})
        have = [records[i] for i in ids if i in records]
        texts = {r["id"]: text_of(r) for r in have}
        row = {"qid": q["question_id"], "evidence_type": evidence_type(q["template"]), "n_gold": len(ids),
               "missing": len(ids) - len(have), "other_patient": sum(patient_of(r) != q["patient_id"] for r in have),
               "unsearchable": len(extra), "unsearchable_not_named": len(set(extra) - {ref for r in have for ref in med_refs(r, parts or {})}),
               "answer_in_gold": None, "count_matches": None,
               "equal_copies": sum(copies[(q["patient_id"], r["resourceType"], texts[r["id"]])] - 1 for r in have)}
        vals = answer_values(q["true_answer"])
        average = "[agg_function]" in q["template"] and len(ids) > 1     # computed from the records, written in none
        if have and vals and not average and not NO_SINGLE_VALUE.search(q["template"]):
            raw = " ".join(json.dumps(r, ensure_ascii=False) + " " + texts[r["id"]] for r in have)
            row["answer_in_gold"] = all(value_in(v, raw) for v in vals)
        if q["template"].startswith("Count") and "drugs" not in q["template"] and len(vals) == 1:
            row["count_matches"] = int(float(vals[0])) == len(ids)
        out.append(row)
    return out


def summary(rows: list[dict]) -> dict:
    def share(key):
        xs = [r[key] for r in rows if r.get(key) is not None]
        return f"{sum(xs)}/{len(xs)}"
    return {"questions": len(rows), "evidence_type": dict(Counter(r["evidence_type"] for r in rows)),
            "with_gold_not_in_our_files": sum(r["missing"] > 0 for r in rows),
            "with_gold_of_another_patient": sum(r["other_patient"] > 0 for r in rows),
            "with_unsearchable_gold_removed": sum(r["unsearchable"] > 0 for r in rows),
            "with_removed_gold_that_no_gold_record_points_to": sum(r["unsearchable_not_named"] > 0 for r in rows),
            "with_equal_copies_not_in_gold": sum(r["equal_copies"] > 0 for r in rows),
            "answer_written_in_gold": share("answer_in_gold"),
            "count_equals_gold_size": share("count_matches")}


def main() -> int:
    from src.ingestion.record_text import build_context, render

    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", type=Path, required=True, help="one benchmark question id per line")
    ap.add_argument("--agentbench-csv", type=Path, required=True)
    ap.add_argument("--fhir-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    want = set(a.questions.read_text().split())
    qs = [r for r in load_agentbench(a.agentbench_csv) if r["question_id"] in want]
    if len(qs) != len(want):
        raise SystemExit(f"{len(want) - len(qs)} question ids are not in the benchmark file")

    def stream():
        for f in sorted(glob.glob(str(a.fhir_dir / "*.ndjson.gz"))):
            with gzip.open(f, "rt") as fh:
                for line in fh:
                    yield json.loads(line)
    ctx = build_context(r for r in stream() if r["resourceType"] in ("Medication", "Encounter", "Location", "MedicationRequest"))
    ids = {x for q in qs for v in q["gold"].values() for x in v}
    need = {(q["patient_id"], t) for q in qs for t in q["gold"]}
    records, copies, parts = {}, Counter(), {}
    for r in stream():
        if r["resourceType"] == "Medication" and r.get("ingredient"):
            parts[r["id"]] = {(i.get("itemReference") or {}).get("reference", "").split("/")[-1] for i in r["ingredient"]}
        if r["id"] in ids:
            records[r["id"]] = r
        if (patient_of(r), r["resourceType"]) in need:
            copies[(patient_of(r), r["resourceType"], render(r, ctx).text)] += 1
    rows = audit(qs, records, lambda r: render(r, ctx).text, copies, parts)
    write_jsonl(a.out, rows)
    print(json.dumps(summary(rows), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
