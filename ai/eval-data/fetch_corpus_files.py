#!/usr/bin/env python3
"""Download the page images and PDFs a DOC2FHIR manifest lists (run on the Studio CPU machine).

Only manifest-listed files are fetched, at the pinned corpus revision, and every
file is checked against the sha256 recorded in the manifest. Files already on
disk with the right hash are skipped, so the script is safe to re-run.

  python fetch_corpus_files.py test_primary [test_generalisation dev] [--dest DIR] [--limit N]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_eval_data import CORPUS_REPO, CORPUS_REV  # noqa: E402


def listed_files(set_name: str) -> list[dict]:
    files = {}
    for line in (HERE / "doc2fhir" / set_name / "manifest.jsonl").read_text().splitlines():
        item = json.loads(line)
        for f in item.get("image_paths", []) + ([item["pdf_path"]] if "pdf_path" in item else []):
            files[f["path"]] = f["sha256"]
    return [{"path": p, "sha256": h} for p, h in sorted(files.items())]


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sets", nargs="+", choices=["dev", "test_primary", "test_generalisation"])
    ap.add_argument("--dest", type=Path, default=HERE / "_raw" / "lab-report-corpus")
    ap.add_argument("--limit", type=int, default=0, help="fetch at most N files (smoke)")
    args = ap.parse_args(argv)

    from huggingface_hub import hf_hub_download

    todo = [f for s in args.sets for f in listed_files(s)]
    if args.limit:
        todo = todo[: args.limit]
    bad = 0
    for n, f in enumerate(todo, 1):
        local = args.dest / f["path"]
        if not (local.exists() and digest(local) == f["sha256"]):
            hf_hub_download(CORPUS_REPO, f["path"], repo_type="dataset", revision=CORPUS_REV, local_dir=str(args.dest))
        if digest(local) != f["sha256"]:
            print(f"SHA256 MISMATCH {f['path']}", file=sys.stderr)
            bad += 1
        if n % 100 == 0 or n == len(todo):
            print(f"{n}/{len(todo)}")
    print(f"{len(todo) - bad} ok, {bad} bad, under {args.dest}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
