#!/usr/bin/env python3
"""
Bulk-ingest a FHIR NDJSON export (e.g. MIMIC-IV Clinical Database Demo on
FHIR, one gzip NDJSON file per resource profile) into Qdrant.

Each resource becomes points exactly as IngestionService.ingest_resource
would build them (same TOON text, chunking and payload), but embedded and
written in batches.

Loader-level normalisation, applied before indexing:
  * Reference resolution: MIMIC MedicationRequest/-Dispense/-Administration
    point at a shared Medication resource via medicationReference, so the
    drug name is not in the resource itself. The loader fills in the
    standard FHIR Reference.display with the medication's name, so the
    indexed text names the drug.
  * Shared resources with no patient (Medication, Location, Organization)
    are not indexed: every agent query is filtered to one patient, so they
    could never be retrieved.

Checkpoint shards (long builds, e.g. Kaggle): --shard-dir DIR writes the points to shard files
(src/ingestion/shards.py) instead of Qdrant; --resume then continues after the last finished
shard; --stop-after-sec ends cleanly at a shard boundary (exit 75 = partial, resumable).
Load shards into Qdrant with scripts/load_shards.py.

Usage (inside the eval runner image, Qdrant reachable via QDRANT_HOST):
    python scripts/ingest_fhir_ndjson.py --fhir-dir /data/mimic/fhir \
        --recreate --batch-size 256 --parallel 0 --no-raw --resume
"""
import argparse
import glob
import gzip
import json
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.ingestion.service import IngestionService  # noqa: E402
from src.ingestion.shards import ShardWriter, resume_state  # noqa: E402
from src.shared.db_clients import qdrant_client  # noqa: E402

logger = logging.getLogger("ingest_fhir_ndjson")

UNSCOPED_TYPES = {"Medication", "Location", "Organization"}
MEDICATION_NAME_SYSTEM = "mimic-medication-name"
MEDICATION_REF_TYPES = {"MedicationRequest", "MedicationDispense", "MedicationAdministration", "MedicationStatement"}


def iter_ndjson(path: str):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def medication_name(med: dict) -> str | None:
    for ident in med.get("identifier") or []:
        if (ident.get("system") or "").endswith(MEDICATION_NAME_SYSTEM) and ident.get("value"):
            return ident["value"]
    for coding in (med.get("code") or {}).get("coding") or []:
        if coding.get("display"):
            return coding["display"]
    text = (med.get("code") or {}).get("text")
    return text or None


def build_medication_names(files: list[str]) -> dict[str, str]:
    """Medication id -> name, resolving mixes through their ingredients."""
    meds: dict[str, dict] = {}
    for path in files:
        for res in iter_ndjson(path):
            if res.get("resourceType") == "Medication":
                meds[res["id"]] = res
    names: dict[str, str] = {}
    for mid, med in meds.items():
        name = medication_name(med)
        if name:
            names[mid] = name
    for mid, med in meds.items():
        if mid in names:
            continue
        parts = []
        for ing in med.get("ingredient") or []:
            ref = ((ing.get("itemReference") or {}).get("reference") or "")
            ing_id = ref.split("/")[-1]
            if ing_id in names:
                parts.append(names[ing_id])
        if parts:
            names[mid] = " + ".join(parts)
    return names


def resolve_references(res: dict, med_names: dict[str, str]) -> dict:
    if res.get("resourceType") in MEDICATION_REF_TYPES:
        ref = res.get("medicationReference")
        if isinstance(ref, dict) and not ref.get("display"):
            mid = (ref.get("reference") or "").split("/")[-1]
            if mid in med_names:
                ref["display"] = med_names[mid]
    return res


