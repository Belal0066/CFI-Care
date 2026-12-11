#!/usr/bin/env python3
"""LR-R05 (minimal): timing and cost summary of a DOC2FHIR run directory -> summary.json.

Seconds per page are measured wall time through the gateway (queue + OCR + extraction +
validation + delivery), per item. Cost = session wall time x GPU_PRICE_PER_HOUR (env; left
out when unset). The profile's result label is copied in: rtx2070 profiles run elsewhere
are labelled "rtx2070-config-on-H100" and are never RTX 2070 latency.

  python summarize_run.py RUN_DIR [--results doc2fhir_dev.jsonl]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))], 3)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--results", default="doc2fhir_dev.jsonl")
    args = ap.parse_args(argv)
    rows = [json.loads(x) for x in (args.run_dir / args.results).read_text().splitlines() if x.strip()]
    manifest = json.loads((args.run_dir / "manifest.json").read_text())
    ok = [r for r in rows if not r.get("error")]
    by_cond: dict[str, list[float]] = defaultdict(list)
    for r in ok:
        by_cond[r["condition"]].append(r["sec_per_page"])
    stage = defaultdict(list)
    for r in ok:
        for k, v in (r.get("stage_metrics") or {}).items():
            if isinstance(v, (int, float)) and k.endswith("_sec"):
                stage[k].append(float(v))
    start = dt.datetime.fromisoformat(manifest["start_utc"])
    end = dt.datetime.fromisoformat(manifest["end_utc"]) if manifest.get("end_utc") else dt.datetime.now(dt.timezone.utc)
    hours = (end - start).total_seconds() / 3600
    price = os.environ.get("GPU_PRICE_PER_HOUR")
    all_spp = [r["sec_per_page"] for r in ok]
    summary = {
        "run_id": manifest["run_id"], "profile": manifest["profile"], "result_label": manifest["result_label"],
        "gpu": manifest.get("gpu"), "git": manifest.get("git"),
        "items": len(rows), "items_ok": len(ok), "items_failed": len(rows) - len(ok),
        "states": dict(sorted(defaultdict(int, {s: sum(1 for r in rows if r.get("state") == s)
                                                for s in {r.get("state") for r in rows}}).items(), key=lambda kv: str(kv[0]))),
        "pages_ok": sum(r["n_pages"] for r in ok),
        "sec_per_page": {"p50": pct(all_spp, 0.5), "p90": pct(all_spp, 0.9), "max": max(all_spp) if all_spp else None,
                         "mean": round(statistics.fmean(all_spp), 3) if all_spp else None},
        "sec_per_page_by_condition": {c: {"p50": pct(v, 0.5), "max": max(v), "n": len(v)} for c, v in sorted(by_cond.items())},
        "stage_p50_sec": {k: pct(v, 0.5) for k, v in sorted(stage.items())},
        "startup_sec": manifest.get("startup_sec"), "gpu_peak": (manifest.get("shutdown") or {}).get("gpu_peak"),
        "session_hours": round(hours, 4),
        "cost_usd": round(hours * float(price), 3) if price else "UNMEASURED (GPU_PRICE_PER_HOUR not set)",
        "errors": [{"id": r["id"], "error": r["error"][:300]} for r in rows if r.get("error")],
    }
    (args.run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
