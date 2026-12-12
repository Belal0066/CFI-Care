"""Budget a full DOC2FHIR test run from a measured smoke run (LR-D10 planning).

    python eval-data/budget_run.py RUN_DIR --price-per-hour 0.8 [--margin 1.3]

Uses the smoke's own per-page seconds, per picture condition (each test set has the
same number of items per condition, while the dev smoke may not). Items run one at a
time, as the driver does. Everything printed is a projection from the measured run,
labelled with how many pages it rests on; a condition the smoke never saw is UNMEASURED.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETS = ("test_primary", "test_generalisation")


def pages_by_condition(set_name: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (HERE / "doc2fhir" / set_name / "manifest.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            out[r["condition"]] = out.get(r["condition"], 0) + int(r["n_pages"])
    return out


def measured_spp(run_dir: Path, results: str) -> dict[str, tuple[float, int]]:
    """Mean seconds per page and pages measured, per condition, over successful items."""
    acc: dict[str, list[float]] = {}
    for line in (run_dir / results).read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("error") or not r.get("n_pages"):
            continue
        a = acc.setdefault(r["condition"], [0.0, 0])
        a[0] += float(r["sec_per_page"]) * int(r["n_pages"])
        a[1] += int(r["n_pages"])
    return {c: (s / n, n) for c, (s, n) in acc.items()}


def budget(run_dir: Path, price: float, margin: float, results: str = "doc2fhir_dev.jsonl") -> dict:
    spp = measured_spp(run_dir, results)
    summary = json.loads((run_dir / "summary.json").read_text()) if (run_dir / "summary.json").exists() else {}
    # summarize_run.py stores seconds per process; processes start one after another.
    raw = summary.get("startup_sec") or 0
    startup = float(sum(raw.values())) if isinstance(raw, dict) else float(raw)
    out = {"from_run": run_dir.name, "profile": summary.get("profile"), "measured": {c: {"sec_per_page": round(v, 2), "pages": n} for c, (v, n) in spp.items()},
           "startup_sec": startup, "margin": margin, "price_per_hour": price, "sets": {}}
    total_s = 0.0
    for s in SETS:
        need = pages_by_condition(s)
        missing = sorted(c for c in need if c not in spp)
        if missing:
            out["sets"][s] = {"pages": sum(need.values()), "projection": f"UNMEASURED: smoke saw no {missing}"}
            total_s = math.nan
            continue
        sec = sum(need[c] * spp[c][0] for c in need)
        total_s += sec
        out["sets"][s] = {"pages": sum(need.values()), "run_hours": round(sec / 3600, 2)}
    if not math.isnan(total_s):
        hours = (total_s + startup * len(SETS)) * margin / 3600
        out["both_sets"] = {"gpu_hours_with_margin": round(hours, 2), "cost_usd_with_margin": round(hours * price, 2)}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--price-per-hour", type=float, required=True)
    ap.add_argument("--margin", type=float, default=1.3, help="multiplier for retries, slow items and set-up")
    ap.add_argument("--results", default="doc2fhir_dev.jsonl")
    a = ap.parse_args(argv)
    b = budget(a.run_dir, a.price_per_hour, a.margin, a.results)
    (a.run_dir / "budget.json").write_text(json.dumps(b, indent=2) + "\n")
    print(json.dumps(b, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
