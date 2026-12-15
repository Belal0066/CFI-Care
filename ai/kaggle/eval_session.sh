#!/usr/bin/env bash
# GPU evaluation session on a Kaggle notebook (GPU T4 x2, Internet on), native (Kaggle has no docker).
# Serves MedGemma 2 26B-A4B (GGUF, pinned revision) with llama.cpp on both T4s for every arm.
#
# Code arrives as two bundles made on the laptop (nothing needs to be pushed):
#   git archive --format=tar.gz -o baseline.tgz rag-baseline-freeze-2026-12-14 ai/src/ai ai/studio ai/profiles
#   git archive --format=tar.gz -o ragv2.tgz <rag-v2 freeze tag> ai/src/ai ai/studio ai/profiles ai/kaggle
#   python ai/kaggle/kexec.py put baseline.tgz baseline.tgz ; ... put ragv2.tgz ragv2.tgz
# and question files (JSONL) put under /kaggle/working/questions/.
#
# Secrets: HF_TOKEN comes from the Kaggle secret "HF_TOKEN" (UserSecretsClient), read into the
# environment of this process only; it is never echoed or written to a file.
#
#   bash eval_session.sh setup          # code, venv, demo data, Qdrant + index snapshot, embedders,
#                                       # llama.cpp, GGUF, event tables (about 40-60 min)
#   bash eval_session.sh serve          # Qdrant + llama-server; health and tool-call smoke
#   bash eval_session.sh run ARM CONFIG QUESTIONS BLOCKS EXPERIMENT [extra eval.run args]
#        ARM = baseline | ragv2 (which code tree); results go to $WORK/results/<ARM>/
#   bash eval_session.sh stop
#
# Env: QUANT (default Q6_K; Q4_K_M if Q6_K does not fit with the context), CTX (16384),
#      PARALLEL (2 llama.cpp slots), EVAL_CONCURRENCY (2), KAGGLE_WORKING (default /kaggle/working).
set -euo pipefail

