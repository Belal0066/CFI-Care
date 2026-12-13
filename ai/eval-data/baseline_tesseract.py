#!/usr/bin/env python3
"""OCR baseline: Tesseract on the same page images DOC2FHIR reads, for a CER comparison.

Writes one prediction line per manifest item (ocr_text only, no bundle), in the format
score_doc2fhir.py reads, so both engines are scored by the same normalisation against the
same gold transcripts. Tesseract runs with its defaults (English model, page segmentation
mode 3): a fixed baseline, not tuned on any set. Field metrics of these lines are meaningless
(there is no bundle); read only ocr_char_accuracy / ocr_word_accuracy per condition.

  python baseline_tesseract.py --set test_primary --conditions scan_clean,photo \
      --files _raw/lab-report-corpus --out tess.jsonl
  python score_doc2fhir.py --set test_primary --pred tess.jsonl --only-predicted --out tess_scores.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def tesseract_version(cmd: str) -> str:
    out = subprocess.run([cmd, "--version"], capture_output=True, text=True)
    return (out.stdout or out.stderr).splitlines()[0].strip()


def ocr_page(cmd: str, image: Path, lang: str) -> str:
    r = subprocess.run([cmd, str(image), "stdout", "-l", lang], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"tesseract failed on {image.name}: {r.stderr.strip()[:200]}")
    return r.stdout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--set", required=True)
    ap.add_argument("--conditions", required=True, help="comma-separated image conditions, e.g. scan_clean,photo")
    ap.add_argument("--files", type=Path, default=HERE / "_raw/lab-report-corpus")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=None, help="first N reports of the set")
    ap.add_argument("--tesseract-cmd", default="tesseract")
    ap.add_argument("--lang", default="eng")
    a = ap.parse_args(argv)

    conditions = set(a.conditions.split(","))
    manifest = read_jsonl(HERE / "doc2fhir" / a.set / "manifest.jsonl")
    reports = list(dict.fromkeys(m["report_id"] for m in manifest))[: a.limit]
    items = [m for m in manifest if m["report_id"] in set(reports) and m["condition"] in conditions]
    missing = [m["id"] for m in items if "image_paths" not in m]
    if missing:
        raise SystemExit(f"no page images for {missing[:3]}: Tesseract reads images only")
    version = tesseract_version(a.tesseract_cmd)
    done = {json.loads(l)["id"] for l in a.out.read_text().splitlines() if l.strip()} if a.out.exists() else set()
    t_all = time.monotonic()
    with a.out.open("a", encoding="utf-8") as f:
        for m in items:
            if m["id"] in done:
                continue
            t0 = time.monotonic()
            pages = [a.files / p["path"] for p in sorted(m["image_paths"], key=lambda p: p["page"])]
            text = "\n".join(ocr_page(a.tesseract_cmd, p, a.lang) for p in pages)
            f.write(json.dumps({"id": m["id"], "ocr_text": text, "bundle": None, "error": None,
                                "engine": version, "lang": a.lang,
                                "sec_per_page": round((time.monotonic() - t0) / len(pages), 3)}) + "\n")
            f.flush()
    print(f"{len(items)} items ({len(items) - len(done)} new) with {version} in {time.monotonic() - t_all:.0f}s -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
