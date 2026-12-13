#!/usr/bin/env python3
"""Replay a finished DOC2FHIR run's saved model outputs through the structured pipeline, on CPU.

Every job of a run keeps its OCR output, classification and extraction under
gateway_runtime/. This feeds them back through the real pipeline (grounding, review gate,
mapping, R5 validation) with the classifier and extractor replaced by the saved answers, so
gate settings can be compared on exactly the same model outputs without a GPU. One
prediction line per job, in the format score_doc2fhir.py reads.

Known limit: warnings the extractor raised itself during the run (for example a truncated
input) are not saved, so a replay cannot reproduce review reasons that came from them.

  python replay_gate.py --run ~/cfi/runs/<run> --policy drop --out replay_drop.jsonl
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src/DOC2FHIR"))

from gateway.fhir_validator import FhirValidator  # noqa: E402
from gateway.intermediate_schema import DocumentClassification, IntermediateDocument  # noqa: E402
from gateway.safety_logger import SafetyLogger  # noqa: E402
from gateway.structured_pipeline import StructuredPipeline  # noqa: E402
from gateway.terminology_client import TerminologyClient  # noqa: E402

SCHEMA = HERE.parent / "src/DOC2FHIR/Mapper/schemas/r5/fhir.schema.json"


class SavedClassifier:
    def __init__(self, saved: dict):
        self.saved, self.last_notes, self.last_fallback = saved, [], False

    def classify(self, clean_text: str) -> DocumentClassification:
        return DocumentClassification(**self.saved)


class SavedExtractor:
    def __init__(self, saved: dict):
        self.saved, self.last_notes, self.last_review_reasons = saved, [], []

    def extract(self, clean_text: str, doc_type) -> IntermediateDocument:
        return IntermediateDocument(**{**self.saved, "document_summary": None})

    def summarize(self, extraction) -> str | None:
        return self.saved.get("document_summary")


def replay_job(run: Path, row: dict, policy: str) -> dict:
    rt = run / "gateway_runtime"
    jid = row["job_id"]
    ocr = json.loads((rt / f"ocr_outputs/{jid}_ocr.json").read_text())
    pipe = StructuredPipeline(
        classifier=SavedClassifier(json.loads((rt / f"classification_outputs/{jid}_classification.json").read_text())),
        extractor=SavedExtractor(json.loads((rt / f"extraction_outputs/{jid}_extraction.json").read_text())),
        validator=FhirValidator(schema_path=SCHEMA),
        terminology=TerminologyClient(base_url=None, api_key=None),
        safety_logger=SafetyLogger(logging.getLogger("replay")),
        ungrounded_policy=policy,
    )
    upload = next(iter(sorted((rt / "uploads").glob(f"{jid}.*"))), None)
    out = pipe.run(ocr["extracted_text"], ocr.get("layouts") or [], upload or Path(__file__), row.get("upload") or "doc",
                   "ocr", "replay")
    return {"id": row["id"], "ocr_text": row.get("ocr_text"), "bundle": out.bundle, "error": None,
            "review": out.review_required, "state": "NEEDS_REVIEW" if out.review_required else "COMPLETED",
            "review_reasons": out.review_reasons, "policy": policy}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--policy", choices=("review", "drop"), required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    rows = [json.loads(l) for l in (a.run / "doc2fhir_dev.jsonl").read_text().splitlines() if l.strip()]
    n_skip = 0
    with a.out.open("w", encoding="utf-8") as f:
        for row in rows:
            if not row.get("job_id") or row.get("error"):
                n_skip += 1                 # failed in the run: replay has nothing to read
                f.write(json.dumps({"id": row["id"], "ocr_text": row.get("ocr_text"), "bundle": None,
                                    "error": row.get("error") or "no job", "review": None}) + "\n")
                continue
            f.write(json.dumps(replay_job(a.run, row, a.policy)) + "\n")
    print(f"{len(rows)} jobs replayed with policy {a.policy} ({n_skip} failed in the run) -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
