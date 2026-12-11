#!/usr/bin/env bash
# LR-S01: print the Studio facts the plan marked UNCONFIRMED. Read-only; ~1 minute.
# Run on the CPU machine, and once more on the GPU machine (driver, NVML, GPU model).
# Writes $CFI_HOME/facts-<machine>.json and prints it.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=pins.env
source "$HERE/pins.env"
mkdir -p "$CFI_HOME"

probe_url() {  # name url -> "ok <code>" / "fail"
  local code
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$2" 2>/dev/null) && echo "ok $code" || echo "fail"
}

gpu_name="none"; driver="none"; cuda_driver="none"; nvml="no"; vram_mib="0"
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
  gpu_name=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)
  driver=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)
  vram_mib=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)
  cuda_driver=$(nvidia-smi | grep -o 'CUDA Version: [0-9.]*' | awk '{print $3}')
  python3 -c "import ctypes; ctypes.CDLL('libnvidia-ml.so.1')" 2>/dev/null && nvml="yes"
fi
driver_ok="unknown"
if [[ "$driver" != "none" ]]; then
  [[ "${driver%%.*}" -ge "$MIN_DRIVER_MAJOR" ]] && driver_ok="yes" || driver_ok="NO (need >= $MIN_DRIVER_MAJOR)"
fi

machine="${LIGHTNING_MACHINE_TYPE:-${LIGHTNING_CLOUD_MACHINE:-unknown}}"
tag=$([[ "$gpu_name" == "none" ]] && echo cpu || echo gpu)
out="$CFI_HOME/facts-$tag.json"

python3 - "$out" <<EOF
import json, os, platform, shutil, subprocess, sys
def cmd(*a):
    try: return subprocess.run(a, capture_output=True, text=True, timeout=20).stdout.strip().splitlines()[0]
    except Exception: return "absent"
du = shutil.disk_usage(os.path.expanduser("~"))
facts = {
  "machine_type": "$machine", "hostname": platform.node(), "os": platform.platform(),
  "python3": platform.python_version(), "conda": cmd("conda", "--version"),
  "nvcc": cmd("nvcc", "--version") if shutil.which("nvcc") else "absent",
  "gpu": "$gpu_name", "vram_mib": "$vram_mib", "driver": "$driver", "driver_cuda": "$cuda_driver",
  "driver_ok_for_pins": "$driver_ok", "nvml": "$nvml",
  "docker": cmd("docker", "--version") if shutil.which("docker") else "absent",
  "home_free_gb": round(du.free / 1e9, 1), "home_total_gb": round(du.total / 1e9, 1),
  "cpu_count": os.cpu_count(),
  "egress": {
    "huggingface": "$(probe_url hf https://huggingface.co/api/models/google/gemma-4-E4B-it)",
    "pypi": "$(probe_url pypi https://pypi.org/simple/vllm/)",
    "paddle_index": "$(probe_url paddle "$PADDLE_INDEX")",
    "github": "$(probe_url gh https://api.github.com/rate_limit)",
    "pubmed": "$(probe_url pubmed 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/einfo.fcgi')",
    "openfda": "$(probe_url openfda 'https://api.fda.gov/drug/label.json?limit=1')",
  },
  "hf_token_set": bool(os.environ.get("HF_TOKEN")),
}
open(sys.argv[1], "w").write(json.dumps(facts, indent=2) + "\n")
print(json.dumps(facts, indent=2))
EOF
