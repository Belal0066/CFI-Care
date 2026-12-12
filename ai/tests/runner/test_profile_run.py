"""runner.profile_run records process groups and engine metrics URLs, and stops with the session."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import profile_run  # noqa: E402


def test_metrics_urls_only_for_engines():
    procs = [
        {"name": "ocr", "argv": ["/x/vllm", "serve"], "health_url": "http://127.0.0.1:8118/health"},
        {"name": "extractor", "argv": ["/x/llama-server"], "health_url": "http://127.0.0.1:8070/health"},
        {"name": "gateway", "argv": ["python", "-m", "uvicorn"], "health_url": "http://127.0.0.1:8001/v1/health"},
    ]
    assert profile_run.metrics_urls(procs) == {"ocr": "http://127.0.0.1:8118/metrics",
                                               "extractor": "http://127.0.0.1:8070/metrics"}


def test_records_a_process_group_and_exits_when_it_stops(tmp_path):
    p = subprocess.Popen(["sleep", "3"], start_new_session=True)
    (tmp_path / "pids.json").write_text(json.dumps([{"name": "worker", "pid": p.pid, "argv": ["sleep"], "health_url": ""}]))
    assert profile_run.main([str(tmp_path)]) == 0
    rows = (tmp_path / "proc.csv").read_text().splitlines()
    assert rows[0] == "t_utc,process,cpu_pct,rss_mib,n_procs"
    assert any(r.endswith(",1") and ",worker," in r for r in rows[1:])
    assert rows[-1].endswith(",0")
    p.wait()
