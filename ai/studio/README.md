# Studio kit (Lightning AI, no Docker)

Everything lives under `~/cfi` (`CFI_HOME`): Lightning keeps the home folder across machine
switches but not `~/.cache` or `~/.local`. Versions are pinned in `pins.env`.

## On the CPU machine (cheap; do all downloads here)

```bash
git clone -b ai-eval-v1 <repo> ~/CFI-Care && cd ~/CFI-Care
bash ai/studio/facts.sh                          # LR-S01: python, disk, egress, HF_TOKEN -> ~/cfi/facts-cpu.json
bash ai/studio/setup_studio.sh                   # LR-S03: uv, 3 venvs, llama.cpp b13146 (sha256-checked); idempotent
bash ai/studio/download_models.sh doc2fhir_smoke_small_gpu --dry-run   # access + disk check only
bash ai/studio/download_models.sh doc2fhir_smoke_small_gpu             # LR-S04: pinned, sha256-checked, + PaddleX layout model
~/cfi/venvs/app/bin/python ai/eval-data/fetch_corpus_files.py dev       # corpus images/PDFs, sha256-checked
```

## On the GPU machine

Two caps, either one ends GPU time: the laptop's `gpu_guard.sh` (it does the switch) and
`self_cap.sh` inside the Studio (switches itself back at boot time + cap).

```bash
# laptop
bash ai/studio/gpu_guard.sh --name <studio> --machine L4 --minutes 45 --usd 3 --price-per-hour <price>
# Studio, once it is up on the GPU
bash ai/studio/self_cap.sh --minutes 45 --usd 3 --price-per-hour <price>   # prints SESSION_TIMEOUT_S
bash ai/studio/facts.sh                          # driver >= 570 for the CUDA 12.8 builds, NVML, GPU model
SESSION_TIMEOUT_S=<printed> GPU_PRICE_PER_HOUR=<price> bash ai/studio/smoke_doc2fhir.sh doc2fhir_smoke_small_gpu 5
```

`smoke_doc2fhir.sh` starts the profile (`python -m runner.session up`), sends N dev reports through
the gateway (`eval-data/run_doc2fhir.py`, resumable), scores them, and on any exit (done, error,
Ctrl-C, timeout) stops every process and checks the GPU is released. Run folder:
`~/cfi/runs/<run_id>/` with `manifest.json`, `gpu.csv` (500 ms), `logs/<process>.log`,
`doc2fhir_dev.jsonl`, `scores.json`, `summary.json` (seconds per page, stage p50, peak VRAM, cost).

Session control by hand: `python -m runner.session up|status|down --run-dir DIR`.
A process that fails its health check is named with its port, URL and last 30 log lines.

## Health contract (LR-H02)

| Process | Health URL | Timeout |
|---|---|---|
| vLLM (OCR, bf16 models) | `/health` | 900 s |
| llama.cpp | `/health` | 300 s |
| OCR app | `/status` | 300 s |
| gateway | `/v1/health` | 120 s |
| stubs | `/health` | 30 s |

Engines start one at a time (two vLLM servers starting together misjudge free memory).

## Laptop checks (no model, no GPU)
`ai/tests/runner/test_session.py` runs the real gateway with stub OCR, stub extractor and the
delivery stub, sends one dev item, and requires a valid R5 bundle with Observations.
