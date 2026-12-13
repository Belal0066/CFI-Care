"""Resume, stale cleanup, port checks and the after-run decision (LR resilience step 2). No GPU."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI))

from ops import jobstatus  # noqa: E402
from runner import runs, session  # noqa: E402
from runner.engines import LaunchSpec  # noqa: E402

KEY = runs.run_key("doc2fhir_smoke_small_gpu", "test_primary", 34, "scan_noisy,photo,scan_clean", code="c1")


def run_dir(root: Path, name: str, key: dict, phase: str | None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "run_key.json").write_text(json.dumps(key))
    if phase:
        (d / "status.json").write_text(json.dumps({"phase": phase}))
    return d


# ---------------------------------------------------------------- resume
def test_key_ignores_condition_order_and_tracks_code():
    assert KEY == runs.run_key("doc2fhir_smoke_small_gpu", "test_primary", 34, "photo,scan_clean,scan_noisy", code="c1")
    assert KEY != runs.run_key("doc2fhir_smoke_small_gpu", "test_primary", 34, "photo,scan_clean,scan_noisy", code="c2")
    assert runs.code_version().count("-") == 2 and "unknown" not in runs.code_version()


def test_pick_resumes_the_newest_unfinished_run_with_the_same_key(tmp_path):
    run_dir(tmp_path, "20261213T010000Z-a", KEY, "stopped")
    newer = run_dir(tmp_path, "20261213T020000Z-a", KEY, "failed")
    run_dir(tmp_path, "20261213T030000Z-b", dict(KEY, reports=5), "stopped")   # other key
    assert runs.pick_resume(tmp_path, KEY) == newer


def test_pick_starts_fresh_after_a_finished_run_or_a_code_change(tmp_path):
    run_dir(tmp_path, "20261213T010000Z-a", KEY, "stopped")
    run_dir(tmp_path, "20261213T020000Z-a", KEY, "finished")
    assert runs.pick_resume(tmp_path, KEY) is None
    assert runs.pick_resume(tmp_path, dict(KEY, code="c2")) is None


def test_runs_without_a_key_are_never_resumed(tmp_path):
    (tmp_path / "20261213T004956Z-old").mkdir()     # the invalid 2026-12-13 T4 run has no run_key.json
    assert runs.pick_resume(tmp_path, KEY) is None


# ---------------------------------------------------------------- after-run decision
def test_decide():
    t = time.time()
    fresh = {"started_ts": t}
    assert runs.decide(dict(fresh, phase="finished"), 5000, 1, 0, t) == "release"
    assert runs.decide(dict(fresh, phase="stopped"), 5000, 1, 0, t) == "release"
    assert runs.decide(dict(fresh, phase="failed"), 120, 1, 1, t) == "retry"
    assert runs.decide(dict(fresh, phase="failed"), 120, 2, 1, t) == "keep"
    assert runs.decide(dict(fresh, phase="failed"), 5000, 1, 1, t) == "release"
    assert runs.decide({"phase": "finished", "started_ts": t - 3600}, 30, 1, 1, t) == "retry"   # stale file
    assert runs.decide(dict(fresh, phase="finished"), 30, 1, 2, t) == "retry"   # exit code wins
    assert runs.decide(dict(fresh, phase="running"), 900, 1, 130, t) == "release"  # stopped by hand


def test_new_session_restarts_the_cost_clock(monkeypatch, tmp_path):
    from ops import notify
    monkeypatch.setattr(notify, "send", lambda *a, **k: True)
    p = tmp_path / "status.json"
    p.write_text(json.dumps({"job": "doc2fhir", "phase": "stopped", "started_ts": 1.0, "last_error": "x",
                             "notified": ["25%", "stopped"], "sessions": 1}))
    d = jobstatus.set_phase(p, "doc2fhir", "starting", new_session=True)
    assert d["sessions"] == 2 and d["started_ts"] > 1e9 and "last_error" not in d and d["notified"] == ["25%"]


# ---------------------------------------------------------------- stale processes and ports
def test_cleanup_stops_only_processes_that_are_still_ours(tmp_path):
    ours = subprocess.Popen(["sleep", "300"], start_new_session=True)
    other = subprocess.Popen(["sleep", "301"], start_new_session=True)
    try:
        d = tmp_path / "20261213T000000Z-x"
        d.mkdir()
        (d / "pids.json").write_text(json.dumps([
            {"name": "ocr", "pid": ours.pid, "argv": ["sleep", "300"]},
            {"name": "reused", "pid": other.pid, "argv": ["/opt/vllm"]}]))   # pid now runs something else
        out = session.cleanup_stale(tmp_path)
        assert len(out) == 1 and "ocr" in out[0]
        assert ours.wait(timeout=10) is not None and other.poll() is None
    finally:
        for p in (ours, other):
            p.kill()
            p.wait()


def test_busy_port_is_named_before_anything_starts():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        spec = LaunchSpec(name="gateway", argv=["x"], env={}, health_url=f"http://127.0.0.1:{port}/v1/health",
                          health_timeout_s=1)
        assert session.busy_ports([spec]) == [f"gateway port {port}"]


# ---------------------------------------------------------------- on_boot.sh with fakes
def fake(tmp: Path, name: str, body: str) -> str:
    p = tmp / name
    p.write_text("#!/usr/bin/env bash\n" + body)
    p.chmod(0o755)
    return str(p)


def boot(tmp_path: Path, smoke_body: str, queue: str | None, gpu: str = "NVIDIA L4",
         dev_glob: str = "/nonexistent/nvidia*") -> tuple[str, Path]:
    home = tmp_path / "home"
    cfi = home / "cfi"
    (cfi / "runs").mkdir(parents=True)
    if queue is not None:
        (cfi / "queue").mkdir()
        (cfi / "queue/doc2fhir.env").write_text(queue)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "CFI_HOME": str(cfi), "CFI_NO_PULL": "1",
           "CFI_DEV_GLOB": dev_glob,
           "CFI_NVIDIA_SMI": fake(tmp_path, "smi", f"echo '{gpu}'\n"),
           "CFI_CAP_CMD": fake(tmp_path, "cap", "echo 'cap armed'; echo SESSION_TIMEOUT_S=3000\n"),
           "CFI_SWITCH_CMD": fake(tmp_path, "switch", f"touch '{tmp_path}/switched'\n"),
           "CFI_SMOKE_CMD": fake(tmp_path, "smoke", smoke_body)}
    r = subprocess.run(["bash", str(AI / "studio/on_boot.sh")], env=env, capture_output=True, text=True, timeout=60)
    return r.stdout + r.stderr, cfi


def smoke(phase: str, code: int) -> str:
    return f'''d="$CFI_HOME/runs/r$(date +%s%N)"; mkdir -p "$d"; ln -sfn "$d" "$CFI_HOME/runs/latest"
echo x >> "$CFI_HOME/attempts"
python3 -c 'import json,sys,time; json.dump({{"phase": "{phase}", "started_ts": time.time()}}, open(sys.argv[1], "w"))' "$d/status.json"
exit {code}
'''


def test_boot_runs_the_queue_and_releases_after_a_clean_finish(tmp_path):
    log, cfi = boot(tmp_path, smoke("finished", 0), 'SET=test_primary REPORTS=34 GPUS="L4"\n')
    assert (tmp_path / "switched").exists(), log
    assert not (cfi / "queue/doc2fhir.env").exists() and list((cfi / "queue").glob("doc2fhir.env.done-*"))
    assert (cfi / "attempts").read_text().count("x") == 1


def test_boot_retries_a_fast_failure_once_then_keeps_the_gpu(tmp_path):
    log, cfi = boot(tmp_path, smoke("failed", 1), 'GPUS="L4"\n')
    assert (cfi / "attempts").read_text().count("x") == 2, log
    assert not (tmp_path / "switched").exists() and (cfi / "queue/doc2fhir.env").exists()
    assert "kept for debugging" in log or "keep" in log


def test_boot_with_wrong_gpu_type_or_empty_queue_starts_nothing(tmp_path):
    log, cfi = boot(tmp_path, smoke("finished", 0), 'GPUS="L4"\n', gpu="Tesla T4")
    assert not (cfi / "attempts").exists() and "not started" in log and not (tmp_path / "switched").exists()
    log2, cfi2 = boot(tmp_path / "b", smoke("finished", 0), None)
    assert "nothing queued" in log2 and not (cfi2 / "attempts").exists()


def test_boot_on_unknown_gpu_switches_back_at_once(tmp_path):
    log, _ = boot(tmp_path, smoke("finished", 0), 'GPUS="L4"\n', gpu="NVIDIA A10G")
    assert (tmp_path / "switched").exists() and "no price" in log


def test_stop_run_interrupts_the_capped_step_and_the_trap_runs(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    script = d / "smoke_doc2fhir.sh"   # same name, so stop_run.sh finds it
    script.write_text(f"""#!/usr/bin/env bash
