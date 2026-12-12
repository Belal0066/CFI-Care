"""Read-only profiler for a running session (LR-R05).

    python -m runner.profile_run RUN_DIR      # started by smoke_doc2fhir.sh after `session up`

Every 2 s: CPU % and RSS of each process group in pids.json (vLLM's EngineCore is a child of
the API server) -> RUN_DIR/proc.csv. Every 5 s: the /metrics page of each engine (vLLM and
llama.cpp, Prometheus text) -> RUN_DIR/engine_metrics/<name>.prom. It only reads /proc and
GET /metrics, so it does not change the run, and it exits when every process has stopped.
Standard library only (it runs with any python3).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

HZ = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")


def group_stats(pgid: int) -> tuple[float, int, int]:
    """CPU seconds, RSS bytes and process count of one process group."""
    cpu = rss = n = 0
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            fields = open(f"/proc/{d}/stat").read().rsplit(")", 1)[1].split()
            if int(fields[2]) != pgid or fields[0] == "Z":  # a zombie has exited, only not reaped
                continue
            cpu += int(fields[11]) + int(fields[12])
            rss += int(fields[21]) * PAGE
            n += 1
        except (OSError, IndexError, ValueError):
            continue
    return cpu / HZ, rss, n


def metrics_urls(procs: list[dict]) -> dict[str, str]:
    """Engines expose /metrics next to /health (vLLM always, llama.cpp with --metrics)."""
    out = {}
    for p in procs:
        argv = " ".join(p.get("argv") or [])
        if p.get("health_url") and ("vllm" in argv or "llama-server" in argv):
            out[p["name"]] = p["health_url"].rsplit("/", 1)[0] + "/metrics"
    return out


def main(argv: list[str] | None = None) -> int:
    run = Path((argv or sys.argv[1:])[0])
    procs = [p for p in json.loads((run / "pids.json").read_text()) if p["name"] != "telemetry"]
    urls = metrics_urls(procs)
    mdir = run / "engine_metrics"
    mdir.mkdir(exist_ok=True)
    out = run / "proc.csv"
    prev: dict[str, tuple[float, float]] = {}
    last_metrics = 0.0
    with out.open("a") as fh:
        if out.stat().st_size == 0:
            fh.write("t_utc,process,cpu_pct,rss_mib,n_procs\n")
        while True:
            now = time.time()
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))
            alive = 0
            for p in procs:
                cpu_s, rss, n = group_stats(p["pid"])
                alive += bool(n)
                last = prev.get(p["name"])
                prev[p["name"]] = (now, cpu_s)
                pct = round(100 * (cpu_s - last[1]) / (now - last[0]), 1) if last and now > last[0] else ""
                fh.write(f"{stamp},{p['name']},{pct},{rss // 2**20},{n}\n")
            fh.flush()
            if now - last_metrics >= 5:
                last_metrics = now
                for name, url in urls.items():
                    try:
                        body = urllib.request.urlopen(url, timeout=2).read().decode()
                    except OSError:
                        continue
                    with (mdir / f"{name}.prom").open("a") as mf:
                        mf.write(f"# t_utc {stamp}\n")
                        mf.write("".join(line + "\n" for line in body.splitlines() if line and not line.startswith("#")))
            if not alive:
                return 0
            time.sleep(2)


if __name__ == "__main__":
    raise SystemExit(main())
