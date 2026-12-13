#!/usr/bin/env python3
"""Load checkpoint shards (scripts/ingest_fhir_ndjson.py --shard-dir) into Qdrant.

Runs on a CPU machine (no embedding: the vectors are in the shards). Every shard's sha256 is
checked against its index entry before loading. Loading is resumable: finished shards are
recorded in <shard-dir>/loaded-<collection>.json and skipped on a rerun. Point ids are the same
deterministic ids a direct build uses, so loading a shard twice only overwrites the same points.

    QDRANT_COLLECTION_NAME=mimic_demo_fhir python scripts/load_shards.py --shard-dir ~/cfi/rag_index/shards
"""
import argparse
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.ingestion.shards import iter_entries, read_shard  # noqa: E402
from src.shared.db_clients import qdrant_client  # noqa: E402

logger = logging.getLogger("load_shards")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--shard-dir", required=True, type=Path)
    ap.add_argument("--batch-size", type=int, default=512)
    ap.add_argument("--recreate", action="store_true", help="Delete and recreate the collection first")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    entries = list(iter_entries(args.shard_dir))
    if not entries:
        logger.error(f"no finished shards in {args.shard_dir}")
        return 1
    client = qdrant_client.connect(create_if_missing=True)
    done_path = args.shard_dir / f"loaded-{qdrant_client.collection_name}.json"
    if args.recreate:
        client.delete_collection(qdrant_client.collection_name)
        qdrant_client._ensure_collection()
        done_path.unlink(missing_ok=True)
    qdrant_client.ensure_payload_indexes()
    done = set(json.loads(done_path.read_text())) if done_path.exists() else set()

    t0, points = time.time(), 0
    for e in entries:
        if e["file"] in done:
            continue
        pts = read_shard(args.shard_dir / e["file"], e["sha256"])
        if len(pts) != e["points"]:
            logger.error(f"{e['file']}: {len(pts)} points, index says {e['points']}")
            return 2
        for i in range(0, len(pts), args.batch_size):
            qdrant_client.upsert_points(pts[i:i + args.batch_size])
        points += len(pts)
        done.add(e["file"])
        done_path.write_text(json.dumps(sorted(done)))
        logger.info(f"{e['file']}: {len(pts)} points ({len(done)}/{len(entries)} shards, "
                    f"{points / max(time.time() - t0, 1e-6):.0f} points/s)")
    info = client.get_collection(qdrant_client.collection_name)
    # Qdrant keeps one point per id, as a direct build would: compare with the unique ids.
    import numpy as np
    ids = set()
    for e in entries:
        with np.load(args.shard_dir / e["file"], allow_pickle=False) as z:
            ids.update(z["ids"].tolist())
    logger.info(f"collection {qdrant_client.collection_name}: {info.points_count} points; "
                f"shards hold {sum(e['points'] for e in entries)} points, {len(ids)} unique ids")
    if info.points_count != len(ids):
        logger.error("point count differs from the shards' unique ids (another writer, or a partial load?)")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
