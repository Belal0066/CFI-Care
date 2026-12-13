"""Status files, phone notifications, the Kaggle build watcher and the status view (no network)."""
from __future__ import annotations

import gzip
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI))

from ops import jobstatus, notify, status  # noqa: E402


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


watch = load(AI / "kaggle/watch_build.py", "watch_build")
kexec = load(AI / "kaggle/kexec.py", "kexec")


def record(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda title, msg, *a, **k: sent.append((title, msg)) or True)
    return sent


# ---------------------------------------------------------------- notify
def test_no_topic_sends_nothing(monkeypatch, tmp_path):
    monkeypatch.delenv("CFI_NTFY_TOPIC", raising=False)
    monkeypatch.setattr(notify, "topic_files", lambda: [tmp_path / "none"])
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert notify.send("t", "m") is False


def test_send_posts_to_the_topic_and_never_raises(monkeypatch):
    monkeypatch.setenv("CFI_NTFY_TOPIC", "cfi-test")
    seen = []

    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda req, timeout: seen.append(req) or R())
    assert notify.send("DOC2FHIR run", "x" * 900, priority="high")
    req = seen[0]
    assert req.full_url.endswith("/cfi-test") and len(req.data) == 500 and req.headers["Priority"] == "high"
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert notify.send("t", "m") is False


def test_new_topic_is_private_file(tmp_path):
    t = notify.new_topic(tmp_path / "ntfy_topic")
    assert t.startswith("cfi-") and len(t) >= 20
    assert (tmp_path / "ntfy_topic").stat().st_mode & 0o077 == 0


# ---------------------------------------------------------------- jobstatus
def test_status_rate_eta_cost_and_milestones_once(monkeypatch, tmp_path):
    sent = record(monkeypatch)
    monkeypatch.delenv("GPU_PRICE_PER_HOUR", raising=False)
    clock = iter(range(1000, 100000, 60))
    monkeypatch.setattr(jobstatus.time, "time", lambda: float(next(clock)))
    st = jobstatus.JobStatus(tmp_path / "s.json", "doc2fhir", total=8, already_done=2)
    d = st.update(3)
    assert d["cost_usd"] == "UNMEASURED" and d["rate_per_min"] and d["eta_utc"]
    for n in (4, 5, 6, 7):
        st.update(n)
    assert [m for _, m in sent] == ["25% done", "50% done", "75% done"]   # 2/8 at start already counts
    st.update(8, phase="finished")
    st.update(8, phase="finished")
    assert [m for _, m in sent].count("finished") == 1
    assert json.loads((tmp_path / "s.json").read_text())["done"] == 8


