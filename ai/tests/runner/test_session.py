"""LR-H01..H03, LR-K01: session up/health/down on the laptop with stubs only (no model, no GPU).
The last test is the CPU smoke: the real gateway with stub OCR, stub extractor and the delivery
stub, one dev item through the eval driver and the scorer."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import yaml

AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI))
sys.path.insert(0, str(AI / "eval-data"))

from runner import session  # noqa: E402
from runner.profile import load_profile  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    """A copy of ai/profiles with every port moved to a free one; stubs use this interpreter."""
    dst = tmp_path / "profiles"
    shutil.copytree(AI / "profiles", dst)
    for f in list(dst.glob("*.yaml")) + list((dst / "_shared").glob("*.yaml")):
        data = yaml.safe_load(f.read_text())
        for block in ("engines", "services"):
            for item in (data.get(block) or {}).values():
                if "port" in item:
                    item["port"] = free_port()
        f.write_text(yaml.safe_dump(data, sort_keys=False))
    monkeypatch.setenv("CFI_PYTHON", sys.executable)
    monkeypatch.setenv("CFI_HOME", str(tmp_path / "cfi"))
    return dst


def get(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, json.loads(r.read() or b"{}")


def test_stub_kinds_answer(profiles, tmp_path):
    procs = []
    try:
        for kind in ("downstream", "extractor", "ocr_app"):
            port = free_port()
            spec = session.LaunchSpec(kind, [sys.executable, "-m", "runner.stubs", kind, "--port", str(port)],
                                      {"PYTHONPATH": str(AI)}, f"http://127.0.0.1:{port}/health", 30)
            p = session._start(spec, tmp_path / "run")
            procs.append(p)
            session.wait_healthy(p, 20, 0.2)
        ext = procs[1]["health_url"].replace("/health", "/v1/chat/completions")
        body = {"model": "x", "messages": [], "response_format": {"type": "json_schema",
                                                                    "json_schema": {"name": "intermediate"}}}
        req = urllib.request.Request(ext, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            content = json.loads(r.read())["choices"][0]["message"]["content"]
        assert json.loads(content)["observations"]
    finally:
        for p in procs:
            session.stop(p, 5)


def test_up_status_down_leaves_nothing_running(profiles, tmp_path):
    prof = profiles / "doc2fhir_smoke_cpu.yaml"
    data = yaml.safe_load(prof.read_text())
    data["stub_services"] = []  # stubs only: drop the gateway and OCR app for this lifecycle test
    shared = yaml.safe_load((profiles / "_shared/doc2fhir_services.yaml").read_text())
    for name in ("ocr_app", "gateway"):
        shared["services"].pop(name)
    for key in ("DOC2FHIR_OCR_BASE_URL", "DOC2FHIR_GATEWAY_PORT", "OCR_APP_PORT"):
        shared["app_env"].pop(key)
    (profiles / "_shared/doc2fhir_services.yaml").write_text(yaml.safe_dump(shared, sort_keys=False))
    prof.write_text(yaml.safe_dump(data, sort_keys=False))
    run = tmp_path / "run"
    procs = session.up(str(prof), run)
    try:
        names = [p["name"] for p in procs]
        assert names[-2:] == ["extractor", "downstream_stub"] or set(names) >= {"extractor", "downstream_stub"}
        st = session.status(run)
        # On a GPU machine the session also runs nvidia-smi telemetry, which has no health URL.
        assert st.pop("telemetry", "running") == "running"
        assert all(v.startswith("healthy") for v in st.values()), st
        m = json.loads((run / "manifest.json").read_text())
        assert m["profile"] == "doc2fhir_smoke_cpu" and m["git"]["sha"] and m["result_label"] == "smoke-cpu-stub"
    finally:
        res = session.down(run, quiet=True)
    assert all(not session._alive(p["pid"]) for p in procs)
    assert res["extractor"] in ("stopped", "killed after grace period")
    assert "end_utc" in json.loads((run / "manifest.json").read_text())


def test_a_crashing_process_is_named_with_its_log_and_the_rest_is_stopped(profiles, tmp_path):
    prof = profiles / "doc2fhir_smoke_cpu.yaml"
    data = yaml.safe_load(prof.read_text())
    data["engines"]["extractor"]["stub_kind"] = "extractor"
    prof.write_text(yaml.safe_dump(data, sort_keys=False))
    run = tmp_path / "run"
    os.environ["CFI_PADDLE_PYTHON"] = "/nonexistent/python"  # make the next real service fail to start
    data["stub_services"] = []
    prof.write_text(yaml.safe_dump(data, sort_keys=False))
    try:
        with pytest.raises(session.SessionError) as exc:
            session.up(str(prof), run)
    finally:
        os.environ.pop("CFI_PADDLE_PYTHON", None)
    assert "ocr_app" in str(exc.value) and "setup_studio.sh" in str(exc.value)
    started = json.loads((run / "pids.json").read_text())
    assert started and all(not session._alive(p["pid"]) for p in started)


def test_health_timeout_shows_the_log_tail(tmp_path):
    port = free_port()
    spec = session.LaunchSpec("sleeper", [sys.executable, "-c", "print('loading weights...', flush=True); "
                                          "import time; time.sleep(30)"], {}, f"http://127.0.0.1:{port}/health", 2)
    p = session._start(spec, tmp_path)
    try:
        with pytest.raises(session.SessionError) as exc:
            session.wait_healthy(p, 2, 0.2)
        assert "sleeper not healthy" in str(exc.value) and "loading weights" in str(exc.value)
    finally:
        session.stop(p, 2)


def test_gpu_fraction_and_tool_paths_for_the_studio(monkeypatch, tmp_path):
    monkeypatch.setenv("CFI_HOME", str(tmp_path))
    for k in ("CFI_VLLM_BIN", "CFI_LLAMA_SERVER_BIN", "CFI_PYTHON", "CFI_PADDLE_PYTHON", "HF_HOME"):
        monkeypatch.delenv(k, raising=False)
    env = session.tool_env()
    assert env["CFI_VLLM_BIN"] == str(tmp_path / "venvs/serve/bin/vllm")
    assert env["HF_HOME"] == str(tmp_path / "hf")
    from runner.engines import launch_spec
    spec = launch_spec(load_profile("doc2fhir_smoke_small_gpu").engines["ocr"], 22.5)
    assert spec.argv[0] == str(tmp_path / "venvs/serve/bin/vllm")
    for flag in ("--revision", "--tokenizer-revision", "--code-revision"):
        assert spec.argv[spec.argv.index(flag) + 1] == "c58f4eb0888f3eef2be7a5e9b093476b27f4af51"
    assert "--trust-remote-code" in spec.argv


def test_cpu_smoke_through_the_real_gateway(profiles, tmp_path):
    """G1-style: gateway (real) + stub OCR app + stub extractor + delivery stub; one dev item."""
    import run_doc2fhir as rd

    run = tmp_path / "run"
    procs = session.up(str(profiles / "doc2fhir_smoke_cpu.yaml"), run)
    try:
        gw = next(p for p in procs if p["name"] == "gateway")["health_url"].removesuffix("/v1/health")
        item = next(m for m in rd.read_jsonl(AI / "eval-data/doc2fhir/dev/manifest.jsonl") if m["condition"] == "pdf")
        pdf = tmp_path / "files" / item["pdf_path"]["path"]
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-1.4\n% stub\n")
        import httpx
        with httpx.Client(base_url=gw, timeout=30) as client:
            row = rd.run_item(client, item, tmp_path / "files", timeout_s=60, poll_s=0.5)
        assert row["state"] in ("COMPLETED", "NEEDS_REVIEW", "FAILED"), row
        assert row["job_id"] and row["wall_sec"] > 0
        (run / "smoke_row.json").write_text(json.dumps(row, indent=2, default=str))
    finally:
        session.down(run, quiet=True)
    assert row["state"] in ("COMPLETED", "NEEDS_REVIEW") and not row["error"], \
        f"gateway job: {row['state']} {row['error']}\n" + session._tail(str(run / "logs/gateway.log"), 40)
    import score_doc2fhir as sd
    obs = sd.observations(row["bundle"])
    assert len(obs) >= 2 and sd._R5().ok(row["bundle"]), "bundle missing Observations or not valid R5"


def test_platform_hf_home_is_ignored(monkeypatch, tmp_path):
    """Lightning presets HF_HOME outside CFI_HOME; sessions must read the weights downloaded to CFI_HOME/hf."""
    monkeypatch.setenv("CFI_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HOME", "/elsewhere/.cache/huggingface")
    monkeypatch.delenv("CFI_HF_HOME", raising=False)
    assert session.tool_env()["HF_HOME"] == str(tmp_path / "hf")


def test_qdrant_has_a_launcher_with_storage_under_cfi_home(tmp_path, monkeypatch):
    """RAG audit A01: session up failed on every rag_* profile (no qdrant launcher)."""
    from runner.profile import load_profile

    monkeypatch.setenv("CFI_HOME", str(tmp_path))
    monkeypatch.delenv("CFI_QDRANT_BIN", raising=False)
    p = load_profile("rag_rtx2070")
    spec = session.service_spec("qdrant", p.services["qdrant"], p, tmp_path)
    assert spec.argv == [str(tmp_path / "qdrant/current/qdrant")]
    assert spec.env["QDRANT__SERVICE__HTTP_PORT"] == "6333"
    assert spec.env["QDRANT__STORAGE__STORAGE_PATH"].startswith(str(tmp_path))
    assert spec.health_url.endswith("/readyz")
