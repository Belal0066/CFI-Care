"""Watch a running build_rag_index.sh on Kaggle without touching it (stdlib only).

Every --interval seconds it reads the build's progress files and writes
$WORK/build_status.json (phase, done/total, rate, ETA, last error). It sends phone pushes
(ntfy topic in $WORK/.ntfy_topic) at 25/50/75%, when the index is done (SHA256SUMS written),
when the build process is gone without finishing, and when nothing moves for --stall-min.
Generic text only. Start it detached:
  nohup python3 /kaggle/working/watch_build.py > /kaggle/working/watch_build.log 2>&1 &
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

MILESTONES = (25, 50, 75)


def utc(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def push(work: Path, title: str, msg: str, priority: str = "default") -> None:
    try:
        topic = (work / ".ntfy_topic").read_text().strip()
    except OSError:
        return
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode(),
                                 headers={"Title": title, "Priority": priority}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception:
        pass


def file_groups(log_text: str) -> list[list[str]]:
    """'[build ..] process 0 (GPU 0): a.ndjson.gz,b.ndjson.gz' -> [[a, b], ...] in process order."""
    groups = {}
    for m in re.finditer(r"process (\d+) \(GPU [^)]*\): (\S+)", log_text):
        groups[int(m.group(1))] = m.group(2).split(",")
    return [groups[k] for k in sorted(groups)]


def count_lines(path: Path) -> int:
    n = 0
    with gzip.open(path, "rb") as f:
        for _ in f:
            n += 1
    return n


def totals(work: Path, data: Path) -> dict[str, int]:
    cache = work / "build_totals.json"
    if cache.exists():
        return json.loads(cache.read_text())
    files = [f for g in file_groups((work / "build_rag.log").read_text(errors="replace")) for f in g]
    found = {p.name: p for p in data.rglob("*.ndjson.gz")}
    t = {f: count_lines(found[f]) for f in files if f in found}
    cache.write_text(json.dumps(t, indent=2, sort_keys=True))
    return t


def done_count(work: Path) -> int:
    n = 0
    for p in sorted(work.glob("build_progress_*.json")):
        try:
            n += sum(json.loads(p.read_text()).values())
        except (OSError, ValueError):
            pass
    return n


def alive(work: Path) -> bool:
    try:
        pid = int((work / "build_rag.pid").read_text().strip())
    except (OSError, ValueError):
        return False
    return Path(f"/proc/{pid}").exists()


def last_error(work: Path) -> str | None:
    for p in sorted(work.glob("build_*.log")):
        try:
            lines = p.read_text(errors="replace").splitlines()[-200:]
        except OSError:
            continue
        errs = [l for l in lines if re.search(r"Traceback|ERROR|Error:|exited [1-9]", l)]
        if errs:
            return errs[-1][:200]
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path(os.environ.get("KAGGLE_WORKING", "/kaggle/working")))
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--stall-min", type=int, default=20)
    a = ap.parse_args(argv)
    work, title = a.work, "Kaggle index build"
    out = work / "build_status.json"
    total = sum(totals(work, work / "mimic-iv-fhir-demo").values()) or None
    sent: set[str] = set()
    t0, d0 = time.time(), done_count(work)
    last_move, last_done = t0, d0
    while True:
        now, done = time.time(), done_count(work)
        if done != last_done:
            last_move, last_done = now, done
        finished = (work / "rag_index" / "SHA256SUMS").exists()
        partial = (work / "rag_index" / "PARTIAL").exists()   # shard mode, stopped at its time limit
        running = alive(work)
        phase = "finished" if finished else "running" if running else "partial" if partial else "stopped"
        rate = (done - d0) / (now - t0) * 60 if done > d0 else None
        left = (total - done) if total else None
        status = {
            "job": "rag_index", "phase": phase, "done": done, "total": total,
            "rate_per_min": round(rate, 1) if rate else None,
            "eta_utc": utc(now + left / rate * 60) if rate and left and left > 0 else None,
            "stalled_min": round((now - last_move) / 60, 1),
            "last_error": last_error(work), "updated_utc": utc(now), "cost_usd": 0,
        }
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, indent=2))
        os.replace(tmp, out)
        pct = int(100 * done / total) if total else 0
        for m in MILESTONES:
            if pct >= m and f"{m}%" not in sent and phase == "running":
                push(work, title, f"{m}% done")
                sent.add(f"{m}%")
        if phase == "finished":
            push(work, title, "finished: copy the index to the Studio before the session ends", "high")
            return 0
        if phase == "partial":
            push(work, title, "stopped at the time limit; shards saved: start a new version to continue")
            return 0
        if phase == "stopped":
            push(work, title, "stopped without finishing", "high")
            return 1
        if now - last_move > a.stall_min * 60 and "stall" not in sent:
            push(work, title, f"no progress for {a.stall_min} min", "high")
            sent.add("stall")
        time.sleep(a.interval)


if __name__ == "__main__":
    raise SystemExit(main())
