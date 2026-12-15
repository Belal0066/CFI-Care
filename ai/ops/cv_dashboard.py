"""Live progress page for the 5 CV lines: Lightning Studio (SSH) + Kaggle (Jupyter URL) + local git.

    CFI_KAGGLE_URL='https://...?token=...' python ai/ops/cv_dashboard.py      # then open http://127.0.0.1:8765
Options: --port 8765, --poll 10 (seconds between remote polls). The page refreshes every 2 s from the
last poll. Studio SSH target: CFI_STUDIO_SSH or ~/.config/cfi/studio_ssh. Nothing secret is ever put
in the page: the Kaggle token stays in this process; confirmation-set files are only counted.
Plain stdlib, no LLM involved. Binds to 127.0.0.1 only.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AI = Path(__file__).resolve().parent.parent
REPO = AI.parent
sys.path.insert(0, str(AI / "kaggle"))

STATE: dict = {"studio": {"error": "not polled yet"}, "kaggle": {"error": "not polled yet"}, "git": {},
               "studio_t": 0, "kaggle_t": 0}
HIST: dict[str, list[tuple[float, float]]] = {}   # progress key -> [(time, count)] for rates
LOCK = threading.Lock()

STUDIO_PY = r'''
import json, os, glob, urllib.request
H = os.path.expanduser("~")
def lines(p):
    try:
        with open(p, "rb") as f: return sum(1 for _ in f)
    except OSError: return None
def procs(*pats):
    n = {p: 0 for p in pats}
    for d in glob.glob("/proc/[0-9]*/cmdline"):
        try: c = open(d, "rb").read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError: continue
        for p in pats:
            if p in c and "python -c" not in c and "bash -c" not in c: n[p] += 1
    return n

import re as _re, subprocess as _sp
KEEP = _re.compile(r"^(\[eval|\[build|  [A-Za-z0-9_.-]+: [A-Za-z_ ]{1,40}$|[\w.-]+: \d+ to run|Done:|RUN INVALID|Refusing|WARNING|Traceback|\w*Error|\d+/\d+ |plain:|tool calls:|final \d+|seconds|config)")
def tail(path, n=14, keep=True):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 200000))
            ls = f.read().decode("utf-8", "replace").splitlines()
    except OSError: return []
    if keep: ls = [l for l in ls if KEEP.match(l) and "'" not in l and '"' not in l]
    return [l[:220] for l in ls[-n:]]
def top(n=7):
    try:
        out = _sp.run(["ps", "-eo", "pid,etime,pcpu,rss,comm", "--sort=-pcpu"], capture_output=True, text=True, timeout=5).stdout.splitlines()
        return [o for o in out[:n + 1]]
    except Exception: return []
r = {"procs": procs("eval.isolation_property", "sample_confirmation.py verify", "eval.retrieval_wins", "current/qdrant", "octofhir")}
try: r["qdrant_ready"] = urllib.request.urlopen("http://127.0.0.1:6333/readyz", timeout=3).status == 200
except Exception: r["qdrant_ready"] = False
iso = H + "/cfi/results/rag-v2/isolation_5000"
foreign = 0; n = 0
try:
    for l in open(iso + "/pairs.jsonl"):
        try: x = json.loads(l)
        except ValueError: continue
        n += 1; foreign += bool(x.get("owners_other"))
except OSError: pass
r["isolation"] = {"pairs": n, "foreign": foreign}
try: r["isolation"]["result"] = json.load(open(iso + "/result.json"))
except Exception: pass
v = H + "/cfi/phase0/out/confirm_v1"
ok = bad = 0; ids = set()
try:
    for l in open(v + "/verification.jsonl"):
        try: x = json.loads(l)
        except ValueError: continue
        ids.add(x.get("id")); ok += bool(x.get("ok")); bad += not x.get("ok")
except OSError: pass
r["verify"] = {"ok": ok, "failed": bad, "checked": len(ids), "final": os.path.exists(v + "/confirm.jsonl")}
for k in ("rerank_minilm", "rerank_bge", "retrieval_wins", "recall_alarge"):
    d = H + "/cfi/results/rag-v2/" + k
    r[k] = {"rows": lines(d + "/runs_dev.jsonl") or lines(d + "/runs.jsonl") or 0,
            "done": bool(glob.glob(d + "/metrics*.json") or glob.glob(d + "/result*.json"))}
R = H + "/cfi/results/rag-v2/"
r["logs"] = {k: tail(R + k + ".log") for k in ("isolation_5000", "rerank_minilm", "rerank_bge")}
r["logs"] = {k: v for k, v in r["logs"].items() if v}
r["top"] = top()
r["ncpu"] = os.cpu_count()
r["load"] = os.getloadavg()
m = dict(l.split(":", 1) for l in open("/proc/meminfo"))
r["mem_avail_gb"] = round(int(m["MemAvailable"].split()[0]) / 1e6, 1)
r["mem_total_gb"] = round(int(m["MemTotal"].split()[0]) / 1e6, 1)
print(json.dumps(r))
'''

KAGGLE_PY = r'''
import json, os, glob, subprocess, urllib.request
W = "/kaggle/working"
r = {}
import re as _re, subprocess as _sp
KEEP = _re.compile(r"^(\[eval|\[build|  [A-Za-z0-9_.-]+: [A-Za-z_ ]{1,40}$|[\w.-]+: \d+ to run|Done:|RUN INVALID|Refusing|WARNING|Traceback|\w*Error|\d+/\d+ |plain:|tool calls:|final \d+|seconds|config)")
def tail(path, n=14, keep=True):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 200000))
            ls = f.read().decode("utf-8", "replace").splitlines()
    except OSError: return []
    if keep: ls = [l for l in ls if KEEP.match(l) and "'" not in l and '"' not in l]
    return [l[:220] for l in ls[-n:]]
def top(n=7):
    try:
        out = _sp.run(["ps", "-eo", "pid,etime,pcpu,rss,comm", "--sort=-pcpu"], capture_output=True, text=True, timeout=5).stdout.splitlines()
        return [o for o in out[:n + 1]]
    except Exception: return []

def alive(pidfile):
    try: return os.path.exists("/proc/" + open(pidfile).read().strip())
    except OSError: return None
r["setup_alive"] = alive(W + "/setup.pid")
try: log = open(W + "/setup.log").read()
except OSError: log = ""
r["setup_done"] = "setup done" in log
r["setup_tail"] = [l for l in log.splitlines() if l.startswith("[eval")][-4:]
r["setup_error_tail"] = log.splitlines()[-3:] if (r["setup_alive"] is False and not r["setup_done"]) else []
try: s = open(W + "/serve.log").read()
except OSError: s = ""
r["served"] = "serving" in s
r["serve_tail"] = [l for l in s.splitlines() if l.startswith(("[eval", "plain:", "tool calls:"))][-4:]
for name, url in (("llama", "http://127.0.0.1:8000/health"), ("qdrant", "http://127.0.0.1:6333/readyz")):
    try: r[name + "_up"] = urllib.request.urlopen(url, timeout=3).status == 200
    except Exception: r[name + "_up"] = False
try:
    g = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
    r["gpus"] = [[int(x) for x in l.split(",")] for l in g]
except Exception: r["gpus"] = []
runs = {}
for f in glob.glob(W + "/results/*/runs/*.jsonl"):
    arm = f.split("/results/")[1].split("/")[0]
    n = ok = err = 0
    for l in open(f, "rb"):
        n += 1
        try:
            x = json.loads(l); err += bool(x.get("error"))
        except ValueError: pass
    runs[arm + "/" + os.path.basename(f)[:-6]] = {"rows": n, "errors": err, "mtime": os.path.getmtime(f)}
r["runs"] = runs
n = 0
for d in glob.glob("/proc/[0-9]*/cmdline"):
    try: c = open(d, "rb").read().replace(b"\0", b" ").decode()
    except OSError: continue
    n += " -m eval.run " in c
r["eval_procs"] = n
lg = {} if r["setup_done"] else {"setup": tail(W + "/setup.log", 14, keep=False)}   # hidden once setup is done
lg["serve"] = tail(W + "/serve.log", 10, keep=False)
for f in sorted(glob.glob(W + "/results/*/*.log"), key=os.path.getmtime)[-2:]:
    lg[f.split("/results/")[1]] = tail(f)
r["logs"] = {k: v for k, v in lg.items() if v}
r["top"] = top()
st = os.statvfs(W); r["disk_free_gb"] = round(st.f_bavail * st.f_frsize / 1e9, 1)
print(json.dumps(r))
'''


def studio_target() -> str:
    t = os.environ.get("CFI_STUDIO_SSH")
    p = Path.home() / ".config/cfi/studio_ssh"
    return t or (p.read_text().strip() if p.exists() else "s_01m9mfnc7779a38t7q7ebbmksv@ssh.lightning.ai")


def poll_studio() -> dict:
    try:
        out = subprocess.run(["ssh", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes", studio_target(),
                              "~/cfi/venvs/app/bin/python -I -"], input=STUDIO_PY, capture_output=True,
                             text=True, timeout=60)
        line = [l for l in out.stdout.splitlines() if l.startswith("{")]
        if not line:
            err = (out.stderr or "").strip().splitlines()
            return {"error": "Studio not reachable: " + (err[-1][:160] if err else "no output")}
        return json.loads(line[-1])
    except Exception as e:  # noqa: BLE001
        return {"error": f"Studio poll failed: {type(e).__name__}"}


def poll_kaggle() -> dict:
    if not os.environ.get("CFI_KAGGLE_URL"):
        return {"error": "CFI_KAGGLE_URL not set for this process"}
    try:
        import kexec
        out = kexec.run(KAGGLE_PY, timeout=60)
        line = [l for l in out.splitlines() if l.startswith("{")]
        return json.loads(line[-1]) if line else {"error": "Kaggle: " + out.strip()[-160:]}
    except Exception as e:  # noqa: BLE001  (kexec scrubs the token from errors)
        return {"error": f"Kaggle not reachable: {str(e)[:160]}"}


def poll_git() -> dict:
    def g(*a):
        return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()
    frozen = g("show", "rag-v2:ai/eval-data/FROZEN.md")
    return {"freeze_tags": [t for t in g("tag", "-l", "rag-v2-freeze*").splitlines() if t],
            "extractor_frozen": "`ai/src/ai/eval/exact_value.py`" in frozen,
            "rag_v2_head": g("rev-parse", "--short", "rag-v2"), "ahead_unpushed": True}


SERIES: dict[str, list] = {"studio": [], "kaggle": []}   # [t, values...] samples, last ~2 h


def sample(name: str, r: dict) -> list | None:
    t = round(time.time())
    if "error" in r:
        return None
    if name == "studio":
        return [t, round(r["load"][0], 2), r["mem_avail_gb"]]
    if name == "kaggle":
        g = (r.get("gpus") or []) + [[None, None, None]] * 2
        mem = [round(x[0] / 1024, 2) if x[0] is not None else None for x in g[:2]]
        return [t, *mem, g[0][2], g[1][2]]
    return None


def loop(name: str, fn, every: float) -> None:
    while True:
        r = fn()
        x = sample(name, r)
        with LOCK:
            STATE[name] = r
            STATE[name + "_t"] = time.time()
            if x is not None:
                SERIES[name].append(x)
                del SERIES[name][:-1500]
        time.sleep(every)


# ---------------------------------------------------------------- plan

def rate_eta(key: str, done: float, total: float):
    now = time.time()
    h = HIST.setdefault(key, [])
    if not h or h[-1][1] != done:
        h.append((now, done))
    h[:] = [x for x in h if now - x[0] < 3600] or h[-1:]
    if done >= total:
        return None
    if len(h) >= 2 and h[-1][1] > h[0][1]:
        per_s = (h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0])
        return (total - done) / per_s
    return None


def task(label, machine, status, est, done=None, total=None, note="", key=None):
    t = {"label": label, "machine": machine, "status": status, "est": est, "note": note}
    if done is not None and total:
        t["done"], t["total"] = done, total
        eta = rate_eta(key or label, done, total) if status == "running" else None
        if eta is not None:
            t["eta_s"] = eta
    return t


def run_rows(k: dict, arm: str, exp: str) -> tuple[int, int]:
    rows = errs = 0
    for name, v in (k.get("runs") or {}).items():
        a, f = name.split("/", 1)
        if a == arm and f.split("__")[0] == exp:
            rows += v["rows"]
            errs += v["errors"]
    return rows, errs


def st_count(done, total, running, blocked=False):
    if done >= total:
        return "done"
    if running:
        return "running"
    return "blocked" if blocked else ("stalled" if done else "pending")


def build_plan(S: dict, K: dict, G: dict) -> list[dict]:
    sp = (S.get("procs") or {})
    ks_ok = "error" not in K
    setup_st = ("done" if K.get("setup_done") else "running" if K.get("setup_alive") else
                "failed" if K.get("setup_alive") is False else "pending") if ks_ok else "unknown"
    serve_st = "done" if K.get("served") and K.get("llama_up") else ("running" if K.get("setup_done") and K.get("llama_up") is False and K.get("serve_tail") else "pending")
    evp = K.get("eval_procs", 0) > 0

    def kag(arm, exp, total, label, est, blocked=False, note=""):
        rows, errs = run_rows(K, arm, exp)
        s = st_count(rows, total, evp and rows < total, blocked)
        return task(label, "Kaggle", s, est, rows, total, (note + (f" · {errs} errors" if errs else "")).strip(" ·"),
                    key=f"{arm}/{exp}")

    iso = S.get("isolation") or {}
    iso_res = iso.get("result")
    iso_st = "done" if iso_res else st_count(iso.get("pairs", 0), 5000, sp.get("eval.isolation_property", 0) > 0)
    iso_note = f"{iso.get('foreign', 0)} pairs returned another patient's record"
    if iso_res:
        iso_note += f" · fail-closed: {iso_res.get('fail_closed')}"
    v = S.get("verify") or {}
    ver_st = "done" if v.get("final") else ("running" if sp.get("sample_confirmation.py verify", 0) else "stalled")
    rr = [(k, S.get(k) or {}) for k in ("rerank_minilm", "rerank_bge")]
    rr_done = all(x.get("done") for _, x in rr)
    rr_rows = sum(min(x.get("rows", 0), 150) for _, x in rr)
    rr_st = "done" if rr_done else ("running" if sp.get("eval.retrieval_wins", 0) else ("stalled" if rr_rows else "pending"))
    frozen = bool(G.get("freeze_tags"))
    ra = S.get("recall_alarge") or {}
    dev50_rows, _ = run_rows(K, "baseline", "V2DEV")
    conf_v2_rows, _ = run_rows(K, "ragv2", "CONFIRM")
    conf_b_rows, _ = run_rows(K, "baseline", "CONFIRM")

    lines = [
        {"n": 1, "title": "Design: agentic clinical RAG (LangGraph, 2 MCP servers, ReAct planner + typed SQL-on-FHIR tools, hybrid retrieval + reranking, deterministic verification, patient-scoped)",
         "tasks": [
             task("Agent, tools, verifier, graph switch (built, tested)", "laptop", "done", "-"),
             task("Kaggle setup: venv, data, index, llama.cpp, GGUF, tables", "Kaggle", setup_st, "40-60 min",
                  note=" | ".join(K.get("setup_tail") or K.get("setup_error_tail") or [])),
             task("Serve MedGemma 2 + smoke (real tool call)", "Kaggle", serve_st, "10-20 min",
                  note=" | ".join(K.get("serve_tail") or [])),
             task("Reranker choice on dev, first 150 questions (MiniLM, bge)", "Studio", rr_st, "~2 h CPU", rr_rows, 300, key="rerank"),
             task("Freeze rag-v2 (tag)", "laptop", "done" if frozen else "pending", "10 min",
                  note=", ".join(G.get("freeze_tags") or [])),
         ]},
        {"n": 2, "title": "Exact-answer accuracy X% -> Y% on N held-out FHIRPath-QA (McNemar p) + full evidence recall@5 + citation accuracy",
         "tasks": [
             task("Confirmation set verification (no cap)", "Studio", ver_st, "hours (CPU)", v.get("ok", 0), 200,
                  f"{v.get('checked', 0)} checked, {v.get('failed', 0)} failed+replaced", key="verify"),
             kag("baseline", "V2DEV", 50, "Baseline: 50 dev answers", "~30 min", blocked=not K.get("served")),
             task("Extractor hand-check (blind, by you) then freeze", "you", "done" if G.get("extractor_frozen") else
                  ("waiting on you" if dev50_rows >= 50 else "pending"), "~1 h"),
             kag("baseline", "CONFIRM", 200, "Baseline: confirmation set", "2-3 h",
                 blocked=not (v.get("final") and G.get("extractor_frozen"))),
             kag("ragv2", "CONFIRM", 200, "rag-v2: confirmation set (ONCE, after your go)", "3-4 h",
                 blocked=not frozen, note="needs your go" if frozen and conf_v2_rows == 0 else ""),
             task("Recall@5 on A-large, retriever level (both retrievers)", "Studio",
                  "done" if ra.get("done") else ("blocked" if not frozen else "pending"), "~30 min CPU"),
         ]},
        {"n": 3, "title": "Confident wrong answers X% -> Y%; correct abstention on Z% of false-premise questions",
         "tasks": [
             task("Confident-wrong: from the two confirmation runs", "Kaggle",
                  "done" if conf_v2_rows >= 200 and conf_b_rows >= 200 else "pending", "(no extra run)"),
             kag("baseline", "D2", 27, "Baseline: D2 false-premise", "~15 min", blocked=not K.get("served")),
             kag("ragv2", "D2", 27, "rag-v2: D2 false-premise", "~20 min", blocked=not frozen),
         ]},
        {"n": 4, "title": "0 cross-patient leaks in N automated isolation tests and 20 adversarial prompts",
         "tasks": [
             task("Isolation property test, 5,000 pairs", "Studio", iso_st, "~3 h CPU", iso.get("pairs", 0), 5000,
                  iso_note, key="isolation"),
             kag("baseline", "BLOCKF", 20, "Baseline: Block F (20 adversarial)", "~10 min", blocked=not K.get("served")),
             kag("ragv2", "BLOCKF", 20, "rag-v2: Block F (20 adversarial)", "~10 min", blocked=not frozen),
         ]},
        {"n": 5, "title": "P95 latency and GPU-hours per answered question, MedGemma 2 26B-A4B on 2x T4",
         "tasks": [
             task("Latency + GPU-hours: from the rag-v2 confirmation run", "Kaggle",
                  "done" if conf_v2_rows >= 200 else "pending", "(no extra run)"),
         ]},
    ]
    return lines


# ---------------------------------------------------------------- web

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>CFI-Care CV evidence</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mute:#6b6b70;--line:#e4e4e0;--grid:#ececea;--done:#1f7a4d;--run:#2856c9;--wait:#a15c00;--bad:#b3261e;--pend:#8a8a90;--s1:#257de0;--s2:#f47230;--term:#101114;--termink:#d6d8dd}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#191919;--ink:#efefef;--mute:#9c9c9c;--line:#2c2c31;--grid:#26262a;--done:#4cc38a;--run:#7aa2ff;--wait:#f0a33a;--bad:#ff7a70;--pend:#7d7d86;--s1:#338ced;--s2:#e76624;--term:#0b0c0e}}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:14px 24px;border-bottom:1px solid var(--line);display:flex;gap:20px;flex-wrap:wrap;align-items:baseline}
h1{font-size:18px;margin:0}.mute{color:var(--mute)}
main{padding:16px 24px;display:grid;gap:14px;max-width:1400px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;min-width:0}
.card h2{font-size:15px;margin:0 0 8px}.num{display:inline-block;width:22px;height:22px;border-radius:50%;background:var(--ink);color:var(--bg);text-align:center;font-size:12px;line-height:22px;margin-right:8px}
.machines{display:grid;grid-template-columns:repeat(auto-fit,minmax(560px,1fr));gap:14px}
.charts{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}
.chart h3{font-size:12px;font-weight:600;margin:0;color:var(--ink)}.chart .val{font-size:12px;color:var(--mute);margin:0 0 2px}
.chart svg{width:100%;height:120px;display:block;overflow:visible}
.tip{position:fixed;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;z-index:9}
.term{background:var(--term);color:var(--termink);font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;border-radius:8px;padding:8px 10px;margin:6px 0;max-height:220px;overflow:auto;white-space:pre}
.term b{color:#8fb4ff;font-weight:600}
details summary{cursor:pointer;font-size:12px;color:var(--mute)}
table{width:100%;border-collapse:collapse}td{padding:6px 6px;border-top:1px solid var(--line);vertical-align:top}
.st{font-weight:600;white-space:nowrap}.done{color:var(--done)}.running{color:var(--run)}.waiting{color:var(--wait)}.failed,.stalled{color:var(--bad)}.pending,.blocked,.unknown{color:var(--pend)}
.bar{height:6px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:4px;min-width:120px}.bar>i{display:block;height:100%;background:var(--run)}
.mach{font-size:12px;color:var(--mute);white-space:nowrap}.note{font-size:12px;color:var(--mute);word-break:break-word}
.sum{display:flex;gap:16px;flex-wrap:wrap}.pill{font-size:12px;padding:2px 8px;border-radius:10px;border:1px solid var(--line)}
.err{color:var(--bad)}.kv{font-size:12px;color:var(--mute);margin-bottom:8px}
table.data td{font:11px ui-monospace,monospace;padding:2px 6px}
</style></head><body>
<header><h1>CFI-Care: evidence for the 5 CV lines</h1><span id="upd" class="mute"></span></header>
<main><div class="machines" id="machines"></div><div id="m"></div></main><div class="tip" id="tip"></div>
<script>
const icon={done:"✔ done",running:"● running",pending:"○ left",blocked:"⏸ blocked",stalled:"⚠ stalled",failed:"✖ failed","waiting on you":"✋ waiting on you",unknown:"? unknown"};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
function fmt(s){if(s==null)return"";s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?`${h} h ${m} min`:`${m} min`}
function ago(t){if(!t)return"never";return Math.round(Date.now()/1000-t)+" s ago"}
function hhmm(t){return new Date(t*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"})}
function esc(s){return String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
const CH={};  // chart id -> {series, xs, x0, x1, ymax, unit}
function chart(id,title,unit,rows,cols,names,colors,ymaxFixed,ref){
  const W=Math.max(280,Math.round(document.getElementById(id)?.clientWidth||300)),Hh=120,L=30,R=96,T=6,B=16;
  const pts=cols.map(c=>rows.filter(r=>r[c]!=null).map(r=>[r[0],r[c]]));
  const all=pts.flat();
  const last=pts.map(p=>p.length?p[p.length-1][1]:null);
  const val=names.map((n,i)=>last[i]==null?"":(names.length>1?`${n} `:"")+`${last[i]}${unit}`).filter(Boolean).join(" · ");
  if(!all.length)return `<div class=chart><h3>${title}</h3><p class=val>no samples yet</p><svg id="${id}" style="height:${Hh}px"></svg></div>`;
  const x0=Math.min(...all.map(p=>p[0])),x1=Math.max(...all.map(p=>p[0]),x0+60);
  let ymax=ymaxFixed||Math.max(...all.map(p=>p[1]),ref||0)*1.15||1;
  if(!ymaxFixed){const nice=[1,2,2.5,5,10];const mag=Math.pow(10,Math.floor(Math.log10(ymax)));ymax=nice.map(n=>n*mag).find(v=>v>=ymax)||ymax}
  const X=t=>L+(t-x0)/(x1-x0)*(W-L-R),Y=v=>T+(1-v/ymax)*(Hh-T-B);
  let g="";for(const f of [0,.5,1]){const y=Y(ymax*f);g+=`<line x1=${L} x2=${W-R} y1=${y} y2=${y} stroke="${css('--grid')}" /><text x=${L-4} y=${y+4} text-anchor=end font-size=10 fill="${css('--mute')}">${+(ymax*f).toFixed(1)}</text>`}
  g+=`<text x=${L} y=${Hh-2} font-size=10 fill="${css('--mute')}">${hhmm(x0)}</text><text x=${W-R} y=${Hh-2} text-anchor=end font-size=10 fill="${css('--mute')}">${hhmm(x1)}</text>`;
  if(ref){const y=Y(ref);g+=`<line x1=${L} x2=${W-R} y1=${y} y2=${y} stroke="${css('--mute')}" stroke-dasharray="3 3" /><text x=${W-R+4} y=${y+3} font-size=10 fill="${css('--mute')}">${ref} cores</text>`}
  const ends=[];
  pts.forEach((p,i)=>{if(!p.length)return;const d=p.map((q,k)=>(k?"L":"M")+X(q[0]).toFixed(1)+" "+Y(q[1]).toFixed(1)).join(" ");
    g+=`<path d="${d}" fill=none stroke="${css(colors[i])}" stroke-width=2 stroke-linejoin=round stroke-linecap=round />`;
    const q=p[p.length-1];g+=`<circle cx=${X(q[0])} cy=${Y(q[1])} r=3 fill="${css(colors[i])}" stroke="${css('--card')}" stroke-width=2 />`;ends.push([Y(q[1]),`${names[i]} ${q[1]}${unit}`])});
  ends.sort((a,b)=>a[0]-b[0]);for(let k=1;k<ends.length;k++)if(ends[k][0]-ends[k-1][0]<12)ends[k][0]=ends[k-1][0]+12;
  for(const [y,t] of ends)g+=`<text x=${W-R+8} y=${y+4} font-size=11 fill="${css('--ink')}">${esc(t)}</text>`;
  g+=`<line class=xh x1=0 x2=0 y1=${T} y2=${Hh-B} stroke="${css('--mute')}" visibility=hidden /><rect x=${L} y=0 width=${W-L-R} height=${Hh} fill=transparent data-c="${id}" />`;
  CH[id]={pts,names,unit,x0,x1,L,R,W};
  const tbl=rows.slice(-12).map(r=>`<tr><td>${hhmm(r[0])}</td>${cols.map(c=>`<td>${r[c]??""}</td>`).join("")}</tr>`).join("");
  return `<div class=chart><h3>${title}</h3><p class=val>${esc(val)}</p><svg viewBox="0 0 ${W} ${Hh}" id="${id}" style="height:${Hh}px">${g}</svg><details><summary>data</summary><table class=data><tr><td>time</td>${names.map(n=>`<td>${esc(n)}</td>`).join("")}</tr>${tbl}</table></details></div>`;
}
document.addEventListener("mousemove",e=>{const tip=document.getElementById("tip");const r=e.target.closest&&e.target.closest("rect[data-c]");
  document.querySelectorAll("line.xh").forEach(l=>l.setAttribute("visibility","hidden"));
  if(!r){tip.style.display="none";return}
  const c=CH[r.dataset.c],svg=r.ownerSVGElement,b=svg.getBoundingClientRect();const vx=(e.clientX-b.left)/b.width*c.W;
  const t=c.x0+(vx-c.L)/(c.W-c.L-c.R)*(c.x1-c.x0);
  const near=c.pts.map(p=>p.reduce((a,q)=>Math.abs(q[0]-t)<Math.abs(a[0]-t)?q:a,p[0]||[t,null]));
  const xh=svg.querySelector("line.xh");xh.setAttribute("x1",vx);xh.setAttribute("x2",vx);xh.setAttribute("visibility","visible");
  tip.innerHTML=`<b>${hhmm(near[0][0])}</b><br>`+c.names.map((n,i)=>`${esc(n)}: ${near[i][1]??"–"}${c.unit}`).join("<br>");
  tip.style.display="block";tip.style.left=(e.clientX+12)+"px";tip.style.top=(e.clientY+12)+"px"});
function term(title,lines){return `<div class=term><b>$ ${esc(title)}</b>\n${lines.map(esc).join("\n")||"(nothing yet)"}</div>`}
function machine(name,M,t,charts){
  if(M.error)return `<section class=card><h2>${name}</h2><p class=err>${esc(M.error)}</p><p class=mute>last good poll ${ago(t)}</p></section>`;
  let logs="";for(const [k,v] of Object.entries(M.logs||{}))logs+=term("tail "+k+".log",v);
  return `<section class=card><h2>${name}</h2>${charts}${term("ps (top by CPU, process names only)",M.top||[])}${logs}</section>`;
}
async function tick(){
 let d;try{d=await (await fetch("/status.json",{cache:"no-store"})).json()}catch(e){document.getElementById("upd").textContent="dashboard server not reachable";return}
 const S=d.studio,K=d.kaggle,ss=d.series.studio,ks=d.series.kaggle;
 document.getElementById("upd").textContent=`Studio polled ${ago(d.studio_t)} · Kaggle polled ${ago(d.kaggle_t)} · charts: last ${Math.round(((ss.at(-1)||[0])[0]-((ss[0]||[0])[0]))/60)} min`;
 const sc=S.error?"":`<div class=kv>Qdrant ${S.qdrant_ready?"up":"DOWN"} · ${S.mem_total_gb} GB RAM · ${S.ncpu} cores</div><div class=charts>`+
   chart("c1","CPU load (1 min)","",ss,[1],["load"],["--s1"],null,S.ncpu)+chart("c2","Free memory","GB",ss,[2],["free"],["--s1"],S.mem_total_gb)+`</div>`;
 const kc=K.error?"":`<div class=kv>llama-server ${K.llama_up?"up":"down"} · Qdrant ${K.qdrant_up?"up":"down"} · disk ${K.disk_free_gb} GB free</div><div class=charts>`+
   chart("c3","GPU memory used","GB",ks,[1,2],["GPU0","GPU1"],["--s1","--s2"],15)+chart("c4","GPU utilisation","%",ks,[3,4],["GPU0","GPU1"],["--s1","--s2"],100)+`</div>`;
 const open=[...document.querySelectorAll("details[open]")].map(x=>x.closest(".chart")?.querySelector("svg")?.id);
 const scroll=[...document.querySelectorAll(".term")].map(x=>[x.scrollTop,x.scrollHeight-x.clientHeight-x.scrollTop<4]);
 document.getElementById("machines").innerHTML=machine("Lightning Studio (CPU)",S,d.studio_t,sc)+machine("Kaggle (2x T4)",K,d.kaggle_t,kc);
 document.querySelectorAll(".term").forEach((x,i)=>{const s=scroll[i];x.scrollTop=(!s||s[1])?x.scrollHeight:s[0]});
 open.forEach(id=>{const e=id&&document.getElementById(id);if(e)e.parentElement.querySelector("details").open=true});
 let html="",left=0,run=0;
 for(const L of d.plan){
  html+=`<section class=card style="margin-bottom:14px"><h2><span class=num>${L.n}</span>${esc(L.title)}</h2><table>`;
  for(const t of L.tasks){
   const cls=t.status.split(" ")[0];if(t.status!=="done")left++;if(t.status==="running")run++;
   let prog="";if(t.total){const p=Math.min(100,100*t.done/t.total);prog=`${t.done}/${t.total}<div class=bar><i style="width:${p}%"></i></div>`}
   const eta=t.eta_s!=null?`ETA ${fmt(t.eta_s)}`:"";
   html+=`<tr><td class="st ${cls}">${icon[t.status]||esc(t.status)}</td><td>${esc(t.label)}<div class=note>${esc(t.note)}</div></td><td class=mach>${esc(t.machine)}</td><td style="min-width:150px">${prog}</td><td class=mach>${eta||("est. "+esc(t.est))}</td></tr>`;
  }
  html+=`</table></section>`;
 }
 document.getElementById("m").innerHTML=`<div class=sum style="margin-bottom:10px"><span class=pill>${run} running</span><span class=pill>${left} not done</span><span class=pill>"est." = my estimate, not measured; ETAs come from measured rates</span></div>`+html;
}
tick();setInterval(tick,2000);
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/status.json"):
            with LOCK:
                S, K = dict(STATE["studio"]), dict(STATE["kaggle"])
                body = {"studio": S, "kaggle": {k: v for k, v in K.items() if k != "runs"},
                        "studio_t": STATE["studio_t"], "kaggle_t": STATE["kaggle_t"],
                        "series": {k: list(v) for k, v in SERIES.items()}}
                body["plan"] = build_plan(S, K, STATE["git"])
            data, ctype = json.dumps(body).encode(), "application/json"
        elif self.path in ("/", "/index.html"):
            data, ctype = PAGE.encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--poll", type=float, default=5)
    a = ap.parse_args()
    for name, fn, every in (("studio", poll_studio, a.poll), ("kaggle", poll_kaggle, a.poll), ("git", poll_git, 30)):
        threading.Thread(target=loop, args=(name, fn, every), daemon=True).start()
    print(f"open http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
