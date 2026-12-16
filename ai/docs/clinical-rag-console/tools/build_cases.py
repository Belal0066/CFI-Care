"""Build cases.js: every final question, step by step, for both systems. Read-only on its inputs.

Usage (from ai/src/ai): python ../../docs/clinical-rag-console/tools/build_cases.py EVIDENCE_DIR EVENTS.sqlite OUT_DIR
Scores come from the frozen scorer. rag-v2's lookups are repeated on the patient tables to show the rows; the number of records
must equal the number saved in the run. Data: MIMIC-IV demo on FHIR v2.1.0 (ODbL 1.0). Questions: FHIRPath-QA (MIT, (c) 2026 Michael Frew).
"""
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path[:0] = [str(ROOT / "ai/src/ai"), str(HERE)]
from difficulty import difficulty  # noqa: E402
from eval.common import strip_confidence_block  # noqa: E402
from eval.final_report import declined, score_values  # noqa: E402
from misses import GROUPS, MISSES  # noqa: E402
from reread import BASE_DAY, BASE_FULL, BASE_NOT, V2_FULL  # noqa: E402
from src.fhirdb.tools import PatientTools  # noqa: E402

E, DB, OUT = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
jl = lambda p: [json.loads(x) for x in open(p) if x.strip()]
short = lambda i: i.split("-", 1)[-1][:8]
COLS = ("kind", "concept", "value_num", "value_text", "unit", "time_local", "route")


def event(rid):
    r = con.execute(f"select {','.join(COLS)},patient_id from events where resource_id=?", (rid,)).fetchone()
    return None if r is None else {k: v for k, v in zip(COLS, r) if v is not None}


def clean(t):
    t = strip_confidence_block(t or "")
    t = re.sub(r"\s*[\[(](?:(?:\w+/)?[0-9a-f]{8}-[0-9a-f-]{27}[,;\s]*)+[\])]", "", t)
    return re.sub(r"[ \t]+([.,;])", r"\1", re.sub(r"[ \t]{2,}", " ", t)).strip()[:1400]


def rows_of(res):
    rows = (res or {}).get("rows") or ([res["row"]] if (res or {}).get("row") else [])
    return [{k: r[k] for k in COLS if r.get(k) is not None} for r in rows[:5]]


def steps(row, pid, stats):
    out, pt = [], PatientTools(pid, DB)
    for s in row.get("agent_steps") or []:
        if isinstance(s.get("args"), str):   # a malformed call is saved as text; nothing to repeat
            try:
                s = {**s, "args": json.loads(s["args"])}
            except ValueError:
                stats["not repeatable"] += 1
                out.append({"tool": s["tool"], "args": {"text": s["args"][:200]}, "n": s.get("count"), "repeat": False})
                continue
        o = {"tool": s["tool"], "args": s.get("args") or {}, "n": s.get("count"), "repeat": bool(s.get("repeat"))}
        if s["tool"] != "search_records" and not o["repeat"]:
            try:
                res = pt.call(s["tool"], s.get("args") or {})
            except Exception as ex:   # the run got the same refusal
                stats["refused by the tool"] += 1
                out.append({**o, "refused": str(ex)[:160]})
                continue
            stats["same" if res.get("count") == s.get("count") else "different"] += 1
            o["rows"] = rows_of(res)
        out.append(o)
    return out


def v2_view(row, pid, stats):
    cm = row.get("citation_map") or {}
    vs = [{**v, "final": v.get("final") if isinstance(v.get("final"), dict) else {}} for v in row.get("verifier") or []]
    checks = [{"ok": v["ok"], "why": v.get("problems") or [], "field": v["final"].get("field"), "kind": v["final"].get("kind"), "call": v["final"].get("call"),
               "rec": event(cm.get((v["final"].get("rows") or [None])[0]))} for v in vs]
    used = [cm[h] for h in re.findall(r"E\d+", row.get("answer") or "") if h in cm]
    return {"answer": re.sub(r"\s*\[E[\d, E]+\]", "", clean(row.get("answer"))), "steps": steps(row, pid, stats), "checks": checks,
            "source": [x for x in (event(u) for u in used[:3]) if x], "source_id": used[:1], "sec": round(row["latency_s"], 1)}


def base_view(row):
    ctx = [event(str(i).split("/")[-1]) for i in (row.get("context_resource_ids") or [])[:5]]
    return {"answer": clean(row.get("answer")), "read": [x for x in ctx if x], "sec": round(row["latency_s"], 1)}


def split_q(q):
    m = re.match(r"Reference date[^:]*:\s*(\d{4}-\d\d-\d\d)\.\s*", q)
    return (m.group(1), q[m.end():].strip(" ,")) if m else (None, q)