WORK="${KAGGLE_WORKING:-/kaggle/working}"
SCRATCH="${SCRATCH:-/tmp/cfi}"
CODE="$WORK/code"
QUANT="${QUANT:-Q6_K}"
CTX="${CTX:-16384}"
PARALLEL="${PARALLEL:-2}"
SERVED="medgemma-2-26b-a4b"
GGUF_REPO="ggml-org/medgemma-2-26B-A4B-it-GGUF"
GGUF_REV="81e8c820099d82ce84cdc907dcc9618f9749e976"
INDEX_REPO="${INDEX_REPO:-Bolaz/cfi-care-mimic-demo-qdrant}"
COLLECTION="mimic_demo_fhir"
EXPECTED_POINTS=927665
TABLES_SHA="143e2275e1677a60e0cc9fb32fa920ad44e052dc37e9a29dfb00bb4d6789341d"
VENV="$SCRATCH/venv"
PY="$VENV/bin/python"
DATA="$WORK/mimic-iv-fhir-demo/2.1.0"
EGRESS="127.0.0.1,localhost,eutils.ncbi.nlm.nih.gov,api.fda.gov,rxnav.nlm.nih.gov"
log() { printf '[eval %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
mkdir -p "$SCRATCH" "$WORK/results" "$WORK/questions"

hf_token() {  # Kaggle secret -> env of this process only
  [[ -n "${HF_TOKEN:-}" ]] && return 0
  HF_TOKEN="$(python3 -c 'from kaggle_secrets import UserSecretsClient as U; print(U().get_secret("HF_TOKEN"))' 2>/dev/null || true)"
  [[ -n "$HF_TOKEN" ]] || { echo "add the Kaggle secret HF_TOKEN (read access, MedGemma 2 terms accepted)" >&2; exit 1; }
  export HF_TOKEN
}

unpack() {
  for arm in baseline ragv2; do
    [[ -f "$WORK/$arm.tgz" ]] || { echo "missing $WORK/$arm.tgz (put it with kexec)" >&2; exit 1; }
    rm -rf "$CODE/$arm" && mkdir -p "$CODE/$arm" && tar -xzf "$WORK/$arm.tgz" -C "$CODE/$arm"
    sha256sum "$WORK/$arm.tgz" | tee "$WORK/results/$arm.bundle.sha256"
  done
}

setup() {
  unpack
  source "$CODE/ragv2/ai/studio/pins.env"
  log "venv (runner lock: ai/src/ai/eval/requirements-eval.lock.txt)"
  python3 -m pip install -q "uv==$UV_VERSION"
  [[ -x "$PY" ]] || python3 -m uv venv -q -p "$PYTHON_VERSION" "$VENV"
  python3 -m uv pip install -q -p "$PY" -r "$CODE/ragv2/ai/src/ai/eval/requirements-eval.lock.txt"
  cmp -s "$CODE/ragv2/ai/src/ai/eval/requirements-eval.lock.txt" "$CODE/baseline/ai/src/ai/eval/requirements-eval.lock.txt" \
    || log "WARNING: the two code trees pin different eval requirements; the venv follows rag-v2's lock"

  if [[ ! -f "$DATA/.verified" ]]; then
    log "MIMIC-IV FHIR demo v2.1.0 (PhysioNet, open access, ODbL)"
    mkdir -p "$DATA"
    (cd "$WORK/mimic-iv-fhir-demo" && wget -q -r -N -c -np -nH --cut-dirs=2 --reject "index.html*" \
       https://physionet.org/files/mimic-iv-fhir-demo/2.1.0/)
    (cd "$DATA" && sha256sum -c --quiet SHA256SUMS.txt) || { echo "demo files do not match SHA256SUMS.txt" >&2; exit 1; }
    touch "$DATA/.verified"
  fi

  if [[ ! -x "$SCRATCH/qdrant/qdrant" ]]; then
    log "Qdrant $QDRANT_VERSION"
    mkdir -p "$SCRATCH/qdrant"
    wget -q -O "$SCRATCH/qdrant/$QDRANT_TGZ" "https://github.com/qdrant/qdrant/releases/download/v$QDRANT_VERSION/$QDRANT_TGZ"
    echo "$QDRANT_SHA256  $SCRATCH/qdrant/$QDRANT_TGZ" | sha256sum -c --quiet
    tar -xzf "$SCRATCH/qdrant/$QDRANT_TGZ" -C "$SCRATCH/qdrant"
  fi

  hf_token
  export HF_HOME="$SCRATCH/hf"
  log "index snapshot, embedders and GGUF ($QUANT) at pinned revisions"
  "$PY" - "$CODE/ragv2" "$GGUF_REPO" "$GGUF_REV" "$QUANT" "$INDEX_REPO" "$SCRATCH" <<'EOF'
import sys, yaml, json
from huggingface_hub import HfApi, hf_hub_download
code, grepo, grev, quant, irepo, scratch = sys.argv[1:7]
api = HfApi()
ggufs = [f for f in api.list_repo_files(grepo, revision=grev) if f.endswith(f"{quant}.gguf")]
assert len(ggufs) == 1, ggufs
g = hf_hub_download(grepo, ggufs[0], revision=grev)
snaps = [f for f in api.list_repo_files(irepo, repo_type="dataset") if f.endswith(".snapshot")]
assert len(snaps) == 1, snaps
s = hf_hub_download(irepo, snaps[0], repo_type="dataset")
r = yaml.safe_load(open(f"{code}/ai/profiles/_shared/retrieval_v1.yaml"))["retrieval"]
for kind in ("dense", "sparse"):
    for f in r[kind + "_source_files"]:
        hf_hub_download(r[kind + "_source_repo"], f, revision=r[kind + "_source_revision"])
json.dump({"gguf": g, "snapshot": s}, open(f"{scratch}/paths.json", "w"))
EOF

  if [[ ! -x "$SCRATCH/llama/llama-server" ]]; then
    drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1 | cut -d. -f1)"
    mkdir -p "$SCRATCH/llama"
    if [[ "$drv" -ge "$MIN_DRIVER_MAJOR" ]]; then
      log "llama.cpp $LLAMA_CPP_BUILD prebuilt CUDA 12.8 (driver $drv)"
      base="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_CPP_BUILD"
      for pair in "$LLAMA_CPP_TGZ:$LLAMA_CPP_SHA256" "$LLAMA_CUDART_TGZ:$LLAMA_CUDART_SHA256"; do
        f="${pair%%:*}"; h="${pair##*:}"
        wget -q -O "$SCRATCH/$f" "$base/$f" && echo "$h  $SCRATCH/$f" | sha256sum -c --quiet
        tar -xzf "$SCRATCH/$f" -C "$SCRATCH/llama" --strip-components=1
      done
    else
      log "llama.cpp $LLAMA_CPP_BUILD from source (driver $drv < $MIN_DRIVER_MAJOR; sm_75)"
      git clone -q --depth 1 --branch "$LLAMA_CPP_BUILD" https://github.com/ggml-org/llama.cpp "$SCRATCH/llama-src"
      cmake -S "$SCRATCH/llama-src" -B "$SCRATCH/llama-src/build" -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=75 \
        -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release > "$SCRATCH/llama-build.log"
      cmake --build "$SCRATCH/llama-src/build" -j"$(nproc)" --target llama-server >> "$SCRATCH/llama-build.log"
      cp "$SCRATCH/llama-src/build/bin/"* "$SCRATCH/llama/"
    fi
    "$SCRATCH/llama/llama-server" --version 2>&1 | tee "$WORK/results/llama_version.txt"
  fi

  log "event tables (rag-v2 code)"
  (cd "$CODE/ragv2/ai/src/ai" && "$PY" -m src.fhirdb.tables "$DATA/fhir" "$SCRATCH/events.sqlite" > "$WORK/results/tables_build.json")
  got="$(sha256sum "$SCRATCH/events.sqlite" | cut -d' ' -f1)"
  [[ "$got" == "$TABLES_SHA" ]] && log "tables match the Studio build" || log "WARNING: tables sha $got differs from the Studio build"
  echo "$got" > "$WORK/results/tables.sha256"
  log "setup done"
}

serve() {
  local paths; paths="$SCRATCH/paths.json"
  local gguf snap
  gguf="$(python3 -c "import json; print(json.load(open('$paths'))['gguf'])")"
  snap="$(python3 -c "import json; print(json.load(open('$paths'))['snapshot'])")"
  if ! curl -sf http://127.0.0.1:6333/readyz > /dev/null; then
    QDRANT__STORAGE__STORAGE_PATH="$SCRATCH/qdrant/storage" QDRANT__SERVICE__HOST=127.0.0.1 \
    QDRANT__TELEMETRY_DISABLED=true nohup "$SCRATCH/qdrant/qdrant" > "$SCRATCH/qdrant.log" 2>&1 &
    echo $! > "$SCRATCH/qdrant.pid"
    until curl -sf http://127.0.0.1:6333/readyz > /dev/null; do sleep 1; done
  fi
  n="$(curl -sf -X POST "http://127.0.0.1:6333/collections/$COLLECTION/points/count" -H 'Content-Type: application/json' \
        -d '{"exact": true}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["result"]["count"])' 2>/dev/null || echo 0)"
  if [[ "$n" != "$EXPECTED_POINTS" ]]; then
    log "restoring the index snapshot"
    curl -sf -X POST "http://127.0.0.1:6333/collections/$COLLECTION/snapshots/upload?priority=snapshot" \
      -F "snapshot=@$snap" > /dev/null
    curl -sf -X PUT "http://127.0.0.1:6333/collections/$COLLECTION/index?wait=true" -H 'Content-Type: application/json' \
      -d '{"field_name":"date_unix","field_schema":"float"}' > /dev/null
    n="$(curl -sf -X POST "http://127.0.0.1:6333/collections/$COLLECTION/points/count" -H 'Content-Type: application/json' \
          -d '{"exact": true}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["result"]["count"])')"
  fi
  [[ "$n" == "$EXPECTED_POINTS" ]] || { echo "index has $n points, expected $EXPECTED_POINTS" >&2; exit 1; }
  log "Qdrant ready, $n points"

  if ! curl -sf http://127.0.0.1:8000/health > /dev/null; then
    LD_LIBRARY_PATH="$SCRATCH/llama:${LD_LIBRARY_PATH:-}" nohup "$SCRATCH/llama/llama-server" -m "$gguf" \
      --alias "$SERVED" --host 127.0.0.1 --port 8000 --jinja -ngl 999 --split-mode layer --tensor-split 1,1 \
      -c "$((CTX * PARALLEL))" --parallel "$PARALLEL" --seed 0 \
      --chat-template-kwargs '{"enable_thinking": false}' > "$SCRATCH/llama.log" 2>&1 &
    echo $! > "$SCRATCH/llama.pid"
    for _ in $(seq 1 600); do curl -sf http://127.0.0.1:8000/health > /dev/null && break; sleep 2; done
  fi
  curl -sf http://127.0.0.1:8000/health > /dev/null || { tail -30 "$SCRATCH/llama.log"; exit 1; }
  if ! (exec 3<>/dev/tcp/127.0.0.1/8002) 2>/dev/null; then
    log "MedMCP (mcps/ is identical to the frozen tag; HTTP cache in replay mode: misses call the public APIs once and are recorded)"
    (cd "$CODE/ragv2/ai/src/ai/mcps" && cp ../src/shared/egress_guard.py ./egress_guard.py 2>/dev/null; \
     MPLBACKEND=Agg EVAL_MODE=1 EVAL_EGRESS_ALLOWLIST="$EGRESS" EVAL_EGRESS_LOG="$WORK/results/egress_violations.jsonl" \
     LLAMACPP_API_BASE=http://127.0.0.1:8000/v1 LLAMACPP_API_KEY=sk-no-key MODEL_NAME="$SERVED" \
     MCP_LLM_TEMPERATURE=0 MCP_LLM_SEED=0 MCP_HTTP_CACHE_DIR="$WORK/mcp_http" MCP_HTTP_CACHE_MODE=replay \
     nohup "$PY" main.py > "$SCRATCH/mcp.log" 2>&1 & echo $! > "$SCRATCH/mcp.pid")
    for _ in $(seq 1 60); do (exec 3<>/dev/tcp/127.0.0.1/8002) 2>/dev/null && break; sleep 2; done
  fi
  nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv | tee "$WORK/results/gpu_memory.csv"
  log "smoke: one plain answer and one tool call"
  "$PY" - <<'EOF'
