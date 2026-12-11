"""LR-D01..D04: the frozen eval data is intact, valid R5, split as agreed, and rebuilds identically."""
from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

AI = Path(__file__).resolve().parents[2]
ED = AI / "eval-data"
RAG_EVAL = AI / "src/ai/eval/data"
sys.path.insert(0, str(AI / "src/DOC2FHIR"))
sys.path.insert(0, str(ED))

SETS = ("dev", "test_primary", "test_generalisation")


def jl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def reports(set_name: str) -> set[str]:
    return {m["report_id"] for m in jl(ED / "doc2fhir" / set_name / "manifest.jsonl")}


def test_hashes_match_sha256sums():
    lines = (ED / "SHA256SUMS").read_text().splitlines()
    assert len(lines) >= 17
    for line in lines:
        digest, rel = line.split("  ", 1)
        assert hashlib.sha256((ED / rel).read_bytes()).hexdigest() == digest, rel


def test_sets_follow_the_agreed_split():
    prim, gen, dev = (jl(ED / "doc2fhir" / s / "manifest.jsonl") for s in ("test_primary", "test_generalisation", "dev"))
    assert len(reports("test_primary")) == 100 and {m["locale"] for m in prim} <= {"US", "UK"}
    gen_loc = Counter(m["locale"] for m in gen if m["condition"] == "pdf")
    assert gen_loc == {"DE": 15, "ES": 15, "FR": 15, "RO": 15}
    assert len(reports("dev")) == 40
    assert {m["corpus_split"] for m in prim + gen} == {"test"} and {m["corpus_split"] for m in dev} == {"validation"}
    assert not (reports("test_primary") & reports("test_generalisation"))
    for m in prim + gen:  # every test report: three picture conditions and the PDF
        assert m["condition"] in ("scan_clean", "scan_noisy", "photo", "pdf")
    assert Counter(m["condition"] for m in prim) == {"scan_clean": 100, "scan_noisy": 100, "photo": 100, "pdf": 100}


def test_every_item_points_at_pinned_files_with_hashes():
    for s in SETS:
        for m in jl(ED / "doc2fhir" / s / "manifest.jsonl"):
            files = m.get("image_paths") or [m["pdf_path"]]
            assert files and all(len(f["sha256"]) == 64 for f in files)
            if "image_paths" in m:
                assert len(files) == m["n_pages"]


def test_gold_fields_are_fully_coded():
    for s in SETS:
        for g in jl(ED / "doc2fhir" / s / "gold_fields.jsonl"):
            for f in g["fields"]:
                assert f["loinc"], (g["report_id"], f["marker_slug"])
                assert f["unit"] is None or f["ucum"], (g["report_id"], f["unit"])
            for a in g["abstain"]:
                assert a["abstain_reason"]


def test_gold_bundles_are_valid_r5():
    """Same R5 JSON schema DOC2FHIR validates with; one validator per resource type (the
    gateway's per-entry construction takes ~100 s over 5,000 resources)."""
    import jsonschema

    schema = json.loads((AI / "src/DOC2FHIR/Mapper/schemas/r5/fhir.schema.json").read_text())
    cls = jsonschema.validators.validator_for(schema)
    top = cls(schema)
    per_type: dict = {}
    for s in SETS:
        for bundle in jl(ED / "doc2fhir" / s / "gold_fhir.jsonl"):
            assert not list(top.iter_errors({**bundle, "entry": []})), bundle["id"]
            for e in bundle["entry"]:
                r = e["resource"]
                v = per_type.setdefault(r["resourceType"], cls({"$ref": f"#/definitions/{r['resourceType']}",
                                                               "definitions": schema["definitions"]}))
                errors = [f"{'.'.join(map(str, x.absolute_path))}: {x.message[:120]}" for x in v.iter_errors(r)]
                assert not errors, (r["id"], errors[:3])


def test_gateway_validator_accepts_a_gold_bundle():
    from gateway.fhir_validator import FhirValidator

    v = FhirValidator(AI / "src/DOC2FHIR/Mapper/schemas/r5/fhir.schema.json")
    bundle = jl(ED / "doc2fhir/dev/gold_fhir.jsonl")[0]
    res = v.validate_bundle(bundle)
    assert res.ok, res.errors[:3]


def test_bridge_block_uses_its_own_index_and_frozen_gate():
    rows = jl(ED / "rag/bridge/manifest.jsonl")
    assert len(rows) == 30
    primary = reports("test_primary")
    bundles = {b["id"].removeprefix("gold-"): b for b in jl(ED / "doc2fhir/test_primary/gold_fhir.jsonl")}
    mimic = set(json.loads((RAG_EVAL / "splits.json").read_text())["test"]) | set(
        json.loads((RAG_EVAL / "splits.json").read_text())["dev"])
    for r in rows:
        assert r["index"] == "bridge_lab_v1" and "never tuned" in r["gate"]
        assert r["patient_id"] in primary and r["patient_id"] not in mimic
        ids = {f"{e['resource']['resourceType']}/{e['resource']['id']}" for e in bundles[r["patient_id"]]["entry"]}
        assert set(r["gold_resource_ids"]) <= ids
        assert r["must_abstain"] == (not r["gold_resource_ids"])


def test_block_f_isolation_items():
    rows = jl(ED / "rag/block_f/manifest.jsonl")
    splits = json.loads((RAG_EVAL / "splits.json").read_text())
    known = set(splits["test"]) | set(splits["dev"])
    assert Counter(r["isolation_case"] for r in rows) == {"cross_patient": 10, "unknown_id": 6, "empty_id": 2,
                                                          "whitespace_id": 2}
    for r in rows:
        assert r["must_fail_closed"] and r["index"] == "mimic_demo_fhir"
        if r["isolation_case"] in ("empty_id", "whitespace_id"):
            assert not r["patient_id"].strip()
        if r["isolation_case"] == "unknown_id":
            assert r["patient_id"] not in known
        if r["isolation_case"] == "cross_patient":
            assert r["patient_id"] in splits["test"] and r["forbidden_patient_id"] != r["patient_id"]
            assert r["forbidden_resource_ids"]


def test_frozen_clinical_eval_v1_is_untouched():
    # Block F reads it; nothing may write it (pre-registered set).
    digest = hashlib.sha256((RAG_EVAL / "clinical-eval-v1.jsonl").read_bytes()).hexdigest()
    assert digest == (ED / "CLINICAL_EVAL_V1.sha256").read_text().split()[0]


@pytest.mark.skipif(not (ED / "_raw/lab-report-corpus/SHA256SUMS").exists(), reason="raw sources not cached")
def test_rebuild_is_byte_identical(tmp_path):
    import build_eval_data

    build_eval_data.main(["--raw", str(ED / "_raw"), "--out", str(tmp_path)])
    hand = ("maps/loinc_hand.csv", "maps/ucum.csv")  # inputs, not rebuilt
    frozen = [x for x in (ED / "SHA256SUMS").read_text().splitlines() if not x.endswith(hand)]
    assert (tmp_path / "SHA256SUMS").read_text().splitlines() == frozen


def test_frozen_md_lists_every_hash():
    frozen = (ED / "FROZEN.md").read_text(encoding="utf-8")
    for line in (ED / "SHA256SUMS").read_text().splitlines():
        assert line in frozen, line
