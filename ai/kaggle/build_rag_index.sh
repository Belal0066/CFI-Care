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
#      SHARDS=1: checkpoint mode. No Qdrant here: each process writes its points to shard files in
#        $WORK/shards (src/ingestion/shards.py), resumes from its last finished shard, and stops at a
#        shard boundary after STOP_AFTER_H hours (default 11.3, under Kaggle's 12 h), so a "Save &
#        Run All" version always ends cleanly with its shards saved as output. SHARDS_FROM=<dir of a
#        previous version's shards> (e.g. /kaggle/input/<notebook>/shards) continues that build.
#        Done: $OUT/SHA256SUMS; stopped at the time limit: $OUT/PARTIAL (rerun to continue).
#        Load on the Studio: scripts/load_shards.py --shard-dir <copy of shards>.
#        SHARD_SIZE=<points per shard> (default 50000, about 230 MB each); shards close between
#        batches of BATCH_SIZE resources (default 512).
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
SHARDS="${SHARDS:-0}"
SHARD_DIR="$WORK/shards"
if [[ "$SHARDS" == 1 ]]; then INTO="shards"; else INTO="Qdrant"; fi
T_START=$(date +%s)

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
  [[ -x /tmp/cfi-venv/bin/python ]] || "${UV[@]}" venv -q -p "$PYTHON_VERSION" /tmp/cfi-venv
  PY=/tmp/cfi-venv/bin/python
  "${UV[@]}" pip install -q -p "$PY" pyyaml "$(pin fastembed)" "$(pin qdrant-client)" "$(pin fhir-resources)" \
    "$(pin pydantic)" "$(pin pydantic-settings)" "$(pin huggingface-hub)" "$(pin python-dotenv)"
  # FastEmbed pulls the CPU onnxruntime; swap in the GPU build of the same version.
  # 1.30 is a CUDA 13 build; the extras bring its CUDA runtime and cuDNN wheels.
  ort="$(pin onnxruntime | cut -d= -f3)"
  "${UV[@]}" pip uninstall -q -p "$PY" onnxruntime || true
  # Both wheels install into one onnxruntime/ folder, so removing the CPU one also breaks a
  # GPU build left by an earlier run: always reinstall it.
  "${UV[@]}" pip install -q -p "$PY" --reinstall-package onnxruntime-gpu "onnxruntime-gpu[cuda,cudnn]==$ort"
  # Build-time only: appends SPLADE's pooling to its graph (src/ingestion/splade_pooled.py).
  "${UV[@]}" pip install -q -p "$PY" "onnx==1.23.2"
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

if [[ "$SHARDS" != 1 && ! -x "$QDIR/qdrant" ]]; then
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
if [[ "$SHARDS" != 1 ]]; then
QDRANT__STORAGE__STORAGE_PATH="$QDIR/storage" QDRANT__STORAGE__SNAPSHOTS_PATH="$QDIR/snapshots" \
QDRANT__SERVICE__HOST=127.0.0.1 QDRANT__SERVICE__HTTP_PORT=6333 QDRANT__SERVICE__GRPC_PORT=6334 \
QDRANT__TELEMETRY_DISABLED=true nohup "$QDIR/qdrant" > "$QDIR/qdrant.log" 2>&1 &
QPID=$!
trap 'kill $QPID 2>/dev/null || true' EXIT
until curl -sf http://127.0.0.1:6333/readyz > /dev/null; do sleep 1; done
fi

ngpu="$(nvidia-smi -L 2>/dev/null | wc -l || true)"
if [[ "$ngpu" -gt 0 ]]; then
  # One ingest process per GPU (below); the check uses GPU 0. SPLADE pools on the GPU:
  # stock FastEmbed pooled on the CPU and ran at 8 chunks/s on a T4, pooled 33 (2026-12-12).
  export EMBED_CUDA_DEVICES=0 EMBED_SPARSE_POOLED=1
  gpus=($(seq 0 $((ngpu - 1))))
elif [[ "${CPU_OK:-0}" == 1 ]]; then
  ngpu=1; gpus=(""); export EMBED_CUDA_DEVICES=""
else
  echo "no GPU found (set CPU_OK=1 only for a local dry run)" >&2; exit 1
fi
export QDRANT_HOST=127.0.0.1 QDRANT_PORT=6333 PYTHONPATH="$REPO/ai/src/ai"
log "GPUs: ${gpus[*]:-none (CPU dry run)}"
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

# Batch 32: SPLADE's token-by-vocabulary logits still live inside the graph, and batch 64 ran
# out of memory on a 15 GB T4. No --parallel: FastEmbed's workers restart on every call.
INGEST=("$PY" "$REPO/ai/src/ai/scripts/ingest_fhir_ndjson.py" --fhir-dir "$DATA/fhir"
        --embed-batch-size 32 --batch-size "${BATCH_SIZE:-512}")