import json, time
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="none")
t = time.time()
r = c.chat.completions.create(model="medgemma-2-26b-a4b", messages=[{"role": "user", "content": "Name one electrolyte."}],
                              max_tokens=32, temperature=0)
print("plain:", repr(r.choices[0].message.content)[:120], f"{time.time() - t:.1f}s")
tools = [{"type": "function", "function": {"name": "get_values", "description": "Values of a lab for this patient.",
          "parameters": {"type": "object", "properties": {"concepts": {"type": "array", "items": {"type": "string"}},
                         "agg": {"type": "string", "enum": ["latest", "max"]}}, "required": ["agg"], "additionalProperties": False}}}]
r = c.chat.completions.create(model="medgemma-2-26b-a4b", tools=tools, tool_choice="auto", max_tokens=256, temperature=0,
                              messages=[{"role": "user", "content": "What was the patient's latest potassium?"}])
tc = r.choices[0].message.tool_calls or []
print("tool calls:", [(x.function.name, x.function.arguments) for x in tc])
if not tc:
    raise SystemExit("no structured tool call: check --jinja and the Gemma 4 chat template of this llama.cpp build")
json.loads(tc[0].function.arguments)
EOF
  log "serving"
}

run_arm() {
  local arm="$1" cfg="$2" qs="$3" blocks="$4" exp="$5"; shift 5
  local tree="$CODE/$arm/ai/src/ai"
  [[ -d "$tree" ]] || { echo "unknown arm $arm" >&2; exit 1; }
  mkdir -p "$WORK/results/$arm"
  export HF_HOME="$SCRATCH/hf" HF_HUB_OFFLINE=1 FASTEMBED_CACHE_PATH="$SCRATCH/hf/fastembed" \
         QDRANT_HOST=127.0.0.1 QDRANT_PORT=6333 QDRANT_COLLECTION_NAME="$COLLECTION" QDRANT_TIMEOUT=60 \
         LLM_BACKEND=local LLAMACPP_BASE_URL=http://127.0.0.1:8000 LLAMACPP_MODEL="$SERVED" \
         EVAL_DATASET_LICENSE=open EVAL_CONCURRENCY="${EVAL_CONCURRENCY:-2}" LLM_TIMEOUT_S="${LLM_TIMEOUT_S:-300}" \
         MCP_HTTP_CACHE_MODE=replay MCP_HTTP_CACHE_DIR="$WORK/mcp_http" MCP_SERVER_URL=http://127.0.0.1:8002/mcp/sse \
         MPLBACKEND=Agg EVAL_MODE=1 EVAL_EGRESS_ALLOWLIST="$EGRESS" EVAL_EGRESS_LOG="$WORK/results/egress_violations.jsonl" \
         LANGSMITH_TRACING=false EVAL_FHIR_DIR="$DATA/fhir" \
         EVAL_RESULTS_DIR="$WORK/results/$arm" AGENT_V2_DB="$SCRATCH/events.sqlite" PYTHONPATH="$tree" \
         GIT_SHA="$(cut -d' ' -f1 "$WORK/results/$arm.bundle.sha256")"
  eval "$("$PY" - "$tree" <<'EOF'
import sys, yaml
r = yaml.safe_load(open(f"{sys.argv[1]}/../../profiles/_shared/retrieval_v1.yaml"))["retrieval"]
for kind in ("dense", "sparse"):
    print(f'export EMBED_{kind.upper()}_SOURCE_REPO={r[kind + "_source_repo"]}')
    print(f'export EMBED_{kind.upper()}_SOURCE_REVISION={r[kind + "_source_revision"]}')
EOF
)"
  log "run $arm $cfg $exp on $qs ($blocks)"
  (cd "$tree" && "$PY" -m eval.run --config "eval/configs/$cfg" --experiment "$exp" --questions "$qs" \
     --blocks "$blocks" --out-dir "$WORK/results/$arm/runs" "$@") 2>&1 | tee -a "$WORK/results/$arm/$exp.log" | tail -5
}

stop() {
  for p in mcp llama qdrant; do [[ -f "$SCRATCH/$p.pid" ]] && kill "$(cat "$SCRATCH/$p.pid")" 2>/dev/null || true; done
}

case "${1:-}" in
  setup) setup ;;
  serve) serve ;;
  run) shift; run_arm "$@" ;;
  stop) stop ;;
  *) sed -n 2,22p "$0"; exit 2 ;;
esac
