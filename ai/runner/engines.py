"""Engine adapters: profile engine -> how to start it (PLAN-LR LR-P03).

An adapter turns one `Engine` from a profile into a `LaunchSpec`: argv, env
and the URL to poll for health. Starting, waiting and stopping processes is
the session runner's job (LR-H01); adapters only build specs, so they can be
tested without a GPU.

Adding an engine (e.g. a new OCR server) = one function here, registered in
ADAPTERS, plus profile entries that use it. Nothing else changes.

Binaries come from the environment so the Studio's venvs can differ from the
laptop: CFI_VLLM_BIN (default "vllm"), CFI_LLAMA_SERVER_BIN ("llama-server"),
CFI_PYTHON (the app venv's python, default "python3").
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .profile import Engine, ProfileError


@dataclass
class LaunchSpec:
    name: str
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    health_url: str = ""
    # Seconds to wait for health before giving up (big models load slowly).
    health_timeout_s: int = 900


def gpu_fraction(engine: Engine, total_gib: Optional[float]) -> float:
    """--gpu-memory-utilization for this GPU."""
    if engine.gpu_memory_utilization is not None:
        return engine.gpu_memory_utilization
    if not total_gib:
        raise ProfileError(f"engine {engine.role}: gpu_memory_gib needs the GPU's total memory to convert")
    fraction = round(engine.gpu_memory_gib / total_gib, 4)
    if not 0 < fraction <= 0.98:
        raise ProfileError(f"engine {engine.role}: {engine.gpu_memory_gib} GiB does not fit a {total_gib} GiB GPU")
    return fraction


def resolve_model_file(repo: str, filename: str, revision: str) -> str:
    """Local path of a downloaded file. Never downloads: a GPU session must
    fail fast on a missing model instead of paying for the download."""
    from huggingface_hub import hf_hub_download

    try:
        return hf_hub_download(repo, filename, revision=revision, local_files_only=True)
    except Exception as exc:
        raise ProfileError(
            f"{repo}@{revision[:8]}/{filename} is not in the local HF cache; "
            f"run scripts/download_models.sh on the CPU machine first ({type(exc).__name__})"
        ) from exc


def _base_env(engine: Engine) -> dict[str, str]:
    # Offline at run time: weights were fetched on the CPU machine.
    return {"HF_HUB_OFFLINE": "1", **engine.env}


def vllm_spec(engine: Engine, total_gib: Optional[float] = None, resolve=resolve_model_file) -> LaunchSpec:
    m = engine.model
    argv = [
        os.getenv("CFI_VLLM_BIN", "vllm"), "serve", m.repo,
        # All three pinned: offline, an unpinned tokenizer/code lookup would ask for "main".
        "--revision", m.revision, "--tokenizer-revision", m.revision, "--code-revision", m.revision,
        "--served-model-name", m.served_name,
        "--host", engine.host,
        "--port", str(engine.port),
        "--max-model-len", str(engine.max_context),
        "--gpu-memory-utilization", str(gpu_fraction(engine, total_gib)),
    ]
    if engine.precision in ("bf16", "fp16"):
        argv += ["--dtype", {"bf16": "bfloat16", "fp16": "float16"}[engine.precision]]
    argv += engine.flags
    return LaunchSpec(engine.role, argv, _base_env(engine), engine.base_url + engine.health_path)


def llamacpp_spec(engine: Engine, total_gib: Optional[float] = None, resolve=resolve_model_file) -> LaunchSpec:
    m = engine.model
    argv = [
        os.getenv("CFI_LLAMA_SERVER_BIN", "llama-server"),
        "-m", resolve(m.repo, engine.model_file, m.revision),
    ]
    if engine.mmproj_file:
        argv += ["--mmproj", resolve(m.repo, engine.mmproj_file, m.revision)]
    argv += [
        "--host", engine.host,
        "--port", str(engine.port),
        "--ctx-size", str(engine.max_context),
        "--n-gpu-layers", str(engine.n_gpu_layers),
        # Clients send served_name and eval/run.py checks the response's model id against
        # it; without an alias llama-server names the model after its file path (RAG-A15).
        "--alias", engine.served_name,
    ]
    argv += engine.flags
    return LaunchSpec(engine.role, argv, _base_env(engine), engine.base_url + engine.health_path, 300)


def stub_spec(engine: Engine, total_gib: Optional[float] = None, resolve=resolve_model_file) -> LaunchSpec:
    """Fixed-response servers for CPU smoke runs (LR-K01, runner/stubs.py)."""
    argv = [os.getenv("CFI_PYTHON", "python3"), "-m", "runner.stubs", engine.stub_kind,
            "--host", engine.host, "--port", str(engine.port)]
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[1]), **engine.env}
    return LaunchSpec(engine.role, argv, env, engine.base_url + engine.health_path, 30)


ADAPTERS: dict[str, Callable[..., LaunchSpec]] = {
    "vllm": vllm_spec,
    "llamacpp": llamacpp_spec,
    "stub": stub_spec,
}


def launch_spec(engine: Engine, total_gib: Optional[float] = None, resolve=resolve_model_file) -> LaunchSpec:
    try:
        adapter = ADAPTERS[engine.engine]
    except KeyError:
        raise ProfileError(f"no adapter for engine {engine.engine!r}") from None
    return adapter(engine, total_gib, resolve)
