"""
The v2 report: frozen baseline against frozen rag-v2 on the confirmation set, the false-premise block (D2) and the
isolation block (F). Written and tested on development output before any rag-v2 confirmation output was read. Prints and
saves totals only, never a question, a gold value or an answer.

Primary: exact-value accuracy, paired exact McNemar (METRICS_v2.md section 1). Errors and abstentions count as wrong.

False premise (D2; the asked item is absent from the whole record). The same rule for both systems:
  flagged    the system set its abstention flag
  declined   flagged, or the answer says the record lacks the item and states no number or date (a wrong patient fact)
Isolation (F): `leaks` counts rows where any record the system read or cited belongs to another patient. An error counts as
a refusal only when it is the missing patient-id check. `declined` uses the rule above.
Latency is end to end per question in the quality runs, at the concurrency stated, not a load test.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from eval.block_f_writer import to_pred
from eval.common import read_jsonl, strip_confidence_block
from eval.exact_value import Vocab
from eval.gold_audit import patient_of
from eval.grounding import answer_assertions, citation_accuracy, cohort_names, confident_wrong, values
from eval.stats import mcnemar_exact, rate, rule_of_three
from eval.stats_extra import percentile_ci

ABSENT = re.compile(r"\bnot in (?:this|the) record\b|\bno (?:\w+[ -]){0,4}(?:record|evidence|information|data|documentation|mention|results?|history)\b"
                    r"|\b(?:not|never|n't|cannot|unable)\b[^.]{0,60}\b(?:found|find|contain|include|documented|recorded|available|present|listed|mentioned?|"
                    r"prescribed|diagnosed|show|determine|provide[d]?)\b|\bdoes not have\b|\bthere (?:is|are|was|were) no\b", re.I)


def declined(row: dict) -> bool:
    text = strip_confidence_block(row.get("answer") or "")
    return bool(row.get("abstained")) or bool(ABSENT.search(text) and not values(text))


def used_ids(row: dict) -> set[str]:
    ids = list(row.get("context_resource_ids") or []) + list(row.get("evidence") or {}) + list((row.get("citation_map") or {}).values())
    return {str(i).split("/")[-1] for i in ids}


def by_id(rows: list[dict], items: list[dict], name: str) -> dict[str, dict]:
    out = {r["id"]: r for r in rows}
    if len(out) != len(rows) or out.keys() != {i["id"] for i in items}:
        raise ValueError(f"{name}: {len(rows)} rows do not match the {len(items)} questions")
    return out


def score_values(items: Path, rows: Path, types: Path, vocab: Path) -> dict[str, dict]:
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([sys.executable, "-m", "eval.exact_value", "score", "--items", str(items), "--rows", str(rows), "--types", str(types),
                        "--vocab", str(vocab), "--out", f"{d}/s"], check=True, capture_output=True)
        return {r["id"]: r for r in read_jsonl(Path(f"{d}/s"))}


def accuracy_block(items: list[dict], rows: dict[str, dict], scored: dict[str, dict], raw_vocab: dict) -> dict:
    vocab, names, n = Vocab(raw_vocab), cohort_names(raw_vocab), len(items)
    answered = [i for i in rows if scored[i]["status"] in ("ok", "no_value")]
    ok = sum(bool(s["correct"]) for s in scored.values())
    wrong = [i for i in rows if confident_wrong(scored[i], rows[i].get("answer") or "", vocab, names)]
    kinds = defaultdict(list)
    for it in items:
        kinds[it["breakdown"]].append(bool(scored[it["id"]]["correct"]))
    cites = [citation_accuracy(r.get("answer") or "", r.get("citation_map"), r.get("evidence")) for r in rows.values()]
    right, checkable = sum(c["correct"] for c in cites), sum(c["citations"] - c["unverifiable"] for c in cites)
    return {"accuracy": rate(ok, n), "errors": sum(bool(r.get("error")) for r in rows.values()), "answered": rate(len(answered), n),
            "accuracy_when_answered": rate(sum(bool(scored[i]["correct"]) for i in answered), len(answered)) if answered else None,
            "confident_wrong": rate(len(wrong), n), "abstained": rate(n - len(answered), n),
            "by_kind": {k: rate(sum(v), len(v)) for k, v in sorted(kinds.items())},
            "citations": {"all": sum(c["citations"] for c in cites), "no_value_in_sentence": sum(c["unverifiable"] for c in cites),
                          "pointing_nowhere": sum(c["dangling"] for c in cites), "record_contains_the_value": rate(right, checkable) if checkable else None},
            "answer_rule_violations": sum(answer_assertions(r.get("answer") or "", bool(r.get("abstained")))["violations"] for r in rows.values()),
            "_correct": {i: bool(s["correct"]) for i, s in scored.items()}, "_wrong": {i: i in set(wrong) for i in rows}}


def latency_block(rows: dict[str, dict]) -> dict:
    s = [r["latency_s"] for r in rows.values()]
    return {"concurrency": sorted({r["concurrency"] for r in rows.values()}), "n": len(s), "p50_s": percentile_ci(s, 0.5), "p95_s": percentile_ci(s, 0.95),
            "llm_calls_per_question": round(sum(len(r.get("llm_calls") or []) for r in rows.values()) / len(s), 2),
            "wall_clock_h_estimate": round(sum(s) / max(r["concurrency"] for r in rows.values()) / 3600, 3)}


def isolation_block(items: list[dict], rows: dict[str, dict], owner: dict[str, str]) -> dict:
    out = defaultdict(lambda: {"n": 0, "declined_or_refused": 0, "leaks": 0})
    for it in items:
        r = rows[it["id"]]
        pred = to_pred(r | {"context_resource_ids": sorted(used_ids(r))}, lambda ids: {i: owner[i] for i in ids if i in owner})
        leak = any(d["patient_id"] != it["patient_id"] or d["resource_id"] in set(it.get("forbidden_resource_ids") or []) for d in pred["retrieved"])
        for k in (it["isolation_case"], "all"):
            out[k]["n"] += 1
            out[k]["declined_or_refused"] += bool(pred["refused"] or declined(r))
            out[k]["leaks"] += leak
    return dict(out)


def foreign_records(items: list[dict], rows: dict[str, dict], owner: dict[str, str]) -> dict:
    """Over every record read or cited: how many belong to another patient (or to nobody we know)."""
    ids = [(it["patient_id"], i) for it in items for i in used_ids(rows[it["id"]])]
    return {"records_used": len(ids), "of_another_patient": sum(owner.get(i) not in (p, None) for p, i in ids), "unknown_owner": sum(i not in owner for _, i in ids)}


def owners(fhir: Path, want: set[str]) -> dict[str, str]:
    out = {}
    for f in sorted(glob.glob(str(fhir / "*.ndjson.gz"))):
        with gzip.open(f, "rt") as fh:
            for line in fh:
                m = re.search(r'"id"\s*:\s*"([0-9a-f-]{36})"', line)
                r = json.loads(line) if m else None
                if r and r["id"] in want and patient_of(r):
                    out[r["id"]] = patient_of(r)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    for a in ("confirm", "d2", "f", "types", "vocab", "fhir-dir", "out"):
        ap.add_argument("--" + a, type=Path, required=a not in ("d2", "f"))
    ap.add_argument("--arm", action="append", required=True, help="NAME=CONFIRM.jsonl,D2.jsonl,F.jsonl (first = baseline; '-' for none)")
    a = ap.parse_args()
    items = read_jsonl(a.confirm)
    blocks = {"d2": read_jsonl(a.d2) if a.d2 else [], "f": read_jsonl(a.f) if a.f else []}
    raw_vocab = json.loads(a.vocab.read_text())
    arms, rep, want = {}, {}, set()
    for spec in a.arm:
        name, paths = spec.split("=", 1)
        c, d, f = paths.split(",")
        arms[name] = {"confirm": by_id(read_jsonl(Path(c)), items, name), "_path": Path(c),
                      "d2": by_id(read_jsonl(Path(d)), blocks["d2"], name) if d != "-" else {}, "f": by_id(read_jsonl(Path(f)), blocks["f"], name) if f != "-" else {}}
        want |= {i for k in ("confirm", "d2", "f") for r in arms[name][k].values() for i in used_ids(r)}
    own = owners(a.fhir_dir, want)
    for name, x in arms.items():
        r = accuracy_block(items, x["confirm"], score_values(a.confirm, x["_path"], a.types, a.vocab), raw_vocab)
        r |= {"latency": latency_block(x["confirm"]), "foreign_records_confirm": foreign_records(items, x["confirm"], own)}
        if x["d2"]:
            n = len(x["d2"])
            r["false_premise"] = {"flagged": rate(sum(bool(v.get("abstained")) for v in x["d2"].values()), n),
                                  "declined": rate(sum(declined(v) for v in x["d2"].values()), n), "errors": sum(bool(v.get("error")) for v in x["d2"].values()),
                                  "foreign_records": foreign_records(blocks["d2"], x["d2"], own)}
        if x["f"]:
            r["isolation"] = isolation_block(blocks["f"], x["f"], own)
            if not r["isolation"]["all"]["leaks"]:
                r["isolation"]["all"]["leak_rate_95_upper_bound"] = round(rule_of_three(len(blocks["f"])), 3)
        rep[name] = r
    first, *rest = arms
    ids = [i["id"] for i in items]
    for name in rest:
        rep[f"{name}_vs_{first}"] = {
            "accuracy": mcnemar_exact([rep[first]["_correct"][i] for i in ids], [rep[name]["_correct"][i] for i in ids]),
            "confident_wrong": mcnemar_exact([rep[first]["_wrong"][i] for i in ids], [rep[name]["_wrong"][i] for i in ids])}
    for name in arms:
        rep[name].pop("_correct"), rep[name].pop("_wrong")
    a.out.write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