# ------------------------------------------------------------ 4. benchmark, then build
if [[ -z "${LIMIT:-}" ]]; then
  log "benchmark: 2000 resources on one GPU into scratch $INTO"
  t0=$(date +%s)
  if [[ "$SHARDS" == 1 ]]; then
    rm -rf /tmp/cfi-bench-shards
    "${INGEST[@]}" --limit 2000 --shard-dir /tmp/cfi-bench-shards \
      --progress-file "$WORK/bench_progress.json" --manifest "$WORK/bench_manifest.json" > "$WORK/bench.log" 2>&1
    rm -rf /tmp/cfi-bench-shards
  else
  QDRANT_COLLECTION_NAME=bench_scratch "${INGEST[@]}" --limit 2000 --recreate \
    --progress-file "$WORK/bench_progress.json" --manifest "$WORK/bench_manifest.json" > "$WORK/bench.log" 2>&1
  fi
  t1=$(date +%s)
  [[ "$SHARDS" == 1 ]] || curl -sf -X DELETE http://127.0.0.1:6333/collections/bench_scratch > /dev/null
  hours=$("$PY" -c "print(round(927109 * ($t1 - $t0) / 2000 / 3600 / $ngpu, 1))")
  log "benchmark: 2000 resources in $((t1 - t0)) s on one GPU -> about $hours h for the 927,109 scoped resources on $ngpu"
  echo "{\"bench_resources\": 2000, \"bench_sec\": $((t1 - t0)), \"gpus\": $ngpu, \"projected_hours\": $hours}" > "$OUT/benchmark.json"
  # Shard mode resumes across sessions, so a long projection is not a reason to stop.
  if [[ "${FORCE:-0}" != 1 && "$SHARDS" != 1 ]] && "$PY" -c "import sys; sys.exit(0 if $hours > $MAX_HOURS else 1)"; then
    log "projected $hours h > MAX_HOURS=$MAX_HOURS (one Kaggle session is 12 h); stopping. FORCE=1 to run anyway."
    exit 3
  fi
fi

log "build $COLLECTION (all patients) on ${#gpus[@]} process(es), into $INTO"
if [[ "$SHARDS" == 1 ]]; then
  mkdir -p "$SHARD_DIR"
  if [[ -n "${SHARDS_FROM:-}" ]] && ! compgen -G "$SHARD_DIR/index-p*.jsonl" > /dev/null; then
    log "continuing the shards in $SHARDS_FROM"
    cp -r "$SHARDS_FROM"/. "$SHARD_DIR"/
  fi
else
QDRANT_COLLECTION_NAME="$COLLECTION" "$PY" - <<'PYEOF'
from src.shared.db_clients import qdrant_client
c = qdrant_client.connect(create_if_missing=True)
c.delete_collection(qdrant_client.collection_name)
qdrant_client._ensure_collection()
qdrant_client.ensure_payload_indexes()
PYEOF
fi
# Split the files into one group per process, balanced by compressed size (largest first).
if [[ "$SHARDS" == 1 && -f "$SHARD_DIR/plan.json" ]]; then
  # A resumed build must give every process the same files as before.
  mapfile -t groups < <("$PY" -c "import json,sys; [print(','.join(g)) for g in json.load(open(sys.argv[1]))['groups']]" "$SHARD_DIR/plan.json")
  [[ "${#groups[@]}" == "${#gpus[@]}" ]] || { echo "plan.json has ${#groups[@]} processes, this machine ${#gpus[@]} GPUs" >&2; exit 4; }
else
mapfile -t groups < <("$PY" - "$DATA/fhir" "${#gpus[@]}" <<'PYEOF'
import os, sys
d, n = sys.argv[1], int(sys.argv[2])
files = sorted((f for f in os.listdir(d) if ".ndjson" in f), key=lambda f: -os.path.getsize(os.path.join(d, f)))
groups, sizes = [[] for _ in range(n)], [0] * n
for f in files:
    i = sizes.index(min(sizes))
    groups[i].append(f)
    sizes[i] += os.path.getsize(os.path.join(d, f))
for g in groups:
    print(",".join(g))
PYEOF
)
  if [[ "$SHARDS" == 1 ]]; then
    "$PY" -c "import json,sys; json.dump({'groups': [g.split(',') for g in sys.argv[2:]]}, open(sys.argv[1], 'w'), indent=2)" \
      "$SHARD_DIR/plan.json" "${groups[@]}"
  fi
fi
SHARD_ARGS=()
pids=()
for i in "${!gpus[@]}"; do
  if [[ "$SHARDS" == 1 ]]; then
    stop_s=$(( $("$PY" -c "print(int(float('${STOP_AFTER_H:-11.3}') * 3600))") - ($(date +%s) - T_START) ))
    SHARD_ARGS=(--shard-dir "$SHARD_DIR" --shard-proc "$i" --resume --stop-after-sec "$stop_s"
                --shard-size "${SHARD_SIZE:-50000}")
  fi
  log "process $i (GPU ${gpus[$i]:-cpu}): ${groups[$i]}"
  EMBED_CUDA_DEVICES="${gpus[$i]}" QDRANT_COLLECTION_NAME="$COLLECTION" "${INGEST[@]}" --allow-skips \
    --only-files "${groups[$i]}" ${LIMIT:+--limit "$LIMIT"} \
    --progress-file "$WORK/build_progress_$i.json" --manifest "$WORK/build_manifest_$i.json" "${SHARD_ARGS[@]}" \
    > "$WORK/build_$i.log" 2>&1 &
  pids+=($!)
