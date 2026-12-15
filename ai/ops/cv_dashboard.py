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


def loop(name: str, fn, every: float) -> None:
    while True:
        r = fn()
        with LOCK:
            STATE[name] = r
            STATE[name + "_t"] = time.time()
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
    rr_rows = sum(min(x.get("rows", 0), 463) for _, x in rr)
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
             task("Reranker choice on dev (MiniLM, bge)", "Studio", rr_st, "~1-2 h CPU", rr_rows, 926, key="rerank"),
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
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mute:#6b6b70;--line:#e4e4e0;--done:#1f7a4d;--run:#2856c9;--wait:#a15c00;--bad:#b3261e;--pend:#8a8a90}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1d1d20;--ink:#ececef;--mute:#9a9aa2;--line:#2c2c31;--done:#4cc38a;--run:#7aa2ff;--wait:#f0a33a;--bad:#ff7a70;--pend:#7d7d86}}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:16px 24px;border-bottom:1px solid var(--line);display:flex;gap:24px;flex-wrap:wrap;align-items:baseline}
h1{font-size:18px;margin:0}.mute{color:var(--mute)}
main{padding:16px 24px;display:grid;gap:14px;max-width:1200px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card h2{font-size:15px;margin:0 0 8px}.num{display:inline-block;width:22px;height:22px;border-radius:50%;background:var(--ink);color:var(--bg);text-align:center;font-size:12px;line-height:22px;margin-right:8px}
table{width:100%;border-collapse:collapse}td{padding:6px 6px;border-top:1px solid var(--line);vertical-align:top}
.st{font-weight:600;white-space:nowrap}.done{color:var(--done)}.running{color:var(--run)}.waiting{color:var(--wait)}.failed,.stalled{color:var(--bad)}.pending,.blocked,.unknown{color:var(--pend)}
.bar{height:6px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:4px;min-width:120px}.bar>i{display:block;height:100%;background:var(--run)}
.done .bar>i{background:var(--done)}
.mach{font-size:12px;color:var(--mute);white-space:nowrap}.note{font-size:12px;color:var(--mute);word-break:break-word}
.sum{display:flex;gap:16px;flex-wrap:wrap}.pill{font-size:12px;padding:2px 8px;border-radius:10px;border:1px solid var(--line)}
.err{color:var(--bad)}
</style></head><body>
<header><h1>CFI-Care: evidence for the 5 CV lines</h1><span id="upd" class="mute"></span><span id="mach" class="mute"></span></header>
<main id="m"></main>
<script>
const icon={done:"✔ done",running:"● running",pending:"○ left",blocked:"⏸ blocked",stalled:"⚠ stalled",failed:"✖ failed","waiting on you":"✋ waiting on you",unknown:"? unknown"};
function fmt(s){if(s==null)return"";s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?`${h} h ${m} min`:`${m} min`}
function ago(t){if(!t)return"never";return Math.round(Date.now()/1000-t)+" s ago"}
function esc(s){return String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
async function tick(){
 let d;try{d=await (await fetch("/status.json",{cache:"no-store"})).json()}catch(e){document.getElementById("upd").textContent="dashboard server not reachable";return}
 const S=d.studio,K=d.kaggle;
 document.getElementById("upd").textContent=`Studio polled ${ago(d.studio_t)} · Kaggle polled ${ago(d.kaggle_t)}`;
 let m=[];
 m.push(S.error?`<span class=err>${esc(S.error)}</span>`:`Studio: load ${S.load.map(x=>x.toFixed(1)).join(" ")}, ${S.mem_avail_gb}/${S.mem_total_gb} GB free, Qdrant ${S.qdrant_ready?"up":"DOWN"}`);
 m.push(K.error?`<span class=err>${esc(K.error)}</span>`:`Kaggle: GPUs ${(K.gpus||[]).map(g=>`${(g[0]/1024).toFixed(1)}/${(g[1]/1024).toFixed(0)} GB ${g[2]}%`).join(", ")||"n/a"}, llama ${K.llama_up?"up":"down"}, disk ${K.disk_free_gb} GB free`);
 document.getElementById("mach").innerHTML=m.join(" · ");
 let html="",left=0,run=0;
 for(const L of d.plan){
  html+=`<section class=card><h2><span class=num>${L.n}</span>${esc(L.title)}</h2><table>`;
  for(const t of L.tasks){
   const cls=t.status.split(" ")[0];if(t.status!=="done")left++;if(t.status==="running")run++;
   let prog="";if(t.total){const p=Math.min(100,100*t.done/t.total);prog=`${t.done}/${t.total}<div class=bar><i style="width:${p}%"></i></div>`}
   const eta=t.eta_s!=null?`ETA ${fmt(t.eta_s)}`:"";
   html+=`<tr class="${cls}"><td class="st ${cls}">${icon[t.status]||esc(t.status)}</td><td>${esc(t.label)}<div class=note>${esc(t.note)}</div></td><td class=mach>${esc(t.machine)}</td><td style="min-width:150px">${prog}</td><td class=mach>${eta||("est. "+esc(t.est))}</td></tr>`;
  }
  html+=`</table></section>`;
 }
 html=`<div class=sum><span class=pill>${run} running</span><span class=pill>${left} not done</span><span class=pill>estimates are mine, not measured; ETAs come from measured rates</span></div>`+html;
 document.getElementById("m").innerHTML=html;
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
                        "studio_t": STATE["studio_t"], "kaggle_t": STATE["kaggle_t"]}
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
    ap.add_argument("--poll", type=float, default=10)
    a = ap.parse_args()
    for name, fn, every in (("studio", poll_studio, a.poll), ("kaggle", poll_kaggle, a.poll), ("git", poll_git, 30)):
        threading.Thread(target=loop, args=(name, fn, every), daemon=True).start()
    print(f"open http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
