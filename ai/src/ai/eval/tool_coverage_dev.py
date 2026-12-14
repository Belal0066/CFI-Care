"""
Dev-only diagnostic: can the typed tools' tables return each FHIRPath-QA gold value at all?

For every DEV-patient question whose answer is a value (number, timestamp, name), check that the
patient's events contain it: the named concept with that value, an event at the gold local minute,
or the gold name as a concept (or encounter field). Counts and yes/no answers are skipped (they
need the benchmark's window semantics). This bounds the agent from above; it is not an accuracy.

    python -m eval.tool_coverage_dev BENCHMARK.jsonl SPLITS.json TYPES.json EVENTS.sqlite OUT.json
"""
from __future__ import annotations

import collections
import json
import re
import sqlite3
import sys
from decimal import Decimal

NAME_FIELDS = ("lab_name", "drug_name", "vital_name", "output_name", "procedure_name", "diagnosis_name",
               "micro_test_name", "organism_name", "intake_name", "route", "specimen_name")


def _n(s) -> str:
    return " ".join(str(s or "").casefold().split())


def check(con, pid: str, row: dict, spec: dict) -> tuple[bool, str]:
    gold = json.loads(row["answer"]) if isinstance(row["answer"], str) else row["answer"]
    gold = gold if isinstance(gold, list) else [gold]
    at = spec["answer_type"]
    s = {k: (v or {}).get("value") for k, v in (row.get("s_placeholders") or {}).items()}
    concept = next((s[k] for k in NAME_FIELDS if s.get(k)), None)
    if not gold:
        return False, "empty gold"
    q = "SELECT concept, value_num, value_text, time_local, extra, kind FROM events WHERE patient_id = ?"
    rows = con.execute(q, (pid,)).fetchall()
    match_c = [r for r in rows if concept is None or _n(r[0]) == _n(concept)
               or concept in (json.loads(r[4] or "{}").get("codes") or [])]
    if at in ("number", "quantity"):
        m = re.search(r"-?\d+(?:\.\d+)?", str(gold[0]))
        if not m:
            return False, "non-numeric gold"
        g = Decimal(m.group(0))
        hit = any(r[1] is not None and Decimal(repr(r[1])).normalize() == g.normalize() for r in match_c)
        return hit, "" if hit else ("concept missing" if not match_c else "value missing")
    if at == "timestamp" or (at == "list" and spec.get("list_item") == "timestamp"):
        if row["question_template_id"] == "patient-birth-date":
            b = con.execute("SELECT birth_date FROM patients WHERE patient_id = ?", (pid,)).fetchone()
            return bool(b and b[0] == str(gold[0])[:10]), "birth date"
        want = {str(x)[:16] for g in gold for x in ((g.get("start"), g.get("end")) if isinstance(g, dict) else (g,)) if x}
        times = {(r[3] or "")[:16] for r in match_c} | {(json.loads(r[4] or "{}").get("_end") or "")[:16] for r in match_c}
        # encounter end times (discharge) live in time_end_local
        ends = {(e or "")[:16] for (e,) in con.execute("SELECT time_end_local FROM events WHERE patient_id = ?", (pid,))}
        miss = want - times - ends
        return not miss, "" if not miss else ("concept missing" if not match_c else "time missing")
    if at in ("name", "drug", "list"):
        if row["question_template_id"] == "patient-gender":
            g = con.execute("SELECT gender FROM patients WHERE patient_id = ?", (pid,)).fetchone()
            return bool(g and _n(g[0]) == _n(gold[0])), "gender"
        names = {_n(r[0]) for r in rows} | {_n(v) for r in rows for v in json.loads(r[4] or "{}").values()
                                            if isinstance(v, str)}
        names |= {_n(u) for r in rows for u in (json.loads(r[4] or "{}").get("units") or []) if isinstance(u, str)}
        golds = [gold[-1]] if at == "drug" else gold   # drug gold: [NDC, formulary code, name]
        # a mix gold "name--code--name" is reachable when any of its names is a concept
        miss = [g for g in golds if not any(_n(p) in names for p in str(g).split("--"))]
        return not miss, "" if not miss else "name missing"
    return False, "skipped"


def main() -> int:
    bench, splits, types, db, out = sys.argv[1:6]
    dev = set(json.load(open(splits))["dev"])
    types = json.load(open(types))
    types = types.get("templates", types)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    by_t: dict = collections.defaultdict(lambda: collections.Counter())
    for line in open(bench):
        r = json.loads(line)
        if r["patient_id_hash"] not in dev:
            continue
        spec = types[r["question_template_id"]]
        if spec["answer_type"] in ("boolean", "count"):
            continue
        ok, why = check(con, r["patient_id_hash"], r, spec)
        by_t[r["question_template_id"]]["ok" if ok else (why or "miss")] += 1
    tot = sum(c["ok"] for c in by_t.values()), sum(sum(c.values()) for c in by_t.values())
    res = {"reachable": tot[0], "checked": tot[1], "by_template": {k: dict(v) for k, v in sorted(by_t.items())}}
    json.dump(res, open(out, "w"), indent=1)
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