PARTIAL_EXIT = 75   # stopped early at a shard boundary; rerun with --resume to continue


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fhir-dir", required=True, help="Directory of *.ndjson(.gz) files")
    ap.add_argument("--patients", help="Comma-separated Patient ids, or a file with one id per line; default all")
    ap.add_argument("--only-files", help="Comma-separated file-name substrings to include (debug/subsets)")
    ap.add_argument("--batch-size", type=int, default=256, help="Resources per embed+upsert batch")
    ap.add_argument("--embed-batch-size", type=int, default=64)
    ap.add_argument("--parallel", type=int, default=None, help="fastembed data-parallel workers (0 = all cores)")
    ap.add_argument("--no-raw", action="store_true", help="Do not store fhir_raw in the payload (smaller index)")
    ap.add_argument("--recreate", action="store_true", help="Delete and recreate the collection first")
    ap.add_argument("--resume", action="store_true", help="Skip resources already counted in the progress file")
    ap.add_argument("--progress-file", default=None, help="Default: <fhir-dir>/.ingest_progress.json")
    ap.add_argument("--limit", type=int, default=None, help="Stop after this many resources (smoke tests)")
    ap.add_argument("--snapshot", action="store_true", help="Create a Qdrant snapshot when done")
    ap.add_argument("--allow-skips", action="store_true",
                    help="Exit 0 even if some resources could not be indexed (they are still listed)")
    ap.add_argument("--dense-only", action="store_true",
                    help="Build without SPLADE vectors (otherwise a missing sparse model is an error)")
    ap.add_argument("--manifest", default=None, help="Index manifest path; default <fhir-dir>/index_manifest.json")
    ap.add_argument("--shard-dir", default=None, help="Write points to checkpoint shards here, not to Qdrant")
    ap.add_argument("--shard-size", type=int, default=50_000, help="Points per shard")
    ap.add_argument("--shard-proc", type=int, default=0, help="Process number (one shard series each)")
    ap.add_argument("--stop-after-sec", type=float, default=None,
                    help="With --shard-dir: stop at the first shard boundary after this long (exit 75)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("src.shared.db_clients").setLevel(logging.WARNING)

    files = sorted(glob.glob(os.path.join(args.fhir_dir, "*.ndjson")) + glob.glob(os.path.join(args.fhir_dir, "*.ndjson.gz")))
    if not files:
        logger.error(f"No NDJSON files in {args.fhir_dir}")
        return 1
    if args.only_files:
        wanted = [w.strip() for w in args.only_files.split(",") if w.strip()]
        files = [f for f in files if any(w in os.path.basename(f) for w in wanted)]

    patients = None
    if args.patients:
        if os.path.exists(args.patients):
            patients = {line.strip() for line in open(args.patients) if line.strip()}
        else:
            patients = {p.strip() for p in args.patients.split(",") if p.strip()}

    all_files = sorted(glob.glob(os.path.join(args.fhir_dir, "*.ndjson*")))
    med_names = build_medication_names(all_files)
    logger.info(f"Resolved {len(med_names)} medication names")

    # A hybrid index without sparse vectors would silently be dense-only (audit RAG-A07).
    if not args.dense_only and IngestionService._get_sparse_model() is None:
        logger.error("SPLADE model unavailable; refusing to build a hybrid index (use --dense-only to allow)")
        return 1

    shards = ShardWriter(Path(args.shard_dir), args.shard_proc, args.shard_size) if args.shard_dir else None
    client = None
    if shards is None:
        # Writers create the collection; readers refuse a missing one (audit RAG-A06).
        client = qdrant_client.connect(create_if_missing=True)
        if args.recreate:
            client.delete_collection(qdrant_client.collection_name)
            qdrant_client._ensure_collection()
        qdrant_client.ensure_payload_indexes()

    progress_path = args.progress_file or os.path.join(args.fhir_dir, ".ingest_progress.json")
    progress = {}
    prior = {"resources": 0, "points": 0, "skipped_unscoped": 0, "failed": []}
    if shards is not None:
        # With shards the only trusted position is the last finished shard's (a later crash
        # may have read further, but those points were never written).
        state = resume_state(Path(args.shard_dir), args.shard_proc) if args.resume else {}
        progress = dict(state.get("progress", {}))
        prior.update({k: state[k] for k in prior if k in state})
        if progress:
            logger.info(f"resuming after shard {state['next_seq'] - 1}: {prior['resources']} resources done")
    elif args.resume and os.path.exists(progress_path) and not args.recreate:
        progress = json.load(open(progress_path))

    from src.ingestion.service import _fhir_patient_id

    started = time.time()
    total_resources = prior["resources"]
    total_points = prior["points"]
    skipped_unscoped = prior["skipped_unscoped"]
    failed: list[str] = list(prior["failed"])
    stopped_early = False

    def checkpoint(force: bool = False) -> bool:
        """Close a shard when it is full (or forced). True when --stop-after-sec has passed."""
        if shards is None or not (force or shards.full()):
            return False
        shards.close_shard({"progress": dict(progress), "resources": total_resources, "points": total_points,
                            "skipped_unscoped": skipped_unscoped, "failed": list(failed)})
        return args.stop_after_sec is not None and time.time() - started >= args.stop_after_sec
    for path in files:
        name = os.path.basename(path)
        done = progress.get(name, 0)
        seen = 0
        batch: list[dict] = []

        def flush():
            nonlocal total_points, batch
            if batch:
                total_points += IngestionService.ingest_fhir_batch(
                    batch, batch_size=args.embed_batch_size, parallel=args.parallel, store_raw=not args.no_raw,
                    skipped=failed, sink=shards.add if shards is not None else None,
                )
                batch = []

        for res in iter_ndjson(path):
            seen += 1
            if seen <= done:
                continue
            if res.get("resourceType") in UNSCOPED_TYPES:
                skipped_unscoped += 1
                continue
            if patients is not None and _fhir_patient_id(res) not in patients:
                continue
            batch.append(resolve_references(res, med_names))
            total_resources += 1
            if len(batch) >= args.batch_size:
                flush()
                progress[name] = seen
                json.dump(progress, open(progress_path, "w"))
                rate = (total_resources - prior["resources"]) / max(time.time() - started, 1e-6)
                logger.info(f"{name}: {seen} read, {total_resources} indexed total ({rate:.0f} resources/s)")
                if checkpoint():
                    stopped_early = True
                    break
            if args.limit and total_resources >= args.limit:
                break
        if stopped_early:
            break
        flush()
        progress[name] = seen
        json.dump(progress, open(progress_path, "w"))
        if args.limit and total_resources >= args.limit:
            break
    if shards is not None and not stopped_early:
        checkpoint(force=True)

    elapsed = time.time() - started
    info = client.get_collection(qdrant_client.collection_name) if client is not None else None
    logger.info(
        f"{'Stopped at a shard boundary' if stopped_early else 'Done'}: {total_resources} resources -> "
        f"{total_points} points in {elapsed:.0f}s; skipped {skipped_unscoped} shared resources"
        + (f"; collection has {info.points_count} points" if info is not None else f"; shards in {args.shard_dir}")
    )
    snap_name = None
    if args.snapshot and client is not None:
        snap = client.create_snapshot(collection_name=qdrant_client.collection_name)
        snap_name = snap.name if snap else None
        logger.info(f"Snapshot created: {snap_name}")
    manifest = {
        "collection": qdrant_client.collection_name,
        "points_count": info.points_count if info is not None else None,
        "shard_dir": args.shard_dir,
        "partial": stopped_early,
        "resources_indexed": total_resources,
        "points_written": total_points,
        "resources_failed": len(failed),
        "failed": failed[:1000],
        "skipped_shared_types": skipped_unscoped,
        "patients": sorted(patients) if patients is not None else "all",
        "files": [os.path.basename(f) for f in files],
        "sparse": not args.dense_only,
        "limit": args.limit,
        "resumed": bool(args.resume),
        "snapshot": snap_name,
        "elapsed_sec": round(elapsed, 1),
    }
    manifest_path = args.manifest or os.path.join(args.fhir_dir, "index_manifest.json")
    json.dump(manifest, open(manifest_path, "w"), indent=2)
    logger.info(f"Index manifest: {manifest_path}")
    if stopped_early:
        return PARTIAL_EXIT
    if failed:
        logger.error(f"{len(failed)} resources could not be indexed (first: {failed[0]})")
        return 0 if args.allow_skips else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
