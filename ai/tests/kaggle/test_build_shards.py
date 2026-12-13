"""The Kaggle build script in shard mode, end to end on a tiny fake dataset, without a GPU,
downloads or real embedders: stop at the time limit, resume, finish, load into a fake Qdrant."""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

AI = Path(__file__).resolve().parents[2]

FAKES = r'''
import huggingface_hub
from src.ingestion import service
huggingface_hub.hf_hub_download = lambda *a, **k: None
def embed(cls, texts, batch_size=64, parallel=None):
    return ([[float(len(t)), 1.0, 0.0] for t in texts], [{"indices": [len(t) % 97], "values": [1.0]} for t in texts])
service.IngestionService.embed_batch = classmethod(embed)
service.IngestionService._get_sparse_model = classmethod(lambda cls: object())
'''

WRAPPER = r'''#!/usr/bin/env python3
# Runs the real interpreter with fake embedders loaded first (test only).
import os, runpy, sys
sys.path[:0] = [os.environ["REPO_SRC"], os.environ["FAKES_DIR"]]
import fakes  # noqa
args = sys.argv[1:]
if args[:1] == ["-c"]:
    sys.argv = ["-c"] + args[2:]; exec(compile(args[1], "<c>", "exec"), {"__name__": "__main__"})
elif args[:1] == ["-"]:
    sys.argv = ["-"] + args[1:]; exec(compile(sys.stdin.read(), "<stdin>", "exec"), {"__name__": "__main__"})
else:
    sys.argv = args; runpy.run_path(args[0], run_name="__main__")
'''


def observation(i: int) -> dict:
    return {"resourceType": "Observation", "id": f"o{i}", "status": "final",
            "subject": {"reference": f"Patient/p{i % 4}"}, "effectiveDateTime": f"2180-01-{1 + i % 28:02d}T08:00:00",
            "code": {"coding": [{"system": "http://loinc.org", "code": "2345-7", "display": "Glucose"}]},
            "valueQuantity": {"value": 90 + i, "unit": "mg/dL"}}


@pytest.fixture
def kaggle(tmp_path):
    work = tmp_path / "working"
    fhir = work / "mimic-iv-fhir-demo/2.1.0/fhir"
    fhir.mkdir(parents=True)
    for name, ids in (("MimicObservationLabevents.ndjson.gz", range(0, 30)), ("MimicObservationED.ndjson.gz", range(30, 45))):
        with gzip.open(fhir / name, "wt") as f:
            for i in ids:
                f.write(json.dumps(observation(i)) + "\n")
    (fhir.parent / ".verified").write_text("")
    (fhir.parent / "LICENSE.txt").write_text("ODbL")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "nvidia-smi").write_text("#!/bin/sh\nexit 9\n")          # no GPU here
    (bin_ / "nvidia-smi").chmod(0o755)
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    (fakes / "fakes.py").write_text(FAKES)
    py = tmp_path / "py"
    py.write_text(f"#!{sys.executable}\n" + WRAPPER)
    py.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "KAGGLE_WORKING": str(work), "PYTHON": str(py),
           "SKIP_PIP": "1", "CPU_OK": "1", "LIMIT": "100000", "SHARDS": "1", "SHARD_SIZE": "10", "BATCH_SIZE": "5", "FAKES_DIR": str(fakes),
           "REPO_SRC": str(AI / "src/ai"),
           "QDRANT_DIR": str(tmp_path / "q")}
    return work, env


def build(env, **extra):
    r = subprocess.run(["bash", str(AI / "kaggle/build_rag_index.sh")], env={**env, **extra},
                       capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def test_shard_build_stops_resumes_and_finishes(kaggle, tmp_path):
    work, env = kaggle
    code, log = build(env, STOP_AFTER_H="0")
    assert code == 0, log
    assert (work / "rag_index/PARTIAL").exists() and not (work / "rag_index/SHA256SUMS").exists(), log
    first = json.loads((work / "rag_index/index_manifest.json").read_text())
    assert first["partial"] is True and 0 < first["resources_indexed"] < 45

    # A new Kaggle version: its own empty /kaggle/working, the old shards mounted read-only as input.
    prev = tmp_path / "input/prev-version/shards"
    prev.parent.mkdir(parents=True)
    (work / "shards").rename(prev)
    for f in work.glob("build_progress_*.json"):
        f.unlink()
    code, log = build(env, SHARDS_FROM=str(prev))                 # continues from the copy, finishes
    assert "continuing the shards" in log
    assert code == 0, log
    m = json.loads((work / "rag_index/index_manifest.json").read_text())
    assert m["partial"] is False and m["resources_indexed"] == 45 and m["resources_failed"] == 0, log
    assert not (work / "rag_index/PARTIAL").exists() and (work / "rag_index/SHA256SUMS").exists()
    assert json.loads((work / "shards/plan.json").read_text())["groups"]

    sys.path.insert(0, str(AI / "src/ai"))
    from src.ingestion import shards
    pts = [p for e in shards.iter_entries(work / "shards") for p in shards.read_shard(work / "shards" / e["file"], e["sha256"])]
    assert len({p["point_id"] for p in pts}) == m["shard_points"] == len(pts)
    assert {p["payload"]["patient_id"] for p in pts} == {"p0", "p1", "p2", "p3"}