def test_shell_phase_merges_and_failure_is_high_priority(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(notify, "send", lambda t, m, priority="default", tags=(): calls.append((m, priority)) or True)
    monkeypatch.setenv("GPU_PRICE_PER_HOUR", "0.8")
    p = tmp_path / "s.json"
    jobstatus.set_phase(p, "doc2fhir", "starting", note="dev, 5 reports")
    jobstatus.set_phase(p, "doc2fhir", "failed", error="exit 3")
    d = json.loads(p.read_text())
    assert d["phase"] == "failed" and d["note"] == "dev, 5 reports" and isinstance(d["cost_usd"], float)
    assert calls == [("failed (exit 3)", "high")]


def test_jobstatus_cli_runs_from_a_shell(tmp_path):
    p = tmp_path / "s.json"
    r = subprocess.run([sys.executable, "-m", "ops.jobstatus", str(p), "--job", "doc2fhir", "--phase", "scoring"],
                       cwd=AI, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert json.loads(p.read_text())["phase"] == "scoring"


# ---------------------------------------------------------------- Kaggle watcher
def kaggle_work(tmp_path: Path, pid: int) -> Path:
    data = tmp_path / "mimic-iv-fhir-demo/2.1.0/fhir"
    data.mkdir(parents=True)
    for name, n in (("A.ndjson.gz", 40), ("B.ndjson.gz", 60)):
        with gzip.open(data / name, "wt") as f:
            f.write("{}\n" * n)
    (tmp_path / "build_rag.log").write_text("[build 00:56:12] process 0 (GPU 0): A.ndjson.gz\n"
                                            "[build 00:56:12] process 1 (GPU 1): B.ndjson.gz\n")
    (tmp_path / "build_progress_0.json").write_text(json.dumps({"A.ndjson.gz": 40}))
    (tmp_path / "build_progress_1.json").write_text(json.dumps({"B.ndjson.gz": 20}))
    (tmp_path / "build_rag.pid").write_text(str(pid))
    return tmp_path


def test_watcher_totals_and_finish(monkeypatch, tmp_path):
    pushes = []
    monkeypatch.setattr(watch, "push", lambda w, t, m, p="default": pushes.append(m))
    work = kaggle_work(tmp_path, 999999)
    assert watch.file_groups((work / "build_rag.log").read_text()) == [["A.ndjson.gz"], ["B.ndjson.gz"]]
    (work / "rag_index").mkdir()
    (work / "rag_index/SHA256SUMS").write_text("x")
    assert watch.main(["--work", str(work), "--interval", "0"]) == 0
    s = json.loads((work / "build_status.json").read_text())
    assert s["total"] == 100 and s["done"] == 60 and s["phase"] == "finished"
    assert pushes[-1].startswith("finished")


def test_watcher_reports_a_dead_build(monkeypatch, tmp_path):
    pushes = []
    monkeypatch.setattr(watch, "push", lambda w, t, m, p="default": pushes.append(m))
    work = kaggle_work(tmp_path, 999999)          # no such process
    assert watch.main(["--work", str(work), "--interval", "0"]) == 1
    assert pushes == ["stopped without finishing"]


# ---------------------------------------------------------------- kexec and status view
def test_kexec_never_shows_the_token(monkeypatch):
    monkeypatch.setenv("CFI_KAGGLE_URL", "https://k.example?token=SECRET123")
    assert kexec.endpoint() == ("https://k.example", "SECRET123")
    monkeypatch.setattr(kexec.urllib.request, "urlopen",
                        lambda req, timeout: (_ for _ in ()).throw(OSError(f"refused {req.full_url}")))
    try:
        kexec.kernels()
    except RuntimeError as e:
        assert "SECRET123" not in str(e) and "<token>" in str(e)
    else:
        raise AssertionError("expected an error")


def test_status_view_cpu_gpu_and_kaggle_lines(monkeypatch):
    monkeypatch.delenv("CFI_PRICES", raising=False)
    s_cpu = {"gpu": None, "uptime_s": 5 * 3600, "run": "r1", "status": None, "items_written": 7,
             "has_scores": True, "smoke_running": False, "cap_watchdog": False}
    k = {"kernel": "idle", "status": {"phase": "running", "done": 500, "total": 1000, "rate_per_min": 3400.0,
                                      "eta_utc": "2026-12-13T05:20:00Z", "stalled_min": 0}, "index_files": []}
    b = {"counts": {"done": 1, "todo": 2}, "in_progress": [], "blocked": 0}
    text = status.render(s_cpu, k, b)
    assert "PAID" in text and "7 items written" in text and "500/1000 (50%)" in text and "ETA 05:20 UTC" in text
    s_gpu = dict(s_cpu, gpu="NVIDIA L4, 300 MiB, 5 %", uptime_s=3600)
    assert "about $0.80 since boot" in status.render(s_gpu, {"error": "skipped"}, b)


def test_watcher_reports_a_shard_build_stopped_at_its_time_limit(monkeypatch, tmp_path):
    pushes = []
    monkeypatch.setattr(watch, "push", lambda w, t, m, p="default": pushes.append(m))
    work = kaggle_work(tmp_path, 999999)
    (work / "rag_index").mkdir()
    (work / "rag_index/PARTIAL").write_text("2026-12-13T12:00:00Z")
    assert watch.main(["--work", str(work), "--interval", "0"]) == 0
    assert json.loads((work / "build_status.json").read_text())["phase"] == "partial"
    assert pushes == ["stopped at the time limit; shards saved: start a new version to continue"]
