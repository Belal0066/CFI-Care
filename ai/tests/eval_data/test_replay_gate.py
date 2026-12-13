"""replay_gate.py on a tiny saved run: the same model output under both ungrounded policies."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

AI = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(AI / "eval-data"), str(AI / "tests/gateway_acceptance")]
import replay_gate  # noqa: E402
from df_fakes import LAB_EXTRACTION, LAB_TEXT  # noqa: E402


def saved_run(tmp_path):
    run = tmp_path / "run"
    rt = run / "gateway_runtime"
    for d in ("ocr_outputs", "classification_outputs", "extraction_outputs", "uploads"):
        (rt / d).mkdir(parents=True)
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"].append({"name": "Platelet Count", "value": "250", "confidence": 0.9})  # not on the page
    (rt / "ocr_outputs/job_a_ocr.json").write_text(json.dumps({"extracted_text": LAB_TEXT, "layouts": []}))
    (rt / "classification_outputs/job_a_classification.json").write_text(json.dumps({"doc_type": "lab_report", "confidence": 0.9}))
    (rt / "extraction_outputs/job_a_extraction.json").write_text(json.dumps(ext))
    (rt / "uploads/job_a.png").write_bytes(b"img")
    rows = [{"id": "r1:photo", "job_id": "job_a", "ocr_text": LAB_TEXT, "error": None, "upload": "r1.png"},
            {"id": "r2:photo", "job_id": None, "ocr_text": None, "error": "timeout"}]
    (run / "doc2fhir_dev.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


def obs_names(line):
    return sorted(e["resource"]["code"].get("text") for e in line["bundle"]["entry"]
                  if e["resource"]["resourceType"] == "Observation")


def test_review_holds_and_drop_delivers_without_the_invented_item(tmp_path):
    run = saved_run(tmp_path)
    out = {}
    for policy in ("review", "drop"):
        f = tmp_path / f"{policy}.jsonl"
        assert replay_gate.main(["--run", str(run), "--policy", policy, "--out", str(f)]) == 0
        out[policy] = [json.loads(l) for l in f.read_text().splitlines()]
    review, drop = out["review"][0], out["drop"][0]
    assert review["review"] is True and any("Platelet Count" in r for r in review["review_reasons"])
    assert "Platelet Count" in obs_names(review)
    assert drop["review"] is False and drop["review_reasons"] == []
    assert obs_names(drop) == ["Hemoglobin", "WBC"]
    assert out["drop"][1]["bundle"] is None and out["drop"][1]["error"] == "timeout"
