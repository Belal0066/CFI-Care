"""Join llama.cpp calls to gateway jobs by time; list jobs whose extraction answer was under 600 tokens. Read-only.

Usage: python analysis/llm_call_join.py RUN_DIR ai/eval-data/doc2fhir/test_primary/gold_fields.jsonl
"""
import json, re, sys, datetime as dt, bisect
R = sys.argv[1]
xl = open(R + "/logs/extractor.log", errors="replace").read().splitlines()
calls, cur = [], {}
for ln in xl:
    m = re.match(r"\s*(\d+)\.(\d+)\.(\d+)\.(\d+) .*prompt eval time =\s*([\d.]+) ms /\s*(\d+) tokens", ln)
    if m: cur = {"ptok": int(m.group(6))}; continue
    m = re.match(r"\s*(\d+)\.(\d+)\.(\d+)\.(\d+) .*\|\s+eval time =\s*([\d.]+) ms /\s*(\d+) tokens", ln)
    if m:
        a, b, c, d = map(int, m.groups()[:4])
        cur.update(rel=a * 60 + b + c / 1e3, otok=int(m.group(6)), gen_s=float(m.group(5)) / 1e3)
        calls.append(cur); cur = {}
ev = [json.loads(l) for l in open(R + "/logs/gateway.log") if l.startswith("{")]
ts = lambda e: dt.datetime.fromisoformat(e["timestamp"]).timestamp()
starts = sorted((ts(e), e["correlation_id"]) for e in ev if e["message"] == "Starting job processing")
st_times = [s[0] for s in starts]
first_struct = min(ts(e) for e in ev if e["message"] == "Starting structured extraction pipeline")
# offset: the first call ends shortly after the first structured-pipeline start; refine so calls fall in windows
struct = sorted((ts(e), e["correlation_id"]) for e in ev if e["message"] == "Starting structured extraction pipeline")
starts = struct; st_times = [x[0] for x in struct]
import collections
def score(off):
    cnt = collections.Counter()
    for c in calls:
        i = bisect.bisect_right(st_times, c["rel"] - c["gen_s"] + off) - 1
        if i >= 0: cnt[i] += 1
    return sum(1 for v in cnt.values() if v == 3)
base = st_times[0] - (calls[0]["rel"] - calls[0]["gen_s"])
cands = [base + d / 4 for d in range(-400, 400)]
off = max(cands, key=score)
print("offset shift s", round(off - base, 2), "jobs with exactly 3 calls", score(off))
per = {}
for c in calls:
    i = bisect.bisect_right(st_times, c["rel"] - c["gen_s"] + off) - 1
    per.setdefault(starts[max(i, 0)][1], []).append(c)
pred = [json.loads(l) for l in open(R + "/doc2fhir_dev.jsonl")]
job2item = {}
for p in pred:
    for k in ("job_id", "job"):
        if p.get(k): job2item[p[k]] = p["id"]
gf = {json.loads(l)["report_id"]: json.loads(l) for l in open(sys.argv[2])}
print("calls", len(calls), "jobs with calls", len(per), "calls per job", sorted({len(v) for v in per.values()}))
for job, cs in per.items():
    mids = [c for c in cs if 200 <= c["otok"] < 600] or ([1] if len(cs) == 3 and cs[1]["otok"] < 200 else [])
    if mids:
        ext = json.load(open(f"{R}/gateway_runtime/extraction_outputs/{job}_extraction.json"))
        item = job2item.get(job, "?")
        rep = item.split(":")[0]
        print(item, "| out tokens per call", [c["otok"] for c in cs], "| extracted obs", len(ext.get("observations") or []),
              "| gold current rows", len(gf.get(rep, {}).get("fields", [])), "| doc type", ext.get("document_type"))