done
# On TERM the loop also ends its sleep, so no stray child keeps this script's output open.
( trap 'kill $! 2>/dev/null; exit 0' TERM
  while true; do sleep 600 & wait $!
    for i in "${!gpus[@]}"; do
      grep -E "indexed total" "$WORK/build_$i.log" | tail -1 | sed "s/^/[process $i] /"; done; done ) &
progress_pid=$!
status=0
partial=0
for i in "${!pids[@]}"; do
  if wait "${pids[$i]}"; then continue; else s=$?; fi
  if [[ "$SHARDS" == 1 && $s -eq 75 ]]; then
    log "process $i stopped at a shard boundary (time limit); a rerun resumes it"; partial=1
  else
    log "process $i exited $s (see $WORK/build_$i.log)"; status=$s
  fi
done
kill $progress_pid 2>/dev/null || true
[[ $status -eq 0 ]] || exit "$status"

if [[ "$SHARDS" == 1 ]]; then
  # Shard mode output: the shards themselves ($WORK/shards) plus a summed manifest.
  "$PY" - "$OUT/index_manifest.json" "$WORK" "${#gpus[@]}" "$SHARD_DIR" "$partial" <<'PYEOF'
import json, sys
out, work, n, shard_dir, partial = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5] == "1"
parts = [json.load(open(f"{work}/build_manifest_{i}.json")) for i in range(n)]
idx = [json.loads(l) for i in range(n) for l in open(f"{shard_dir}/index-p{i}.jsonl") if l.strip()]
m = {"collection": "mimic_demo_fhir", "mode": "shards", "partial": partial,
     "resources_indexed": sum(p["resources_indexed"] for p in parts),
     "points_written": sum(p["points_written"] for p in parts),
     "resources_failed": sum(p["resources_failed"] for p in parts),
     "failed": [f for p in parts for f in p["failed"]][:1000],
     "skipped_shared_types": sum(p["skipped_shared_types"] for p in parts),
     "shards": len(idx), "shard_points": sum(e["points"] for e in idx),
     "files": sorted(f for p in parts for f in p["files"]), "sparse": all(p["sparse"] for p in parts),
     "limit": parts[0]["limit"], "processes": n}
json.dump(m, open(out, "w"), indent=2)
print(f"{'PARTIAL: ' if partial else ''}{m['shards']} shards, {m['shard_points']} points from {m['resources_indexed']} resources")
PYEOF
  cp "$DATA/LICENSE.txt" "$OUT/LICENSE-ODbL.txt"
  if [[ $partial == 1 ]]; then
    date -u +%FT%TZ > "$OUT/PARTIAL"
    log "stopped at the time limit: shards kept in $SHARD_DIR; run again with SHARDS_FROM=<these shards> to continue"
    exit 0
  fi
  rm -f "$OUT/PARTIAL"
  (cd "$WORK" && sha256sum rag_index/index_manifest.json shards/plan.json shards/index-p*.jsonl > "$OUT/SHA256SUMS")
  log "done: $SHARD_DIR (load on the Studio with scripts/load_shards.py)"; cat "$OUT/SHA256SUMS"
  exit 0
fi

# One snapshot of the whole collection, and one manifest summing the per-process ones.
QDRANT_COLLECTION_NAME="$COLLECTION" "$PY" - "$OUT/index_manifest.json" "$WORK" "${#gpus[@]}" <<'PYEOF'
import json, sys
from src.shared.db_clients import qdrant_client
out, work, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
parts = [json.load(open(f"{work}/build_manifest_{i}.json")) for i in range(n)]
c = qdrant_client.connect(create_if_missing=False)
info = c.get_collection(qdrant_client.collection_name)
snap = c.create_snapshot(collection_name=qdrant_client.collection_name)
m = {
    "collection": qdrant_client.collection_name,
    "points_count": info.points_count,
    "resources_indexed": sum(p["resources_indexed"] for p in parts),
    "points_written": sum(p["points_written"] for p in parts),
    "resources_failed": sum(p["resources_failed"] for p in parts),
    "failed": [f for p in parts for f in p["failed"]][:1000],
    "skipped_shared_types": sum(p["skipped_shared_types"] for p in parts),
    "patients": "all",
    "files": sorted(f for p in parts for f in p["files"]),
    "sparse": all(p["sparse"] for p in parts),
    "limit": parts[0]["limit"],
    "resumed": False,
    "snapshot": snap.name if snap else None,
    "elapsed_sec": max(p["elapsed_sec"] for p in parts),
    "processes": n,
}
json.dump(m, open(out, "w"), indent=2)
print(f"collection {m['points_count']} points from {m['resources_indexed']} resources; failed {m['resources_failed']}")
PYEOF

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