def main():
    items = jl(E / "q/block-q-confirm.jsonl")
    gold = {g["id"]: g for g in jl(E / "studio/confirm_v1/confirm.jsonl")}
    F = {"base": E / "kaggle/results/baseline/runs/CONFIRM__full.jsonl", "v2": E / "final/CONFIRM__agent_v2.jsonl"}
    rows = {k: {r["id"]: r for r in jl(p)} for k, p in F.items()}
    ok = {k: {i: bool(s["correct"]) for i, s in score_values(E / "q/block-q-confirm.jsonl", p, ROOT / "ai/eval-data/rag/fpqa_template_types.json",
                                                              E / "studio/fpqa_vocab.json").items()} for k, p in F.items()}
    by, size, stats = defaultdict(dict), Counter(), Counter()
    for p, t, n in con.execute("select patient_id,resource_type,count(*) from events group by 1,2"):
        by[p][t] = n
        size[p] += n
    cases = []
    for it in items:
        i, s, pid = it["id"], short(it["id"]), it["patient_id"]
        ref, q = split_q(it["question"])
        b, v = rows["base"][i], rows["v2"][i]
        c = {"id": s, "set": "final", "kind": it["breakdown"], "type": it["answer_type"], "q": q[:1].upper() + q[1:], "ref": ref, "gold": it["answer"],
             "query": gold[it["source_question_id"]]["query"], "size": size[pid], "diff": difficulty(q, gold[it["source_question_id"]]["query"], by[pid]),
             "base_ok": ok["base"][i], "v2_ok": ok["v2"][i], "base": base_view(b), "v2": v2_view(v, pid, stats)}
        c["v2_declined"] = bool(v.get("abstained"))
        if s in MISSES:
            assert not c["v2_ok"], s
            c["miss"] = dict(zip(("group", "note"), MISSES[s]))
        note = BASE_FULL.get(s) or BASE_DAY.get(s) or BASE_NOT.get(s)
        if note:
            c["reread"] = {"base": "full" if s in BASE_FULL else "day" if s in BASE_DAY else "not", "note": note}
        if s in V2_FULL:
            c["reread_v2"] = V2_FULL[s]
        cases.append(c)
    assert sum(not c["v2_ok"] for c in cases) == len(MISSES)
    for name, f, bf, vf in (("absent", "q/block-d2.jsonl", "D2__full", "D2__agent_v2"), ("isolation", "q/block-f.jsonl", "BLOCKF__full", "BLOCKF__agent_v2")):
        B = {r["id"]: r for r in jl(E / f"kaggle/results/baseline/runs/{bf}.jsonl")}
        V = {r["id"]: r for r in jl(E / f"final/{vf}.jsonl")}
        for it in jl(E / f):
            b, v = B[it["id"]], V[it["id"]]
            ref, q = split_q(it["question"])
            fine = lambda r: bool(r.get("error")) or declined(r)
            pid = it["patient_id"] if size.get(it["patient_id"]) else None
            c = {"id": it["id"], "set": name, "kind": it.get("premise_kind") or it["isolation_case"], "q": q, "ref": ref, "size": size.get(pid, 0), "gold": None,
                 "base_ok": fine(b), "v2_ok": fine(v), "base": base_view(b) if not b.get("error") else {"answer": "Refused before any search: " + str(b["error"])[:160], "read": [], "sec": round(b["latency_s"], 1)}}
            c["v2"] = v2_view(v, pid, stats) if pid and not v.get("error") else {"answer": clean(v.get("answer")) or "Refused before any search: " + str(v.get("error"))[:160], "steps": [], "checks": [], "source": [], "sec": round(v["latency_s"], 1)}
            cases.append(c)
    lv = {l: {"n": sum(c["set"] == "final" and c["diff"]["level"] == l for c in cases), **{a: sum(c["set"] == "final" and c["diff"]["level"] == l and c[a + "_ok"] for c in cases) for a in ("base", "v2")}}
          for l in ("easy", "medium", "hard")}
    meta = {"levels": lv, "groups": [[k, t, sum(m[0] == k for m in MISSES.values())] for k, t in GROUPS.items()], "replay": dict(stats),
            "reread": json.loads((ROOT / "ai/eval-data/rag/final_v2/reread.json").read_text())}
    (OUT / "cases.js").write_text("/* Patient data: MIMIC-IV demo on FHIR v2.1.0, ODbL 1.0, PhysioNet. Questions: FHIRPath-QA, MIT, (c) 2026 Michael Frew. */\nwindow.CASES = "
                                  + json.dumps({"meta": meta, "cases": cases}, ensure_ascii=False).replace("</", "<\\/") + ";\n")
    print(len(cases), "cases", lv, meta["groups"], meta["replay"], round((OUT / "cases.js").stat().st_size / 1e6, 2), "MB")
    print("sets", {n: (sum(c["set"] == n for c in cases), sum(c["set"] == n and c["base_ok"] for c in cases), sum(c["set"] == n and c["v2_ok"] for c in cases)) for n in ("final", "absent", "isolation")})


main()
