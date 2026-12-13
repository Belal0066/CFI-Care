"""Checkpoint shards for long index builds (Kaggle), loaded into Qdrant later (Studio CPU).

A shard holds exactly what qdrant_client.upsert_points receives for ~shard_size points:
point_id, the dense vector (float32, unchanged), the sparse vector and the payload. So an index
loaded from shards is the same as one written directly.

Layout of a shard directory (one series per ingest process, proc = 0, 1, ...):
    shard-p{proc}-{seq:05d}.npz   ids, dense, sp_offsets, sp_indices, sp_values, payload (gzip JSON lines)
    index-p{proc}.jsonl           one line per finished shard: file, points, sha256, and the build
                                  state at that moment (per-file read position, running totals)
A shard counts only once its index line is written (after the file is renamed into place), so a
crash mid-shard loses at most that shard, and a rerun rewrites it from the recorded position.
No pickle anywhere: np.load(..., allow_pickle=False).
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import numpy as np


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_index(shard_dir: Path, proc: int) -> List[Dict[str, Any]]:
    path = Path(shard_dir) / f"index-p{proc}.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))   # a torn last line would raise: better than a silent skip
    return out


def resume_state(shard_dir: Path, proc: int) -> Dict[str, Any]:
    """Build state after the last finished shard of this process (empty dict if none)."""
    idx = read_index(shard_dir, proc)
    return dict(idx[-1]["state"], next_seq=len(idx)) if idx else {"next_seq": 0}


class ShardWriter:
    def __init__(self, shard_dir: Path, proc: int = 0, shard_size: int = 50_000):
        self.dir = Path(shard_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.proc, self.size = proc, shard_size
        self.seq = resume_state(self.dir, proc)["next_seq"]
        self.buf: List[Dict[str, Any]] = []

    def add(self, points: List[Dict[str, Any]]) -> None:
        self.buf.extend(points)

    def full(self) -> bool:
        return len(self.buf) >= self.size

    def close_shard(self, state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Write the buffered points as one shard and record `state` (call at a batch boundary,
        when `state` describes exactly what has been read). Returns the index entry."""
        if not self.buf:
            return None
        name = f"shard-p{self.proc}-{self.seq:05d}.npz"
        tmp, final = self.dir / (name + ".tmp"), self.dir / name
        pts = self.buf
        dense = np.asarray([p["vector"] for p in pts], dtype=np.float32)
        offs, idxs, vals = [0], [], []
        for p in pts:
            si, sv = p.get("sparse_indices") or [], p.get("sparse_values") or []
            idxs.extend(si)
            vals.extend(sv)
            offs.append(offs[-1] + len(si))
        has_sparse = np.asarray([p.get("sparse_indices") is not None for p in pts], dtype=bool)
        payload = gzip.compress("\n".join(json.dumps(p.get("payload"), ensure_ascii=False, sort_keys=True)
                                          for p in pts).encode(), mtime=0)
        with open(tmp, "wb") as f:
            np.savez(f, ids=np.asarray([p["point_id"] for p in pts]), dense=dense,
                     sp_offsets=np.asarray(offs, dtype=np.int64), sp_indices=np.asarray(idxs, dtype=np.int32),
                     sp_values=np.asarray(vals, dtype=np.float32), has_sparse=has_sparse,
                     payload=np.frombuffer(payload, dtype=np.uint8))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
        entry = {"file": name, "points": len(pts), "sha256": _sha256(final), "state": state}
        with open(self.dir / f"index-p{self.proc}.jsonl", "a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.seq += 1
        self.buf = []
        return entry


def read_shard(path: Path, sha256: Optional[str] = None) -> List[Dict[str, Any]]:
    """Points of one shard, in the upsert_points format. Checks the hash when given."""
    path = Path(path)
    if sha256 is not None and _sha256(path) != sha256:
        raise ValueError(f"{path.name}: sha256 does not match its index entry")
    with np.load(path, allow_pickle=False) as z:
        ids, dense = z["ids"], z["dense"]
        offs, idxs, vals, has = z["sp_offsets"], z["sp_indices"], z["sp_values"], z["has_sparse"]
        payloads = gzip.decompress(z["payload"].tobytes()).decode().split("\n")
    out = []
    for i in range(len(ids)):
        a, b = int(offs[i]), int(offs[i + 1])
        out.append({
            "point_id": str(ids[i]),
            "vector": dense[i].tolist(),
            "sparse_indices": idxs[a:b].tolist() if has[i] else None,
            "sparse_values": vals[a:b].tolist() if has[i] else None,
            "payload": json.loads(payloads[i]),
        })
    return out


def iter_entries(shard_dir: Path) -> Iterator[Dict[str, Any]]:
    """Every finished shard of every process, in (proc, seq) order."""
    shard_dir = Path(shard_dir)
    procs = sorted(int(p.stem.split("-p")[1]) for p in shard_dir.glob("index-p*.jsonl"))
    for proc in procs:
        for e in read_index(shard_dir, proc):
            yield dict(e, proc=proc)
