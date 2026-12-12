#!/usr/bin/env bash
# Build the clinical RAG index (mimic_demo_fhir) on a Kaggle GPU notebook (T4 x2).
#
# Why Kaggle: embedding the 927k scoped resources of the MIMIC-IV FHIR demo with the pinned
# BGE + SPLADE models runs at ~0.45 resources/s on the 4-CPU Studio (measured 2026-12-12,
# about 24 days). Kaggle gives 30 free GPU hours a week.
#
# Use: a Kaggle notebook with GPU T4 x2 and Internet on; one cell:
#     !git clone https://github.com/Belal0066/CFI-Care.git && cd CFI-Care && \
#      git checkout <commit> && bash ai/kaggle/build_rag_index.sh
# Run it with "Save Version -> Save & Run All" so the 12 h batch session keeps /kaggle/working.
#
# Output (/kaggle/working/rag_index): the Qdrant 1.7.0 snapshot of mimic_demo_fhir,
# index_manifest.json, versions.json, SHA256SUMS. Restore on the Studio with Qdrant 1.7.0.
#
# Data licence: the MIMIC-IV Clinical Database Demo on FHIR v2.1.0 is ODbL 1.0. A published
# index is a derived database: keep it under ODbL, credit PhysioNet and the dataset authors.
#
# Env: FORCE=1 builds even if the benchmark projects more than MAX_HOURS (default 11);
#      LIMIT=N indexes only N resources (a dry run of the whole path).
#      Local CPU dry run (no GPU, no pip): PYTHON=<venv python> SKIP_PIP=1 CPU_OK=1 LIMIT=50
#      KAGGLE_WORKING=<scratch dir> bash ai/kaggle/build_rag_index.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
WORK="${KAGGLE_WORKING:-/kaggle/working}"
OUT="$WORK/rag_index"
DATA="$WORK/mimic-iv-fhir-demo/2.1.0"
# Qdrant storage (about 8 GB at 927k points) on the large scratch disk; only the snapshot
# goes to /kaggle/working (20 GB), which is what Kaggle keeps as output.
QDIR="${QDRANT_DIR:-/tmp/cfi-qdrant}"
MAX_HOURS="${MAX_HOURS:-11}"
COLLECTION="mimic_demo_fhir"
PY="${PYTHON:-python3}"
log() { printf '[build %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# shellcheck source=../studio/pins.env
source "$REPO/ai/studio/pins.env"
mkdir -p "$OUT" "$QDIR"

# ------------------------------------------------------------ 1. pinned packages
log "packages (versions from ai/src/ai/eval/requirements-eval.lock.txt)"
lock="$REPO/ai/src/ai/eval/requirements-eval.lock.txt"
pin() { grep -iE "^$1==" "$lock" | head -1; }
if [[ "${SKIP_PIP:-0}" != 1 ]]; then
  # Kaggle's Python is 3.13, which qdrant-client 1.7.0 does not support: build in a pinned
  # uv venv on the Studio's Python (pins.env) instead.
  "$PY" -m pip install -q "uv==$UV_VERSION"
  UV=("$PY" -m uv)
  "${UV[@]}" venv -q -p "$PYTHON_VERSION" /tmp/cfi-venv
  PY=/tmp/cfi-venv/bin/python
  "${UV[@]}" pip install -q -p "$PY" pyyaml "$(pin fastembed)" "$(pin qdrant-client)" "$(pin fhir-resources)" \
    "$(pin pydantic)" "$(pin pydantic-settings)" "$(pin huggingface-hub)" "$(pin python-dotenv)"
  # FastEmbed pulls the CPU onnxruntime; swap in the GPU build of the same version.
  # 1.30 is a CUDA 13 build; the extras bring its CUDA runtime and cuDNN wheels.
  ort="$(pin onnxruntime | cut -d= -f3)"
  "${UV[@]}" pip uninstall -q -p "$PY" onnxruntime || true
  "${UV[@]}" pip install -q -p "$PY" "onnxruntime-gpu[cuda,cudnn]==$ort"
fi

# ------------------------------------------------------------ 2. data, Qdrant, embedders
if [[ ! -f "$DATA/.verified" ]]; then
  log "MIMIC-IV FHIR demo v2.1.0 (PhysioNet, open access)"
  mkdir -p "$DATA"
  (cd "$WORK/mimic-iv-fhir-demo" && wget -q -r -N -c -np -nH --cut-dirs=2 --reject "index.html*" \
     https://physionet.org/files/mimic-iv-fhir-demo/2.1.0/)
  (cd "$DATA" && sha256sum -c --quiet SHA256SUMS.txt) || { echo "demo files do not match SHA256SUMS.txt" >&2; exit 1; }
  touch "$DATA/.verified"
fi

if [[ ! -x "$QDIR/qdrant" ]]; then
  log "Qdrant $QDRANT_VERSION"
  wget -q -O "$QDIR/$QDRANT_TGZ" "https://github.com/qdrant/qdrant/releases/download/v$QDRANT_VERSION/$QDRANT_TGZ"
  echo "$QDRANT_SHA256  $QDIR/$QDRANT_TGZ" | sha256sum -c --quiet
  tar -xzf "$QDIR/$QDRANT_TGZ" -C "$QDIR"
fi

export HF_HOME="$WORK/hf"
eval "$("$PY" - "$REPO" <<'EOF'
import sys, yaml
r = yaml.safe_load(open(f"{sys.argv[1]}/ai/profiles/_shared/retrieval_v1.yaml"))["retrieval"]
for kind in ("dense", "sparse"):
    print(f'export EMBED_{kind.upper()}_SOURCE_REPO={r[kind + "_source_repo"]}')
    print(f'export EMBED_{kind.upper()}_SOURCE_REVISION={r[kind + "_source_revision"]}')
    print(f'{kind.upper()}_FILES="{" ".join(r[kind + "_source_files"])}"')
EOF
)"
log "embedders at their pinned revisions"
"$PY" - <<EOF
from huggingface_hub import hf_hub_download
for repo, rev, files in (("$EMBED_DENSE_SOURCE_REPO", "$EMBED_DENSE_SOURCE_REVISION", "$DENSE_FILES"),
                         ("$EMBED_SPARSE_SOURCE_REPO", "$EMBED_SPARSE_SOURCE_REVISION", "$SPARSE_FILES")):
    for f in files.split():
        hf_hub_download(repo, f, revision=rev)
EOF
export HF_HUB_OFFLINE=1

# ------------------------------------------------------------ 3. Qdrant + GPU check
QDRANT__STORAGE__STORAGE_PATH="$QDIR/storage" QDRANT__STORAGE__SNAPSHOTS_PATH="$QDIR/snapshots" \
QDRANT__SERVICE__HOST=127.0.0.1 QDRANT__SERVICE__HTTP_PORT=6333 QDRANT__SERVICE__GRPC_PORT=6334 \
QDRANT__TELEMETRY_DISABLED=true nohup "$QDIR/qdrant" > "$QDIR/qdrant.log" 2>&1 &
QPID=$!
trap 'kill $QPID 2>/dev/null || true' EXIT
until curl -sf http://127.0.0.1:6333/readyz > /dev/null; do sleep 1; done

ngpu="$(nvidia-smi -L 2>/dev/null | wc -l || true)"
if [[ "$ngpu" -gt 0 ]]; then
  export EMBED_CUDA_DEVICES="$(seq -s, 0 $((ngpu - 1)))"
elif [[ "${CPU_OK:-0}" == 1 ]]; then
  ngpu=1; export EMBED_CUDA_DEVICES=""
else
  echo "no GPU found (set CPU_OK=1 only for a local dry run)" >&2; exit 1
fi
export QDRANT_HOST=127.0.0.1 QDRANT_PORT=6333 PYTHONPATH="$REPO/ai/src/ai"
log "GPUs: ${EMBED_CUDA_DEVICES:-none (CPU dry run)}"
[[ -n "$EMBED_CUDA_DEVICES" ]] && "$PY" - <<'EOF'
import onnxruntime as ort
from src.ingestion.service import IngestionService as S
assert "CUDAExecutionProvider" in ort.get_available_providers(), ort.get_available_providers()
S.embed_batch(["hemoglobin a1c 5.7 %"], batch_size=1)
for name, m in (("dense", S._get_embedding_model()), ("sparse", S._get_sparse_model())):
    sess = getattr(getattr(m, "model", None), "model", None)
    used = sess.get_providers() if sess is not None else "unknown"
    print(name, "providers:", used)
    if sess is not None and "CUDAExecutionProvider" not in used:
        raise SystemExit(f"{name} embedder is not on the GPU")
EOF

INGEST=("$PY" "$REPO/ai/src/ai/scripts/ingest_fhir_ndjson.py" --fhir-dir "$DATA/fhir"
        --parallel "$ngpu" --embed-batch-size 32 --batch-size 512)

# ------------------------------------------------------------ 4. benchmark, then build
if [[ -z "${LIMIT:-}" ]]; then
  log "benchmark: 2000 resources into a scratch collection"
  t0=$(date +%s)
  QDRANT_COLLECTION_NAME=bench_scratch "${INGEST[@]}" --limit 2000 --recreate \
    --progress-file "$WORK/bench_progress.json" --manifest "$WORK/bench_manifest.json" > "$WORK/bench.log" 2>&1
  t1=$(date +%s)
  curl -sf -X DELETE http://127.0.0.1:6333/collections/bench_scratch > /dev/null
  hours=$("$PY" -c "print(round(927109 * ($t1 - $t0) / 2000 / 3600, 1))")
  log "benchmark: 2000 resources in $((t1 - t0)) s -> about $hours h for the 927,109 scoped resources"
  echo "{\"bench_resources\": 2000, \"bench_sec\": $((t1 - t0)), \"projected_hours\": $hours}" > "$OUT/benchmark.json"
  if [[ "${FORCE:-0}" != 1 ]] && "$PY" -c "import sys; sys.exit(0 if $hours > $MAX_HOURS else 1)"; then
    log "projected $hours h > MAX_HOURS=$MAX_HOURS (one Kaggle session is 12 h); stopping. FORCE=1 to run anyway."
    exit 3
  fi
fi

log "build $COLLECTION (all patients)"
QDRANT_COLLECTION_NAME="$COLLECTION" "${INGEST[@]}" --recreate --snapshot --allow-skips ${LIMIT:+--limit "$LIMIT"} \
  --progress-file "$WORK/build_progress.json" --manifest "$OUT/index_manifest.json" 2>&1 | tee "$WORK/build.log" \
  | grep --line-buffered -E "indexed total|Done:|ERROR|Snapshot" || true
status=${PIPESTATUS[0]}
[[ $status -eq 0 ]] || { log "ingest exited $status (see $WORK/build.log)"; exit "$status"; }

# ------------------------------------------------------------ 5. outputs
snap="$(ls -t "$QDIR/snapshots/$COLLECTION"/*.snapshot | head -1)"
cp "$snap" "$OUT/"
log "snapshot $(du -h "$OUT/$(basename "$snap")" | cut -f1)"
"$PY" - "$OUT/versions.json" "$(git -C "$REPO" rev-parse HEAD)" <<'EOF'
import json, sys, importlib.metadata as md, subprocess
pk = ["fastembed", "onnxruntime-gpu", "onnxruntime", "qdrant-client", "fhir.resources", "huggingface-hub", "pydantic"]
v = {}
for p in pk:
    try:
        v[p] = md.version(p)
    except md.PackageNotFoundError:
        pass
v["git_commit"] = sys.argv[2]
try:
    v["gpu"] = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                              capture_output=True, text=True).stdout.split("\n")[:-1]
except FileNotFoundError:
    v["gpu"] = []
json.dump(v, open(sys.argv[1], "w"), indent=2)
EOF
(cd "$OUT" && sha256sum ./*.snapshot index_manifest.json versions.json > SHA256SUMS)
cp "$DATA/LICENSE.txt" "$OUT/LICENSE-ODbL.txt"
failed=$("$PY" -c "import json; print(json.load(open('$OUT/index_manifest.json'))['resources_failed'])")
[[ "$failed" == 0 ]] || log "WARNING: $failed resources could not be indexed; they are listed in index_manifest.json"
log "done: $OUT"; cat "$OUT/SHA256SUMS"
