"""Run folders: which one to resume, and what to do with the GPU machine after a run.

  python -m runner.runs pick --runs ~/cfi/runs --profile P --set S --reports N [--conditions C]
      prints the run folder to resume (same key, not finished), or nothing
  python -m runner.runs key RUN_DIR --profile P --set S --reports N [--conditions C]
      records the key in RUN_DIR/run_key.json
  python -m runner.runs decide --status RUN_DIR/status.json --elapsed-s N --attempt K
      prints release | retry | keep (see decide())
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

AI = Path(__file__).resolve().parent.parent
# What decides the results: the pipeline, the profiles and the engine flags. A change to any of
# them means old rows no longer match, so the run starts fresh instead of resuming.
RESULT_CODE = ("ai/src/DOC2FHIR", "ai/profiles", "ai/runner/engines.py")

FAST_FAIL_S = 600       # a failure within 10 minutes is "fast": start-up or wiring, worth one retry
UNFINISHED = {"starting", "running", "scoring", "stopped", "failed"}


def code_version(repo: Path = AI.parent) -> str:
    """Git object ids of RESULT_CODE at HEAD ("unknown" outside git)."""
    out = []
    for path in RESULT_CODE:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", f"HEAD:{path}"], capture_output=True, text=True)
        out.append(r.stdout.strip()[:12] if r.returncode == 0 else "unknown")
    return "-".join(out)


def run_key(profile: str, set_name: str, reports: int, conditions: str = "", code: str | None = None) -> dict:
    conds = ",".join(sorted(c for c in conditions.split(",") if c))
    return {"profile": profile, "set": set_name, "reports": int(reports), "conditions": conds,
            "code": code if code is not None else code_version()}


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def pick_resume(runs: Path, key: dict) -> Path | None:
    """Newest run folder with the same key whose job did not finish. Folder names start with the
    UTC start time, so name order is time order."""
    for d in sorted((p for p in runs.glob("2*") if p.is_dir()), reverse=True):
        if _load(d / "run_key.json") != key:
            continue
        phase = _load(d / "status.json").get("phase")
        return d if phase in UNFINISHED or phase is None else None
    return None


def decide(status: dict, elapsed_s: float, attempt: int, exit_code: int | None = None,
           since: float | None = None) -> str:
    """What to do with the GPU machine after a run.
    release: the run ended cleanly (finished, or stopped by the cap/by hand): switch to CPU.
    retry:   it failed fast on the first attempt: clean up and run once more (resumes).
    keep:    it failed again, or failed fast twice: keep the GPU for debugging; the cap still applies.
    A failure after a long run releases: the time was spent, and a rerun resumes later anyway.
    A status file not written since `since` (the script died before its first update) counts as a
    failure, and so does a non-zero exit next to a "finished" phase; exit 130 is a stop by hand."""
    phase = status.get("phase")
    if since is not None and status.get("started_ts", 0) < since - 5:
        phase = None
    if exit_code == 130:
        phase = "stopped"
    elif exit_code and phase == "finished":
        phase = "failed"
    if phase in ("finished", "stopped"):
        return "release"
    fast = elapsed_s < FAST_FAIL_S
    if fast and attempt == 1:
        return "retry"
    if fast:
        return "keep"
    return "release"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pick", "key"):
        p = sub.add_parser(name)
        if name == "pick":
            p.add_argument("--runs", type=Path, required=True)
        else:
            p.add_argument("run_dir", type=Path)
        p.add_argument("--profile", required=True)
        p.add_argument("--set", required=True)
        p.add_argument("--reports", type=int, required=True)
        p.add_argument("--conditions", default="")
    d = sub.add_parser("decide")
    d.add_argument("--status", type=Path, required=True)
    d.add_argument("--elapsed-s", type=float, required=True)
    d.add_argument("--attempt", type=int, required=True)
    d.add_argument("--exit-code", type=int)
    d.add_argument("--since", type=float, help="epoch seconds when this attempt started")
    a = ap.parse_args(argv)
    if a.cmd == "decide":
        print(decide(_load(a.status), a.elapsed_s, a.attempt, a.exit_code, a.since))
        return 0
    key = run_key(a.profile, a.set, a.reports, a.conditions)
    if a.cmd == "pick":
        d = pick_resume(a.runs, key)
        if d:
            print(d)
    else:
        (a.run_dir / "run_key.json").write_text(json.dumps(key, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
