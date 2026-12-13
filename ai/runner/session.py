"""LR-H01..H03 + minimal LR-R02/R03: bring a profile up, check health, record, bring it down.

  python -m runner.session up <profile> --run-dir DIR [--gpu-gib N]
  python -m runner.session status --run-dir DIR
  python -m runner.session down --run-dir DIR

up: engines one at a time (two vLLM servers starting together misjudge free memory), each
    must pass its health check before the next starts; then services (stubs, OCR app,
    gateway). Any failure names the process, its port and URL, prints the last 30 log
    lines, and stops everything already started. Starts GPU telemetry (nvidia-smi every
    500 ms -> gpu.csv) and writes manifest.json ("a number without a manifest is not a result").
down: SIGTERM each process group in reverse order, SIGKILL after 20 s, then checks that the
    GPU is released (no compute process left, memory used < 500 MiB) and records it.
Paths come from $CFI_HOME (default ~/cfi): venvs/{app,paddle,serve}, llama.cpp/current, hf.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .engines import LaunchSpec, launch_spec
from .profile import Profile, ProfileError, Service, load_profile

AI = Path(__file__).resolve().parents[1]
REPO = AI.parent


class SessionError(RuntimeError):
    pass


def cfi_home() -> Path:
    return Path(os.environ.get("CFI_HOME", Path.home() / "cfi"))


def tool_env() -> dict[str, str]:
    """Binary locations for engines.py, from the Studio layout unless already set."""
    h = cfi_home()
    env = {
        "CFI_VLLM_BIN": os.environ.get("CFI_VLLM_BIN", str(h / "venvs/serve/bin/vllm")),
        "CFI_LLAMA_SERVER_BIN": os.environ.get("CFI_LLAMA_SERVER_BIN", str(h / "llama.cpp/current/llama-server")),
        "CFI_PYTHON": os.environ.get("CFI_PYTHON", str(h / "venvs/app/bin/python")),
        "CFI_PADDLE_PYTHON": os.environ.get("CFI_PADDLE_PYTHON", str(h / "venvs/paddle/bin/python")),
        "CFI_QDRANT_BIN": os.environ.get("CFI_QDRANT_BIN", str(h / "qdrant/current/qdrant")),
        # Not HF_HOME: Lightning presets it to ~/.cache/huggingface, outside CFI_HOME.
        "HF_HOME": os.environ.get("CFI_HF_HOME", str(h / "hf")),
    }
    os.environ.update(env)  # engines.py reads CFI_* at spec time
    return env


# ------------------------------------------------------------------ service launchers

def service_spec(name: str, svc: Service, profile: Profile, run_dir: Path) -> LaunchSpec:
    env = tool_env()
    url = f"http://{svc.host}:{svc.port}{svc.health_path}"
    if svc.always_stub or name in profile.stub_services:
        argv = [env["CFI_PYTHON"], "-m", "runner.stubs", svc.stub_kind, "--host", svc.host, "--port", str(svc.port)]
        return LaunchSpec(name, argv, {"PYTHONPATH": str(AI)}, url, 30)
    app_env = profile.resolved_env()
    if name == "gateway":
        argv = [env["CFI_PYTHON"], "-m", "uvicorn", "gateway.main:app", "--host", svc.host, "--port", str(svc.port)]
        runtime = run_dir / "gateway_runtime"
        return LaunchSpec(name, argv, {**app_env, "PYTHONPATH": str(AI / "src/DOC2FHIR"),
                                       "DOC2FHIR_GATEWAY_RUNTIME_DIR": str(runtime), "_CWD": str(AI / "src/DOC2FHIR")},
                          url, 120)
    if name == "ocr_app":
        app_dir = AI / "src/DOC2FHIR/OCR/OCRpipelie/app"
        return LaunchSpec(name, [env["CFI_PADDLE_PYTHON"], "option3_ui.py"],
                          {**app_env, "PADDLE_PDX_CACHE_HOME": str(cfi_home() / "paddlex"),
                           "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True", "HF_HUB_OFFLINE": "1",
                           "OCR_APP_HOST": svc.host, "OCR_APP_PORT": str(svc.port), "_CWD": str(app_dir)},
                          url, 300)
    if name == "qdrant":
        # Storage lives under CFI_HOME so the built index survives machine switches.
        storage = cfi_home() / "qdrant" / "storage"
        return LaunchSpec(name, [env["CFI_QDRANT_BIN"]],
                          {"QDRANT__SERVICE__HOST": svc.host, "QDRANT__SERVICE__HTTP_PORT": str(svc.port),
                           "QDRANT__SERVICE__GRPC_PORT": str(svc.port + 1),
                           "QDRANT__STORAGE__STORAGE_PATH": str(storage),
                           "QDRANT__STORAGE__SNAPSHOTS_PATH": str(cfi_home() / "qdrant" / "snapshots"),
                           "QDRANT__TELEMETRY_DISABLED": "true", "_CWD": str(cfi_home())},
                          url, 60)
    raise SessionError(f"service {name!r}: no launcher yet (only gateway, ocr_app, qdrant and stubs)")


# ------------------------------------------------------------------ processes

def _start(spec: LaunchSpec, run_dir: Path) -> dict:
    logs = run_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **{k: v for k, v in spec.env.items() if not k.startswith("_")}}
    if spec.argv[0].endswith("llama-server"):
        lib = str(Path(spec.argv[0]).resolve().parent)
        env["LD_LIBRARY_PATH"] = lib + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    log = (logs / f"{spec.name}.log").open("ab")
    try:
        proc = subprocess.Popen(spec.argv, stdout=log, stderr=subprocess.STDOUT, env=env,
                                cwd=spec.env.get("_CWD") or str(AI), start_new_session=True)
    except FileNotFoundError as exc:
        raise SessionError(f"{spec.name}: cannot start {spec.argv[0]} ({exc.strerror}); run ai/studio/setup_studio.sh") from exc
    return {"name": spec.name, "pid": proc.pid, "argv": spec.argv, "health_url": spec.health_url,
            "log": str(logs / f"{spec.name}.log"), "started": time.time()}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie child counts as dead
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


def _ours(proc: dict) -> bool:
    """True only if the pid still runs the program we launched (pids are reused after exit or reboot)."""
    try:
        cmd = Path(f"/proc/{proc['pid']}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return bool(cmd) and cmd[0].decode(errors="replace") == proc["argv"][0]


def _tail(path: str, n: int = 30) -> str:
    try:
        return "\n".join(Path(path).read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return "(no log)"


def wait_healthy(proc: dict, timeout_s: float, poll_s: float = 2.0) -> float:
    t0 = time.monotonic()
    last = "no answer yet"
    while time.monotonic() - t0 < timeout_s:
        if not _alive(proc["pid"]):
            raise SessionError(f"{proc['name']} exited before it was healthy ({proc['health_url']}).\n"
                               f"last log lines ({proc['log']}):\n{_tail(proc['log'])}")
        try:
            with urllib.request.urlopen(proc["health_url"], timeout=5) as r:
                if r.status == 200:
                    return round(time.monotonic() - t0, 1)
                last = f"HTTP {r.status}"
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except Exception as exc:
            last = type(exc).__name__
        time.sleep(poll_s)
    raise SessionError(f"{proc['name']} not healthy after {timeout_s:.0f}s at {proc['health_url']} ({last}).\n"
                       f"last log lines ({proc['log']}):\n{_tail(proc['log'])}")


def stop(proc: dict, grace_s: float = 20) -> str:
    pid = proc["pid"]
    if not _alive(pid):
        return "already stopped"
    if not _ours(proc):
        return "pid now belongs to another program: left alone"
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "already stopped"
    t0 = time.monotonic()
    while time.monotonic() - t0 < grace_s:
        if not _alive(pid):
            return "stopped"
        time.sleep(0.3)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return "killed after grace period"


# ------------------------------------------------------------------ GPU + manifest

def nvidia_smi(*query: str) -> list[str] | None:
    try:
        out = subprocess.run(["nvidia-smi", f"--query-{query[0]}={query[1]}", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip().splitlines() if out.returncode == 0 else None


def gpu_total_gib() -> float | None:
    rows = nvidia_smi("gpu", "memory.total")
    return round(float(rows[0]) / 1024, 2) if rows else None


def start_telemetry(run_dir: Path) -> dict | None:
    if nvidia_smi("gpu", "name") is None:
        (run_dir / "gpu.csv").write_text("# no NVIDIA GPU on this machine: telemetry not recorded\n")
        return None
    out = (run_dir / "gpu.csv").open("w")
    out.write("timestamp,gpu_util_pct,mem_used_mib,mem_total_mib,power_w\n")
    out.flush()
    proc = subprocess.Popen(["nvidia-smi", "--query-gpu=timestamp,utilization.gpu,memory.used,memory.total,power.draw",
                             "--format=csv,noheader,nounits", "-lms", "500"], stdout=out, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    return {"name": "telemetry", "pid": proc.pid, "argv": ["nvidia-smi", "-lms", "500"], "health_url": "",
            "log": str(run_dir / "gpu.csv"), "started": time.time()}


def gpu_peak(run_dir: Path) -> dict:
    path = run_dir / "gpu.csv"
    rows = []
    if path.exists():
        for r in csv.reader(line for line in path.read_text().splitlines()[1:] if line and not line.startswith("#")):
            try:
                rows.append((float(r[1]), float(r[2]), float(r[4])))
            except (ValueError, IndexError):
                continue
    if not rows:
        return {"samples": 0}
    return {"samples": len(rows), "peak_mem_used_mib": max(r[1] for r in rows),
            "peak_util_pct": max(r[0] for r in rows), "peak_power_w": max(r[2] for r in rows)}


def git_state() -> dict:
    def g(*a):
        return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True).stdout.strip()
    return {"sha": g("rev-parse", "HEAD"), "dirty": bool(g("status", "--porcelain", "--untracked-files=no"))}


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def write_manifest(run_dir: Path, profile: Profile, procs: list[dict], extra: dict) -> dict:
    h = cfi_home()
    versions = json.loads((h / "setup_versions.json").read_text()) if (h / "setup_versions.json").exists() else None
    gpu = nvidia_smi("gpu", "name,driver_version,memory.total")
    manifest = {
        "run_id": run_dir.name, "profile": profile.name, "result_label": profile.result_label,
        "target_gpu": profile.target_gpu, "git": git_state(),
        "models": [m.model_dump() for m in profile.models()],
        "engines": {r: e.model_dump(exclude={"model"}) for r, e in profile.engines.items()},
        "app_env": profile.resolved_env(),
        "gpu": gpu[0] if gpu else "none", "machine_type": os.environ.get("LIGHTNING_MACHINE_TYPE", "unknown"),
        "setup_versions": versions, "paddlex_manifest_sha256": _sha(h / "paddlex/paddlex_manifest.json"),
        "processes": [{k: p[k] for k in ("name", "pid", "argv", "health_url")} for p in procs],
        "start_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **extra,
    }
    missing = [k for k in ("run_id", "profile", "result_label", "git", "models", "start_utc") if not manifest.get(k) and
               manifest.get(k) != []]
    if missing:
        raise SessionError(f"manifest incomplete: {missing}")
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


# ------------------------------------------------------------------ up / down

def _save(run_dir: Path, procs: list[dict]) -> None:
    (run_dir / "pids.json").write_text(json.dumps(procs, indent=2) + "\n")


def cleanup_stale(runs_root: Path) -> list[str]:
    """Stop processes left by earlier runs (a crashed script, a lost shell). Only processes whose
    command line still matches what a run recorded are touched."""
    stopped = []
    for pids in sorted(runs_root.glob("*/pids.json")):
        try:
            procs = json.loads(pids.read_text())
        except (OSError, ValueError):
            continue
        for p in reversed(procs):
            if _alive(p["pid"]) and _ours(p):
                stopped.append(f"{pids.parent.name}/{p['name']} (pid {p['pid']}): {stop(p)}")
    return stopped


def _port(url: str) -> int | None:
    from urllib.parse import urlsplit
    return urlsplit(url).port if url else None


def busy_ports(specs: list[LaunchSpec]) -> list[str]:
    import socket
    busy = []
    for spec in specs:
        port = _port(spec.health_url)
        if not port:
            continue
        with socket.socket() as sk:
            sk.settimeout(1)
            if sk.connect_ex(("127.0.0.1", port)) == 0:
                busy.append(f"{spec.name} port {port}")
    return busy


def up(profile_name: str, run_dir: Path, gpu_gib: float | None = None) -> list[dict]:
    run_dir.mkdir(parents=True, exist_ok=True)
    tool_env()
    profile = load_profile(profile_name)
    total = gpu_gib or gpu_total_gib()
    procs: list[dict] = []
    timings: dict[str, float] = {}
    try:
        tele = start_telemetry(run_dir)
        if tele:
            procs.append(tele)
        specs = [launch_spec(e, total) for e in profile.engines.values()]
        specs += [service_spec(n, s, profile, run_dir) for n, s in _service_order(profile)]
        busy = busy_ports(specs)
        if busy:
            raise SessionError("ports already in use before start: " + ", ".join(busy)
                               + ". Run `python -m runner.session cleanup`, or find the owner with `ss -ltnp`.")
        for spec in specs:
            proc = _start(spec, run_dir)
            procs.append(proc)
            _save(run_dir, procs)
            timings[spec.name] = wait_healthy(proc, spec.health_timeout_s)
            print(f"healthy: {spec.name} ({timings[spec.name]}s) {spec.health_url}", flush=True)
        write_manifest(run_dir, profile, procs, {"gpu_total_gib": total, "startup_sec": timings})
    except (SessionError, ProfileError):
        _save(run_dir, procs)
        down(run_dir, quiet=True)
        raise
    return procs


def _service_order(profile: Profile) -> list[tuple[str, Service]]:
    # stubs first (gateway checks nothing at start, but deliveries need the receiver), then OCR app, then gateway
    rank = {"ocr_app": 1, "gateway": 2}
    return sorted(profile.services.items(), key=lambda kv: (rank.get(kv[0], 0), kv[0]))


def gpu_released() -> dict:
    apps = nvidia_smi("compute-apps", "pid")
    used = nvidia_smi("gpu", "memory.used")
    if apps is None or used is None:
        return {"checked": False}
    mib = float(used[0])
    return {"checked": True, "compute_processes": len([a for a in apps if a.strip()]), "mem_used_mib": mib,
            "released": not [a for a in apps if a.strip()] and mib < 500}


def down(run_dir: Path, quiet: bool = False) -> dict:
    path = run_dir / "pids.json"
    procs = json.loads(path.read_text()) if path.exists() else []
    result = {p["name"]: stop(p) for p in reversed(procs)}
    time.sleep(1)
    result["gpu"] = gpu_released()
    result["gpu_peak"] = gpu_peak(run_dir)
    mpath = run_dir / "manifest.json"
    if mpath.exists():
        m = json.loads(mpath.read_text())
        m["end_utc"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        m["shutdown"] = result
        mpath.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
    if not quiet:
        print(json.dumps(result, indent=2))
    return result


def status(run_dir: Path) -> dict:
    procs = json.loads((run_dir / "pids.json").read_text())
    out = {}
    for p in procs:
        state = "running" if _alive(p["pid"]) else "stopped"
        if state == "running" and p["health_url"]:
            try:
                with urllib.request.urlopen(p["health_url"], timeout=5) as r:
                    state = f"healthy ({r.status})"
            except Exception as exc:
                state = f"running, health failing ({type(exc).__name__})"
        out[p["name"]] = state
    print(json.dumps(out, indent=2))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m runner.session")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up")
    u.add_argument("profile")
    u.add_argument("--run-dir", type=Path, required=True)
    u.add_argument("--gpu-gib", type=float)
    for name in ("down", "status"):
        sub.add_parser(name).add_argument("--run-dir", type=Path, required=True)
    sub.add_parser("cleanup", help="stop processes left by earlier runs").add_argument(
        "--runs", type=Path, default=None, help="default: $CFI_HOME/runs")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "up":
            up(args.profile, args.run_dir, args.gpu_gib)
        elif args.cmd == "down":
            res = down(args.run_dir)
            if res["gpu"].get("checked") and not res["gpu"]["released"]:
                return 5
        elif args.cmd == "cleanup":
            for line in cleanup_stale(args.runs or cfi_home() / "runs"):
                print("stopped stale", line)
        else:
            status(args.run_dir)
    except (SessionError, ProfileError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
