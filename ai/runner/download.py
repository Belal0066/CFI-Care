"""LR-S04: fetch a profile's models on the CPU machine; GPU sessions then run offline.

  python -m runner.download <profile> [--dry-run] [--delete]

Order: gated-access probe (HF_TOKEN + licence) for every model first, then a disk check
(refuses if free space < what is still missing + 2 GB), then pinned downloads, then sha256
checks for listed files. Profiles with a real OCR app also pre-fetch the PaddleX layout
model into $CFI_HOME/paddlex and record its file hashes (it has no HF revision pin).
--delete removes the profile's weights afterwards (user decision: H100-only weights are
deleted after their run). Second runs download nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from runner.profile import ModelRef, Profile, ProfileError, load_profile

CFI_HOME = Path(os.environ.get("CFI_HOME", Path.home() / "cfi"))
# Whole-snapshot models: weights + configs + tokenizer + processor code; nothing else.
SNAPSHOT_PATTERNS = ["*.safetensors", "*.json", "*.jinja", "*.model", "*.py", "*.txt", "*.yml", "*.yaml",
                     "tokenizer*"]
SNAPSHOT_IGNORE = ["original/*", "*.gguf", "*.pth", "*.bin", ".eval_results/*"]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def probe_access(models: list[ModelRef], api) -> list[str]:
    """Problems that would stop a download, found before any byte is fetched."""
    problems = []
    token = os.environ.get("HF_TOKEN")
    for m in models:
        if m.gated and not token:
            problems.append(f"{m.repo}: gated, and HF_TOKEN is not set")
            continue
        try:
            api.auth_check(m.repo, token=token) if m.gated else api.model_info(m.repo, revision=m.revision)
        except Exception as exc:  # GatedRepoError, RepositoryNotFoundError, RevisionNotFoundError...
            problems.append(f"{m.repo}@{m.revision[:8]}: {type(exc).__name__}: "
                            f"{'accept the licence on the model page with this account' if m.gated else exc}")
    return problems


def is_local(m: ModelRef) -> bool:
    from huggingface_hub import snapshot_download

    try:
        snapshot_download(m.repo, revision=m.revision, local_files_only=True,
                          allow_patterns=m.files or SNAPSHOT_PATTERNS, ignore_patterns=None if m.files else SNAPSHOT_IGNORE)
        return True
    except Exception:
        return False


def fetch(m: ModelRef) -> Path:
    from huggingface_hub import snapshot_download

    path = Path(snapshot_download(m.repo, revision=m.revision, allow_patterns=m.files or SNAPSHOT_PATTERNS,
                                  ignore_patterns=None if m.files else SNAPSHOT_IGNORE))
    for name, want in m.sha256.items():
        got = _sha256(path / name)
        if got != want:
            raise ProfileError(f"{m.repo}/{name}: sha256 {got[:12]} != pinned {want[:12]}")
    return path


def prefetch_paddlex(profile: Profile) -> dict | None:
    """Download the OCR app's local models (layout) by building its pipeline on CPU."""
    if "ocr_app" not in profile.services or "ocr_app" in profile.stub_services:
        return None
    # The CPU venv: paddlepaddle-gpu cannot even import on a machine without libcuda.
    py = CFI_HOME / "venvs/paddle-cpu/bin/python"
    if not py.exists():
        raise ProfileError(f"{py} missing: run ai/studio/setup_studio.sh paddle-cpu first")
    cache = CFI_HOME / "paddlex"
    env = {**os.environ, "PADDLE_PDX_CACHE_HOME": str(cache), "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True"}
    version = profile.app_env.get("OCR_PIPELINE_VERSION", "v1.5")
    code = (f"from paddleocr import PaddleOCRVL; PaddleOCRVL(pipeline_version='{version}', vl_rec_backend='vllm-server', "
            "vl_rec_server_url='http://127.0.0.1:9/v1', device='cpu'); print('paddlex models ready')")
    subprocess.run([str(py), "-c", code], env=env, check=True)
    files = sorted(p for p in cache.rglob("*") if p.is_file() and p.stat().st_size > 1_000_000)
    record = {str(p.relative_to(cache)): _sha256(p) for p in files}
    (cache / "paddlex_manifest.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return record


def delete(m: ModelRef) -> float:
    from huggingface_hub import scan_cache_dir

    freed = 0.0
    for repo in scan_cache_dir().repos:
        if repo.repo_id == m.repo:
            strategy = scan_cache_dir().delete_revisions(*(r.commit_hash for r in repo.revisions))
            freed += strategy.expected_freed_size / 1e9
            strategy.execute()
    return freed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m runner.download")
    ap.add_argument("profile")
    ap.add_argument("--dry-run", action="store_true", help="probe access and disk only")
    ap.add_argument("--delete", action="store_true", help="remove this profile's weights from HF_HOME")
    args = ap.parse_args(argv)
    from huggingface_hub import HfApi

    profile = load_profile(args.profile)
    models = profile.models()
    if args.delete:
        for m in models:
            print(f"deleted {m.repo}: {delete(m):.2f} GB freed")
        return 0

    print(f"profile {profile.name}: {len(models)} model(s), {profile.disk_gb():.1f} GB declared; HF_HOME={os.environ.get('HF_HOME', '~/.cache/huggingface')}")
    problems = probe_access(models, HfApi())
    if problems:
        print("cannot download:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 3
    missing = [m for m in models if not is_local(m)]
    need = sum(m.disk_gb for m in missing)
    hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface"))
    hf_home.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(hf_home).free / 1e9
    print(f"missing: {[m.repo for m in missing] or 'none'}; need {need:.1f} GB, free {free:.1f} GB")
    if need + 2 > free:
        print(f"refusing: need {need:.1f} GB + 2 GB margin, only {free:.1f} GB free", file=sys.stderr)
        return 4
    if args.dry_run:
        return 0
    for m in models:
        print(f"{'fetch' if m in missing else 'check'} {m.repo}@{m.revision[:8]} {m.files or '(snapshot)'}", flush=True)
        fetch(m)
    pdx = prefetch_paddlex(profile)
    if pdx is not None:
        print(f"paddlex: {len(pdx)} model file(s) recorded in {CFI_HOME / 'paddlex/paddlex_manifest.json'}")
    used = shutil.disk_usage(hf_home).free / 1e9
    print(f"done; free now {used:.1f} GB (used {free - used:.1f} GB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
