# Run profiles

A profile says which engines and models a session runs. Switching a model is a
profile edit, never a code change. Loader, schema and rules: `ai/runner/profile.py`.

```bash
cd ai
python -m runner check                         # load every profile
python -m runner show rag_rtx2070              # resolved profile
python -m runner env doc2fhir_max_h100         # export lines for the app processes
python -m runner argv doc2fhir_rtx2070 --gpu-gib 79.65 --no-resolve   # engine commands
python -m runner disk rag_max_h100             # GB to download
```

## Profiles

| Profile | Engines | Purpose |
|---|---|---|
| doc2fhir_max_h100 | vLLM: PaddleOCR-VL-1.5 + gemma-4-31B-it, bf16 | quality ceiling |
| doc2fhir_e4b_bf16 | vLLM: PaddleOCR-VL-1.5 + gemma-4-E4B-it, bf16 | vs rtx2070: quantization |
| doc2fhir_rtx2070 | vLLM OCR (2.8 GiB) + llama.cpp gemma-4-E4B-it Q4_K_M | deployed config |
| rag_max_h100 | vLLM: medgemma-27b-it bf16, text-only | quality ceiling |
| rag_4b_bf16 | vLLM: medgemma-1.5-4b-it bf16 | vs rtx2070: quantization; vs max: size |
| rag_rtx2070 | llama.cpp: medgemma-1.5-4b-it Q6_K + mmproj | deployed config |
| *_smoke_cpu | stub servers | code paths, no GPU |
| *_smoke_small_gpu | real small configs on an L4 | real engines, low cost |

Results from `*_rtx2070` on any other GPU are labelled `rtx2070-config-on-H100`:
same weights, quantization, engine and memory budget, not the same speed.

## Rules the loader enforces

- Every model revision is a 40-hex commit sha (no `main`, no `latest`).
- RAG profiles use `_shared/retrieval_v1.yaml` and cannot override it, so only
  the generator varies. DOC2FHIR profiles share `_shared/doc2fhir_services.yaml`
  (same pipeline settings, e.g. 2048 tokens per extractor request).
- vLLM engines set exactly one of `gpu_memory_utilization` (fraction) or
  `gpu_memory_gib` (absolute, converted for the GPU at hand).
- llama.cpp engines list exactly one model `.gguf` (plus an optional mmproj).
- No two engines or services share a port; every `${...}` reference resolves.

## Adding or swapping a model

1. Same engine (e.g. a newer OCR checkpoint on vLLM): copy a profile, change
   `model.repo`, `model.revision`, `served_name`, `disk_gb`, and the memory
   and context settings from your VRAM math. Run `python -m runner check`.
2. New engine (e.g. an OCR server that is not vLLM or llama.cpp): add one
   adapter function in `ai/runner/engines.py` that returns a `LaunchSpec`,
   register it in `ADAPTERS`, and add `engine: <name>` to the schema's
   `Literal`. The service must speak the API its caller expects (the gateway
   and the graph use OpenAI-compatible `/v1/chat/completions`; the OCR app
   uses PaddleOCR's `vllm-server` backend).
3. Download on the CPU machine (`scripts/download_models.sh <profile>`); GPU
   sessions run with `HF_HUB_OFFLINE=1` and fail fast on a missing file.