trap 'echo cleaned > {tmp_path}/trap' EXIT
timeout --signal=INT 120 python3 -c 'import time; time.sleep(120)' || echo "cut short" > {tmp_path}/cut
""")
    run = subprocess.Popen(["bash", str(script)], start_new_session=True)
    try:
        time.sleep(1.5)
        r = subprocess.run(["bash", str(AI / "studio/stop_run.sh"), "30"], capture_output=True, text=True, timeout=60)
        assert "interrupting: timeout --signal=INT" in r.stdout and "stopped" in r.stdout, r.stdout + r.stderr
        assert run.wait(timeout=10) == 0
        assert (tmp_path / "cut").exists() and (tmp_path / "trap").read_text().strip() == "cleaned"
    finally:
        run.kill()


def test_gpu_device_without_a_name_switches_back(tmp_path):
    (tmp_path / "nvidia0").write_text("")
    log, _ = boot(tmp_path, smoke("finished", 0), 'GPUS="L4"\n', gpu="", dev_glob=str(tmp_path / "nvidia[0-9]*"))
    assert (tmp_path / "switched").exists() and "cannot price" in log, log


def test_cpu_boot_does_nothing(tmp_path):
    log, cfi = boot(tmp_path, smoke("finished", 0), 'GPUS="L4"\n', gpu="")
    assert "CPU boot" in log and not (tmp_path / "switched").exists() and not (cfi / "attempts").exists()
