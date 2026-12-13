"""status.json for long jobs: phase, done/total, rate, ETA, cost so far, last error.

Written atomically (temp file + rename) after every step, so a reader never sees half a file.
Pushes a phone notification at 25/50/75 percent and when the phase becomes finished or failed
(each once). Unknown values stay null; cost is "UNMEASURED" without an hourly price.

From Python:  st = JobStatus(path, "doc2fhir", total=102, already_done=7); st.update(done=8)
From a shell: python -m ops.jobstatus RUN_DIR/status.json --job doc2fhir --phase failed --error "exit 3"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ops import notify  # noqa: E402

MILESTONES = (25, 50, 75)
LABELS = {"doc2fhir": "DOC2FHIR run", "rag_index": "Kaggle index build"}


def utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def write(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    os.replace(tmp, path)


def price() -> float | None:
    try:
        return float(os.environ["GPU_PRICE_PER_HOUR"])
    except (KeyError, ValueError):
        return None


def _announce(data: dict, phase: str, error: str | None) -> None:
    """Notify once per milestone and once per terminal phase; record what was sent."""
    label = LABELS.get(data.get("job", ""), data.get("job", "job"))
    sent = set(data.get("notified", []))
    total, done = data.get("total") or 0, data.get("done") or 0
    pct = int(100 * done / total) if total else 0
    for m in MILESTONES:
        if pct >= m and f"{m}%" not in sent and phase == "running":
            notify.send(label, f"{m}% done", tags=("hourglass_flowing_sand",))
            sent.add(f"{m}%")
    if phase in ("finished", "failed", "stopped") and phase not in sent:
        msg = {"finished": "finished", "stopped": "stopped before the end; partial results kept",
               "failed": f"failed{' (' + error[:60] + ')' if error else ''}"}[phase]
        notify.send(label, msg, priority="default" if phase == "finished" else "high",
                    tags=("white_check_mark",) if phase == "finished" else ("warning",))
        sent.add(phase)
    data["notified"] = sorted(sent)


def set_phase(path: Path, job: str, phase: str, error: str | None = None, new_session: bool = False,
              **extra) -> dict:
    """Merge a phase change into an existing status file (shell side). new_session restarts the
    cost clock (a resumed run on a new GPU session) and clears the finish/fail notices."""
    data = read(path)
    now = time.time()
    if new_session:
        data["sessions"] = data.get("sessions", 0) + 1
        data["started_ts"], data["started_utc"] = now, utc(now)
        data.pop("last_error", None)
        data["notified"] = [n for n in data.get("notified", []) if n.endswith("%")]
    data.setdefault("job", job)
    data.setdefault("started_utc", utc(now))
    data.setdefault("started_ts", now)
    data["phase"] = phase
    if error:
        data["last_error"] = error[:300]
    data["updated_utc"] = utc(now)
    data.update({k: v for k, v in extra.items() if v is not None})
    p = price()
    data["cost_usd"] = round((now - data["started_ts"]) / 3600 * p, 3) if p is not None else "UNMEASURED"
    _announce(data, phase, error)
    write(path, data)
    return data


class JobStatus:
    def __init__(self, path: Path, job: str, total: int, already_done: int = 0):
        self.path, self.job, self.total = Path(path), job, total
        self.base = already_done
        self.t0 = time.time()
        data = read(self.path)
        data.setdefault("started_ts", self.t0)
        data.setdefault("started_utc", utc(self.t0))
        data.update(job=job, total=total, done=already_done, failed=data.get("failed", 0))
        self.data = data
        self.update(already_done)

    def update(self, done: int, phase: str = "running", error: str | None = None, failed: int | None = None) -> dict:
        now = time.time()
        d = self.data
        d.update(done=done, phase=phase, updated_utc=utc(now))
        if failed is not None:
            d["failed"] = failed
        if error:
            d["last_error"] = error[:300]
        ran, secs = done - self.base, now - self.t0
        rate = ran / secs * 60 if ran > 0 and secs > 0 else None
        d["rate_per_min"] = round(rate, 3) if rate else None
        left = self.total - done
        d["eta_utc"] = utc(now + left / rate * 60) if rate and left > 0 else None
        p = price()
        d["cost_usd"] = round((now - d["started_ts"]) / 3600 * p, 3) if p is not None else "UNMEASURED"
        _announce(d, phase, error)
        write(self.path, d)
        return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Update a job's status.json from a shell.")
    ap.add_argument("path", type=Path)
    ap.add_argument("--job", required=True)
    ap.add_argument("--phase", required=True)
    ap.add_argument("--error")
    ap.add_argument("--note", help="free text shown by the status command (no data)")
    ap.add_argument("--new-session", action="store_true", help="restart the cost clock (resumed run)")
    a = ap.parse_args(argv)
    set_phase(a.path, a.job, a.phase, a.error, new_session=a.new_session, note=a.note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
