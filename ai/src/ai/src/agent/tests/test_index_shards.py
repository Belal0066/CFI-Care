"""Checkpoint shards for long index builds: same points as a direct build, resumable, verified."""
import gzip
import importlib.util
import json
from pathlib import Path

import pytest

from src.ingestion import service, shards
from src.shared.db_clients import qdrant_client

ROOT = Path(__file__).resolve().parents[3]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pt(i, sparse=True):
    return {"point_id": f"Observation/o{i}#0", "vector": [float(i), 0.5, -1.25],
            "sparse_indices": [i, i + 7] if sparse else None, "sparse_values": [0.5, 2.0] if sparse else None,
            "payload": {"patient_id": f"p{i % 3}", "text": f"obs {i} µg/L\nline"}}


def test_round_trip_keeps_every_field_exactly(tmp_path):
    w = shards.ShardWriter(tmp_path, proc=1, shard_size=3)
    w.add([pt(1), pt(2, sparse=False), pt(3)])
    e = w.close_shard({"progress": {"a.ndjson.gz": 9}, "resources": 3})
    assert shards.read_shard(tmp_path / e["file"], e["sha256"]) == [pt(1), pt(2, sparse=False), pt(3)]
    assert shards.resume_state(tmp_path, 1) == {"progress": {"a.ndjson.gz": 9}, "resources": 3, "next_seq": 1}


def test_tampered_shard_is_refused(tmp_path):
    w = shards.ShardWriter(tmp_path)
    w.add([pt(1)])
    e = w.close_shard({})
    raw = bytearray((tmp_path / e["file"]).read_bytes())
    raw[-10] ^= 1
    (tmp_path / e["file"]).write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="sha256"):
        shards.read_shard(tmp_path / e["file"], e["sha256"])


def test_half_written_shard_does_not_count(tmp_path):
    w = shards.ShardWriter(tmp_path)
    w.add([pt(1)])
    w.close_shard({"progress": {"f": 1}})
    (tmp_path / "shard-p0-00001.npz.tmp").write_bytes(b"crash")      # died while writing shard 1
    assert shards.resume_state(tmp_path, 0)["next_seq"] == 1
    assert shards.ShardWriter(tmp_path).seq == 1


# ---------------------------------------------------------------- the ingest script with fakes
def fhir_dir(tmp_path):
    d = tmp_path / "fhir"
    d.mkdir()
    for name, ids in (("A.ndjson.gz", range(0, 7)), ("B.ndjson.gz", range(7, 12))):
        with gzip.open(d / name, "wt") as f:
            for i in ids:
                f.write(json.dumps({"resourceType": "Observation", "id": f"o{i}",
                                    "subject": {"reference": f"Patient/p{i % 3}"}}) + "\n")
            f.write(json.dumps({"resourceType": "Location", "id": "shared"}) + "\n")   # unscoped
    return d


@pytest.fixture
def fake_embedders(monkeypatch):
    def prepare(cls, res, store_raw=True):
        return [{"point_id": f"Observation/{res['id']}#0", "text": res["id"], "payload": {"id": res["id"]}}]

    def embed(cls, texts, batch_size=64, parallel=None):
        return ([[float(len(t)), 1.0] for t in texts], [{"indices": [len(t)], "values": [1.0]} for t in texts])

    monkeypatch.setattr(service.IngestionService, "prepare_fhir_resource", classmethod(prepare))
    monkeypatch.setattr(service.IngestionService, "embed_batch", classmethod(embed))
    monkeypatch.setattr(service.IngestionService, "_get_sparse_model", classmethod(lambda cls: object()))
    monkeypatch.setattr(qdrant_client, "upsert_points",
                        lambda pts: (_ for _ in ()).throw(AssertionError("shard mode must not write to Qdrant")))


def all_points(d):
    return sorted((p for e in shards.iter_entries(d) for p in shards.read_shard(d / e["file"], e["sha256"])),
                  key=lambda p: p["point_id"])


def run(ingest, src, out, *extra):
    return ingest.main(["--fhir-dir", str(src), "--shard-dir", str(out), "--shard-size", "4", "--batch-size", "2",
                        "--progress-file", str(out.parent / f"{out.name}.progress.json"),
                        "--manifest", str(out.parent / f"{out.name}.manifest.json"), *extra])


def test_stop_and_resume_gives_the_same_points_as_one_run(tmp_path, fake_embedders):
    ingest = load_script("ingest_fhir_ndjson")
    src = fhir_dir(tmp_path)
    assert run(ingest, src, tmp_path / "full") == 0
    full = all_points(tmp_path / "full")
    assert len(full) == 12

    assert run(ingest, src, tmp_path / "cut", "--stop-after-sec", "0") == ingest.PARTIAL_EXIT
    first = all_points(tmp_path / "cut")
    assert 0 < len(first) < 12
    assert json.loads((tmp_path / "cut.manifest.json").read_text())["partial"] is True
    for _ in range(10):                                   # keep resuming, one shard per run
        if run(ingest, src, tmp_path / "cut", "--resume", "--stop-after-sec", "0") == 0:
            break
    assert all_points(tmp_path / "cut") == full
    m = json.loads((tmp_path / "cut.manifest.json").read_text())
    assert m["resources_indexed"] == 12 and m["skipped_shared_types"] == 2 and m["partial"] is False


def test_loader_verifies_and_resumes(tmp_path, fake_embedders, monkeypatch):
    ingest, loader = load_script("ingest_fhir_ndjson"), load_script("load_shards")
    src = fhir_dir(tmp_path)
    run(ingest, src, tmp_path / "s")
    store = {}

    class FakeClient:
        def delete_collection(self, name): store.clear()
        def get_collection(self, name): return type("I", (), {"points_count": len(store)})()

    monkeypatch.setattr(qdrant_client, "connect", lambda create_if_missing=False: FakeClient())
    monkeypatch.setattr(qdrant_client, "_ensure_collection", lambda: None)
    monkeypatch.setattr(qdrant_client, "ensure_payload_indexes", lambda: None)
    monkeypatch.setattr(qdrant_client, "upsert_points", lambda pts: store.update({p["point_id"]: p for p in pts}))
    assert loader.main(["--shard-dir", str(tmp_path / "s"), "--recreate"]) == 0
    assert len(store) == 12 and store["Observation/o3#0"]["sparse_indices"] == [2]
    store.clear()                                          # rerun: everything recorded as loaded
    assert loader.main(["--shard-dir", str(tmp_path / "s")]) == 3   # count check catches the empty store
