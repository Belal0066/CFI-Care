#!/usr/bin/env bash
# LR-S03: install everything a GPU session needs, on the CPU machine, under $CFI_HOME (~/cfi).
# Idempotent: each step records what it installed and is skipped when the pin is unchanged.
#   app    venv: requirements-eval.lock.txt (gateway, RAG graph, eval, runner)       py3.12, no torch
#   paddle venv: OCR app lock + paddlepaddle-gpu (layout model)                       py3.12
#   paddle-cpu venv: OCR app lock + CPU paddlepaddle, only to pre-fetch the layout model on a
#     CPU machine (paddlepaddle-gpu cannot import without libcuda)                    py3.12
#   serve  venv: vllm (OCR VL model, bf16 extractors/generators)                      py3.12
#   llama.cpp prebuilt CUDA build (GGUF profiles), sha256-checked
# Usage: bash ai/studio/setup_studio.sh [app|paddle|paddle-cpu|serve|llama ...]   (default: all)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
# shellcheck source=pins.env
source "$HERE/pins.env"

APP_LOCK="$REPO/ai/src/ai/eval/requirements-eval.lock.txt"
OCR_LOCK="$REPO/ai/src/DOC2FHIR/OCR/OCRpipelie/requirements.lock.txt"
BIN="$CFI_HOME/bin"
VENVS="$CFI_HOME/venvs"
export UV_PYTHON_INSTALL_DIR="$CFI_HOME/python"
export UV_CACHE_DIR="$CFI_HOME/uv-cache"
export UV_LINK_MODE=copy
mkdir -p "$BIN" "$VENVS" "$CFI_HOME/hf" "$CFI_HOME/paddlex" "$CFI_HOME/runs" "$CFI_HOME/downloads"

