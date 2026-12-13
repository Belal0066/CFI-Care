"""pull_shards.py against a local stand-in for the Kaggle Jupyter /files endpoint."""
from __future__ import annotations

import functools
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

AI = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(AI), str(AI / "src/ai")]
from kaggle import pull_shards  # noqa: E402
from src.ingestion import shards  # noqa: E402


def point(i):
    return {"point_id": f"id{i}", "vector": [float(i), 1.0], "sparse_indices": [i], "sparse_values": [1.0],
            "payload": {"text": f"t{i}"}}


@pytest.fixture
def kaggle(tmp_path):
    root = tmp_path / "server"
    sd = root / "files/shards"
    w = shards.ShardWriter(sd, proc=0, shard_size=2)
    for i in range(4):
        w.add([point(i)])
        if w.full():
            w.close_shard({"progress": {"f": i}})
    (sd / "plan.json").write_text(json.dumps({"groups": [["f"]]}))
    (root / "api").mkdir()
    (root / "api/status").write_text("{}")                    # the session is alive
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield pull_shards.Remote(f"http://127.0.0.1:{srv.server_port}", "t"), root
    srv.shutdown()


def test_copies_verified_shards_and_skips_them_next_time(kaggle, tmp_path):
    remote, root = kaggle
    dest = tmp_path / "copy"
    r = pull_shards.pull_once(remote, dest)
    assert (r["new"], r["have"], r["done"]) == (2, 2, None)
    pts = [p for e in shards.iter_entries(dest) for p in shards.read_shard(dest / e["file"], e["sha256"])]
    assert len(pts) == 4 and shards.resume_state(dest, 0)["next_seq"] == 2
    assert pull_shards.pull_once(remote, dest)["new"] == 0
    (root / "files/rag_index").mkdir()
    (root / "files/rag_index/SHA256SUMS").write_text("x")
    assert pull_shards.pull_once(remote, dest)["done"] == "rag_index/SHA256SUMS"
    assert (dest / "rag_index/SHA256SUMS").exists()


def test_a_corrupt_shard_is_not_recorded(kaggle, tmp_path):
    remote, root = kaggle
    second = sorted((root / "files/shards").glob("shard-*.npz"))[1]
    second.write_bytes(b"broken")
    dest = tmp_path / "copy"
    r = pull_shards.pull_once(remote, dest)
    assert r["have"] == 1
    assert [e["file"] for e in shards.read_index(dest, 0)] == [sorted((root / "files/shards").glob("*.npz"))[0].name]
    assert not list(dest.glob("*.part"))


def test_a_lost_session_is_an_error_not_an_empty_build(kaggle, tmp_path):
    remote, root = kaggle
    (root / "api/status").unlink()
    with pytest.raises(ConnectionError):
        pull_shards.pull_once(remote, tmp_path / "copy")
