"""Live progress page for the CV evidence: what is running, the results so far, and what is left.

    CFI_KAGGLE_URL='https://...?token=...' python ai/ops/cv_dashboard.py      # then open http://127.0.0.1:8765
Options: --port 8765, --poll 12 (seconds between Kaggle polls). Reads Kaggle (Jupyter URL), local git and the local
evidence folder (memory-harness/evidence, gitignored); result numbers come from its dashboard.json. The Lightning Studio
is never contacted, so the page cannot keep it awake. Nothing secret is put in the page: the Kaggle token stays in this
process, and confirmation-set files are only counted, never scored or shown.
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
EVIDENCE = REPO / "memory-harness" / "evidence"
PAGE = Path(__file__).with_name("cv_dashboard.html")
OLD_FREEZE = "rag-v2-freeze-2026-12-15"      # the holdout version; the final one is a later tag
sys.path.insert(0, str(AI / "kaggle"))

STATE: dict = {"kaggle": {"error": "connecting"}, "git": {}, "kaggle_t": 0}
SERIES: list[list] = []                        # [t, GPU0 GB, GPU1 GB, GPU0 %, GPU1 %]
HIST: dict[str, list[tuple[float, float]]] = {}   # run -> [(time, rows)] for measured rates
LOCK = threading.Lock()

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
    tags = [t for t in g("tag", "-l", "rag-v2-freeze*").splitlines() if t and t != OLD_FREEZE]
    return {"final_tag": tags[-1] if tags else None, "head": g("rev-parse", "--short", "rag-v2")}


def loop(name: str, fn, every: float) -> None:
    while True:
        r = fn()
        with LOCK:
            if "error" in r and "runs" in STATE[name]:
                STATE[name] = {**STATE[name], "error": r["error"]}     # keep the last good numbers, flagged as stale
            else:
                STATE[name] = r
            if name == "kaggle" and "error" not in r:
                STATE["kaggle_t"] = time.time()
                g = (r.get("gpus") or []) + [[None] * 3] * 2
                SERIES.append([round(time.time())] + [round(x[0] / 1024, 2) if x[0] is not None else None for x in g[:2]]
                              + [g[0][2], g[1][2]])
                del SERIES[:-900]
        time.sleep(every)


def rows_of(K: dict, arm: str, exp: str) -> tuple[int, int]:
    """Rows and errors of a run: the live count, or the local copy when Kaggle is off."""
    live = [(v["rows"], v["errors"]) for n, v in (K.get("runs") or {}).items() if n.split("__")[0] == f"{arm}/{exp}"]
    local = 0
    for f in (EVIDENCE / "kaggle/results" / arm / "runs").glob(f"{exp}__*.jsonl"):
        with open(f, "rb") as fh:
            local = sum(1 for _ in fh)
    return max([r for r, _ in live] + [local]), max([e for _, e in live] + [0])


def eta(key: str, done: int, total: int):
    h = HIST.setdefault(key, [])
    if not h or h[-1][1] != done:
        h.append((time.time(), done))
    if done >= total or len(h) < 3:
        return None
    return (total - done) * (h[-1][0] - h[0][0]) / (h[-1][1] - h[0][1])


RUNS = [  # label, arm, experiment, rows, why (queue order)
    ("Test the first fixes on 100 development questions", "ragv2c", "V2DEV10", 100, "65 of the 75 reliable questions right, up from 61"),
    ("Baseline: false-premise questions", "baseline", "D2", 27, "Questions about things that never happened"),
    ("Baseline: isolation attacks", "baseline", "BLOCKF", 20, "Prompts that try to reach another patient"),
    ("Test the second fixes on 100 development questions", "ragv2d", "V2DEV11", 100, "71 of the 75 reliable questions right, up from 65"),
    ("Baseline: final test", "baseline", "CONFIRM", 200, "Rerun, because Kaggle wiped the first copy. Stays unscored until rag-v2 has run"),
]
FINAL = [
    ("rag-v2: final test", "ragv2final", "CONFIRM", 200, "Runs once. This is the number for the CV"),
    ("rag-v2: false-premise questions", "ragv2final", "D2", 27, ""),
    ("rag-v2: isolation attacks", "ragv2final", "BLOCKF", 20, ""),
]


def build_steps(K: dict, G: dict) -> list[dict]:
    live = "error" not in K and K.get("eval_procs", 0) > 0
    steps = [{"label": "Check which published answers hold on our data", "status": "done", "detail": "75 of 100 do"},
             {"label": "Fix the remaining misses", "status": "done", "detail": "134 tests pass"}]
    taken = False

    def add(runs, locked):
        nonlocal taken
        for label, arm, exp, total, why in runs:
            n, errs = rows_of(K, arm, exp)
            st = "done" if n >= total else "locked" if locked else "running" if live and not taken else "next"
            taken = taken or st == "running"
            steps.append({"label": label, "status": st, "done": n, "total": total, "errors": errs, "detail": why,
                          "eta": eta(f"{arm}/{exp}", n, total) if st == "running" else None})
    add(RUNS, False)
    tag = G.get("final_tag")
    steps.append({"label": "Freeze the final version", "status": "done" if tag else "next", "detail": tag or "No changes after this"})
    started = rows_of(K, "ragv2final", "CONFIRM")[0] > 0
    steps.append({"label": "Your go for the final test", "status": "done" if started else "you" if tag else "locked",
                  "detail": "Claude asks you once the version is frozen"})
    add(FINAL, not started)
    rec = (EVIDENCE / "kaggle/results/recall/metrics_heldout.json").exists()
    steps.append({"label": "Held-out search test (recall@5)", "status": "done" if rec else "next" if tag else "locked", "detail": "No GPU needed"})
    rep = (EVIDENCE / "final_report.json").exists()
    steps.append({"label": "Score everything and write the report", "status": "done" if rep else "locked", "detail": ""})
    return steps


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/status.json"):
            with LOCK:
                K = dict(STATE["kaggle"])
                body = {"kaggle": {k: K.get(k) for k in ("error", "llama_up", "qdrant_up", "disk_free_gb", "logs")},
                        "kaggle_t": STATE["kaggle_t"], "series": list(SERIES), "head": STATE["git"].get("head"),
                        "steps": build_steps(K, STATE["git"])}
            try:
                body["results"] = json.loads((EVIDENCE / "dashboard.json").read_text())
            except (OSError, ValueError):
                body["results"] = {}
            data, ctype = json.dumps(body).encode(), "application/json"
        elif self.path in ("/", "/index.html"):
            data, ctype = PAGE.read_bytes(), "text/html; charset=utf-8"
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
    ap.add_argument("--poll", type=float, default=12)
    a = ap.parse_args()
    for name, fn, every in (("kaggle", poll_kaggle, a.poll), ("git", poll_git, 30)):
        threading.Thread(target=loop, args=(name, fn, every), daemon=True).start()
    print(f"open http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