steps=("$@"); [[ ${#steps[@]} -eq 0 ]] && steps=(app paddle paddle-cpu serve llama qdrant)
log() { printf '[setup %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
stamp_ok() { [[ -f "$1" && "$(cat "$1")" == "$2" ]]; }

fetch_checked() {  # url dest sha256
  if [[ -f "$2" ]] && echo "$3  $2" | sha256sum -c --status; then return 0; fi
  curl -fL --retry 3 -o "$2.part" "$1"
  echo "$3  $2.part" | sha256sum -c --status || { echo "SHA256 MISMATCH for $1" >&2; rm -f "$2.part"; exit 1; }
  mv "$2.part" "$2"
}

# ---------------------------------------------------------------- uv + python
if ! stamp_ok "$BIN/.uv-version" "$UV_VERSION"; then
  log "uv $UV_VERSION"
  tgz="$CFI_HOME/downloads/uv-$UV_VERSION.tar.gz"
  fetch_checked "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz" "$tgz" "$UV_SHA256"
  tar -xzf "$tgz" -C "$BIN" --strip-components=1
  echo "$UV_VERSION" > "$BIN/.uv-version"
fi
UV="$BIN/uv"
"$UV" python install "$PYTHON_VERSION" >/dev/null

make_venv() {  # name
  [[ -x "$VENVS/$1/bin/python" ]] || "$UV" venv -q -p "$PYTHON_VERSION" "$VENVS/$1"
}
freeze() { "$UV" pip freeze -p "$VENVS/$1/bin/python" > "$VENVS/$1/freeze.txt"; }

for step in "${steps[@]}"; do
  case "$step" in
    app)
      want="$(sha256sum "$APP_LOCK" | cut -c1-64)"
      if ! stamp_ok "$VENVS/app/.cfi-stamp" "$want"; then
        log "app venv from $(basename "$APP_LOCK")"
        make_venv app
        "$UV" pip sync -q -p "$VENVS/app/bin/python" "$APP_LOCK"
        freeze app; echo "$want" > "$VENVS/app/.cfi-stamp"
      fi
      ;;
    paddle)
      want="$(sha256sum "$OCR_LOCK" | cut -c1-64) paddle=$PADDLE_GPU_VERSION"
      if ! stamp_ok "$VENVS/paddle/.cfi-stamp" "$want"; then
        log "paddle venv: OCR lock + paddlepaddle-gpu $PADDLE_GPU_VERSION"
        make_venv paddle
        "$UV" pip sync -q -p "$VENVS/paddle/bin/python" "$OCR_LOCK"
        "$UV" pip install -q -p "$VENVS/paddle/bin/python" "paddlepaddle-gpu==$PADDLE_GPU_VERSION" \
          --index-url "$PADDLE_INDEX" --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match
        freeze paddle; echo "$want" > "$VENVS/paddle/.cfi-stamp"
      fi
      ;;
    paddle-cpu)
      want="$(sha256sum "$OCR_LOCK" | cut -c1-64) paddle=$PADDLE_GPU_VERSION"
      if ! stamp_ok "$VENVS/paddle-cpu/.cfi-stamp" "$want"; then
        log "paddle-cpu venv: OCR lock + paddlepaddle $PADDLE_GPU_VERSION (CPU, for downloads only)"
        make_venv paddle-cpu
        "$UV" pip sync -q -p "$VENVS/paddle-cpu/bin/python" "$OCR_LOCK"
        "$UV" pip install -q -p "$VENVS/paddle-cpu/bin/python" "paddlepaddle==$PADDLE_GPU_VERSION"
        freeze paddle-cpu; echo "$want" > "$VENVS/paddle-cpu/.cfi-stamp"
      fi
      ;;
    serve)
      want="vllm=$VLLM_VERSION"
      if ! stamp_ok "$VENVS/serve/.cfi-stamp" "$want"; then
        log "serve venv: vllm $VLLM_VERSION"
        make_venv serve
        "$UV" pip install -q -p "$VENVS/serve/bin/python" "vllm==$VLLM_VERSION"
        freeze serve; echo "$want" > "$VENVS/serve/.cfi-stamp"
      fi
      ;;
    llama)
      dest="$CFI_HOME/llama.cpp/$LLAMA_CPP_BUILD"
      if ! stamp_ok "$dest/.cfi-stamp" "$LLAMA_CPP_SHA256 cudart-colocated"; then
        log "llama.cpp $LLAMA_CPP_BUILD (prebuilt CUDA)"
        base="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_CPP_BUILD"
        fetch_checked "$base/$LLAMA_CPP_TGZ" "$CFI_HOME/downloads/$LLAMA_CPP_TGZ" "$LLAMA_CPP_SHA256"
        fetch_checked "$base/$LLAMA_CUDART_TGZ" "$CFI_HOME/downloads/$LLAMA_CUDART_TGZ" "$LLAMA_CUDART_SHA256"
        rm -rf "$dest"; mkdir -p "$dest"
        tar -xzf "$CFI_HOME/downloads/$LLAMA_CPP_TGZ" -C "$dest"
        tar -xzf "$CFI_HOME/downloads/$LLAMA_CUDART_TGZ" -C "$dest"
        server="$(find "$dest" -name llama-server -type f | head -1)"
        [[ -n "$server" ]] || { echo "llama-server not found in $LLAMA_CPP_TGZ" >&2; exit 1; }
        # The cudart archive unpacks into its own folder; libggml-cuda.so looks for libcudart and
        # libcublas next to it and otherwise falls back to CPU without an error.
        find "$dest" -path "*cudart-*" -name "lib*.so*" -exec cp -a {} "$(dirname "$server")/" \;
        if ! LD_LIBRARY_PATH="$(dirname "$server")" ldd "$(dirname "$server")/libggml-cuda.so" | grep -q "not found"; then :; else
          echo "libggml-cuda.so still has missing libraries" >&2; exit 1; fi
        ln -sfn "$(dirname "$server")" "$CFI_HOME/llama.cpp/current"
        echo "$LLAMA_CPP_SHA256 cudart-colocated" > "$dest/.cfi-stamp"
      fi
      ;;
    qdrant)
      dest="$CFI_HOME/qdrant/$QDRANT_VERSION"
      if ! stamp_ok "$dest/.cfi-stamp" "$QDRANT_SHA256"; then
        log "qdrant $QDRANT_VERSION"
        fetch_checked "https://github.com/qdrant/qdrant/releases/download/v$QDRANT_VERSION/$QDRANT_TGZ" \
          "$CFI_HOME/downloads/$QDRANT_TGZ" "$QDRANT_SHA256"
        rm -rf "$dest"; mkdir -p "$dest"
        tar -xzf "$CFI_HOME/downloads/$QDRANT_TGZ" -C "$dest"
        "$dest/qdrant" --version | grep -q "$QDRANT_VERSION" || { echo "qdrant --version is not $QDRANT_VERSION" >&2; exit 1; }
        ln -sfn "$dest" "$CFI_HOME/qdrant/current"
        echo "$QDRANT_SHA256" > "$dest/.cfi-stamp"
      fi
      ;;
    *) echo "unknown step: $step" >&2; exit 2 ;;
  esac
