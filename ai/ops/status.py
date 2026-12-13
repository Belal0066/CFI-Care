"""One status view, run on the laptop: Lightning Studio (SSH), Kaggle (Jupyter URL) and the backlog.

  python ai/ops/status.py            # text
  python ai/ops/status.py --json
Config (never printed): CFI_STUDIO_SSH (or ~/.config/cfi/studio_ssh) = user@ssh.lightning.ai,
CFI_KAGGLE_URL = the Kaggle notebook's Jupyter URL with ?token=..., CFI_HARNESS = work log folder.
Prices per GPU hour: CFI_PRICES="L4=0.80,T4=0.69" (defaults; the Studio CPU machine is free for
its first 4 hours of uptime, then paid). Anything not reachable is shown as such, never guessed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

AI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AI))
RAG_SCOPED_TOTAL = 927_109   # resources in scope for the MIMIC demo index (build_rag_index.sh)
CPU_FREE_S = 4 * 3600

REMOTE = r'''
import glob, json, os, subprocess, time
r = {}
try:
    r["gpu"] = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,utilization.gpu",
                               "--format=csv,noheader"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
except Exception:
    r["gpu"] = None
r["uptime_s"] = int(float(open("/proc/uptime").read().split()[0]))
home = os.path.expanduser("~/cfi")
latest = os.path.join(home, "runs", "latest")
runs = sorted(glob.glob(home + "/runs/2*"))   # names start with the UTC start time
run = os.path.realpath(latest) if os.path.exists(latest) else (runs[-1] if runs else None)
r["run"] = os.path.basename(run) if run else None
def load(p):
    try:
        return json.load(open(p))
    except Exception:
        return None
r["status"] = load(run + "/status.json") if run else None
if run and r["status"] is None and os.path.exists(run + "/doc2fhir_dev.jsonl"):
    r["items_written"] = sum(1 for _ in open(run + "/doc2fhir_dev.jsonl"))
r["has_scores"] = bool(run and os.path.exists(run + "/scores.json"))
pg = lambda pat: subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True).stdout.split()
r["smoke_running"] = bool(pg("smoke_doc2fhir.sh"))
r["cap_watchdog"] = bool(pg("cap reached"))
boot_epoch = time.time() - r["uptime_s"]
try:
    lines = open(home + "/boot.log").read().strip().splitlines()
    since = [l for l in lines if l[:19] >= time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(boot_epoch))]
    r["boot_hook"] = since[-1][:160] if since else "not run yet on this boot (Lightning runs it 3-5 min after boot)"
except Exception:
    r["boot_hook"] = "no boot.log"
try:
    r["cap_line"] = open(home + "/self_cap.log").read().strip().splitlines()[-1][:160]
except Exception:
    r["cap_line"] = None
print(json.dumps(r))
'''


def prices() -> dict[str, float]:
    out = {"L4": 0.80, "T4": 0.69}
    for kv in os.environ.get("CFI_PRICES", "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            out[k.strip().upper()] = float(v)
    return out


def studio_target() -> str | None:
    if os.environ.get("CFI_STUDIO_SSH"):
        return os.environ["CFI_STUDIO_SSH"]
    f = Path.home() / ".config/cfi/studio_ssh"
    return f.read_text().strip() if f.exists() else None


def studio() -> dict:
    target = studio_target()
    if not target:
        return {"error": "CFI_STUDIO_SSH not set"}
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", target, "python3", "-"],
                           input=REMOTE, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"error": "ssh timed out (Studio stopped or switching?)"}
    lines = [l for l in p.stdout.splitlines() if l.startswith("{")]
    if not lines:
        return {"error": f"unreachable (ssh exit {p.returncode}; Studio stopped or switching?)"}
    return json.loads(lines[-1])


def kaggle() -> dict:
    if not os.environ.get("CFI_KAGGLE_URL"):
        return {"error": "CFI_KAGGLE_URL not set"}
    import importlib.util  # ai/kaggle is not a package ("kaggle" would clash with Kaggle's own)
    spec = importlib.util.spec_from_file_location("cfi_kexec", AI / "kaggle" / "kexec.py")
    kexec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kexec)
    r: dict = {}
    try:
        ks = kexec.kernels()
        r["kernel"] = ks[0]["execution_state"] if ks else "none"
        names = {c["name"] for c in kexec.ls("")}
        if "build_status.json" in names:
            r["status"] = json.loads(kexec.cat("build_status.json"))
        else:
            done = 0
            for n in sorted(names):
                if n.startswith("build_progress_") and n.endswith(".json"):
                    done += sum(json.loads(kexec.cat(n)).values())
            r["status"] = {"job": "rag_index", "done": done, "total": RAG_SCOPED_TOTAL,
                           "phase": "unknown (no watcher)"}
        if "rag_index" in names:
            r["index_files"] = sorted(c["name"] for c in kexec.ls("rag_index"))
    except RuntimeError as e:
        r["error"] = f"unreachable ({str(e)[:80]}); session ended or URL expired?"
    return r


def backlog() -> dict:
    root = Path(os.environ.get("CFI_HARNESS", AI.parent / "memory-harness"))
    try:
        tasks = json.loads((root / "backlog.json").read_text())["tasks"]
    except (OSError, ValueError, KeyError):
        return {"error": f"no backlog at {root}"}
    return {"counts": dict(Counter(t.get("status") for t in tasks)),
            "in_progress": [f"{t['id']} {t['title'][:70]}" for t in tasks if t.get("status") == "in-progress"],
            "blocked": len([t for t in tasks if t.get("status") == "blocked"])}


def hm(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def pct(st: dict) -> str:
    d, t = st.get("done"), st.get("total")
    if d is None:
        return "no items yet"
    return f"{d}/{t} ({100 * d / t:.0f}%)" if t else f"{d}/?"


def job_line(st: dict) -> str:
    bits = [st.get("phase", "?"), pct(st)]
    if st.get("rate_per_min"):
        bits.append(f"{st['rate_per_min']}/min")
    if st.get("eta_utc"):
        bits.append(f"ETA {st['eta_utc'][11:16]} UTC")
    if st.get("failed"):
        bits.append(f"{st['failed']} failed")
    if st.get("cost_usd") not in (None, 0):
        bits.append(f"job cost ${st['cost_usd']}" if isinstance(st["cost_usd"], (int, float)) else "cost UNMEASURED")
    if st.get("stalled_min", 0) >= 10:
        bits.append(f"no progress for {st['stalled_min']} min")
    if st.get("last_error"):
        bits.append(f"last error: {st['last_error'][:80]}")
    return ", ".join(bits)


def render(s: dict, k: dict, b: dict) -> str:
    now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    out = [f"status at {now}"]
    if "error" in s:
        out.append(f"Studio   {s['error']}")
    else:
        up = s["uptime_s"]
        if s.get("gpu"):
            name = s["gpu"].split(",")[0].replace("NVIDIA ", "").replace("Tesla ", "").strip()
            price = prices().get(name.split()[0].upper())
            cost = f", about ${up / 3600 * price:.2f} since boot" if price else ", price unknown"
            out.append(f"Studio   GPU {name}, up {hm(up)}{cost}  (GPU mem/util: {', '.join(s['gpu'].split(',')[1:]).strip()})")
        else:
            paid = "now PAID (over 4 h): stop it when idle" if up > CPU_FREE_S else f"free for {hm(CPU_FREE_S - up)} more"
            out.append(f"Studio   CPU, up {hm(up)}, {paid}")
        if s.get("gpu") and s.get("boot_hook"):
            out.append(f"         boot hook: {s['boot_hook']}")
        out.append(f"         cap watchdog {'armed' if s.get('cap_watchdog') else 'not running'}"
                   f"{'; smoke run active' if s.get('smoke_running') else ''}")
        if s.get("run"):
            st = s.get("status")
            line = job_line(st) if st else (f"{s.get('items_written', 0)} items written (older run, no status.json)")
            out.append(f"DOC2FHIR {s['run']}: {line}{'; scores.json written' if s.get('has_scores') else ''}")
    if "error" in k:
        out.append(f"Kaggle   {k['error']}")
    else:
        st = k.get("status") or {}
        out.append(f"Kaggle   kernel {k.get('kernel')}; RAG index {job_line(st)}")
        if "SHA256SUMS" in k.get("index_files", []):
            out.append("         index files ready: copy them to the Studio now (lost when the session ends)")
    if "error" in b:
        out.append(f"Backlog  {b['error']}")
    else:
        c = b["counts"]
        out.append(f"Backlog  {c.get('done', 0)} done, {c.get('in-progress', 0)} in progress, "
                   f"{c.get('todo', 0)} todo, {b['blocked']} blocked")
        out += [f"         > {t}" for t in b["in_progress"]]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-studio", action="store_true")
    ap.add_argument("--no-kaggle", action="store_true")
    a = ap.parse_args(argv)
    s = {"error": "skipped"} if a.no_studio else studio()
    k = {"error": "skipped"} if a.no_kaggle else kaggle()
    b = backlog()
    print(json.dumps({"studio": s, "kaggle": k, "backlog": b}, indent=2) if a.json else render(s, k, b))
    return 0


if __name__ == "__main__":
    sys.exit(main())