done

# ---------------------------------------------------------------- import check + versions
log "import check"
versions="$CFI_HOME/setup_versions.json"
{
  echo "{"
  echo "  \"uv\": \"$("$UV" --version | awk '{print $2}')\","
  if [[ -x "$VENVS/app/bin/python" ]]; then
    PYTHONPATH="$REPO/ai:$REPO/ai/src/DOC2FHIR" "$VENVS/app/bin/python" -c \
      "import fastapi, httpx, jsonschema, langgraph, qdrant_client, runner.profile, gateway.config" \
      && echo "  \"app\": \"ok $("$VENVS/app/bin/python" -V | awk '{print $2}')\","
  fi
  # paddlepaddle-gpu needs libcuda to import: without a GPU, read installed versions instead.
  meta='import importlib.metadata as m, sys; print(" ".join(m.version(d) for d in sys.argv[1:]))'
  if [[ -x "$VENVS/paddle/bin/python" ]]; then
    if nvidia-smi >/dev/null 2>&1; then
      v=$("$VENVS/paddle/bin/python" -c "import paddle, paddleocr; print(paddle.__version__, paddleocr.__version__)")
    else
      v="$("$VENVS/paddle/bin/python" -c "$meta" paddlepaddle-gpu paddleocr) (installed; import needs a GPU machine)"
    fi
    echo "  \"paddle\": \"$v\","
  fi
  if [[ -x "$VENVS/paddle-cpu/bin/python" ]]; then
    v=$("$VENVS/paddle-cpu/bin/python" -c "import paddle, paddleocr; print(paddle.__version__, paddleocr.__version__)")
    echo "  \"paddle_cpu\": \"$v\","
  fi
  if [[ -x "$VENVS/serve/bin/python" ]]; then
    echo "  \"vllm\": \"$("$VENVS/serve/bin/python" -c "$meta" vllm)\","
  fi
  if [[ -L "$CFI_HOME/llama.cpp/current" ]]; then
    # The CUDA build needs libcuda: on a CPU machine only its presence is checked.
    if nvidia-smi >/dev/null 2>&1; then
      lv=$(LD_LIBRARY_PATH="$CFI_HOME/llama.cpp/current:${LD_LIBRARY_PATH:-}" "$CFI_HOME/llama.cpp/current/llama-server" --version 2>&1 | grep -m1 version || true)
    else
      lv="present (version check needs a GPU machine)"
    fi
    echo "  \"llama_cpp\": \"$LLAMA_CPP_BUILD: $lv\","
  fi
  echo "  \"cfi_home\": \"$CFI_HOME\""
  echo "}"
} > "$versions"
cat "$versions"
python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$versions" && log "done"
