"""Unit tests for the structured path with a fake LLM: classifier, extractor
(chunking, token budget, schema fallback), grounding, the review gate, the
reference resolver and provenance (DF P0-3/4/5/8, 1.7)."""
from __future__ import annotations

import copy
import json
import sys

import pytest

from df_fakes import FakeLLM, LAB_EXTRACTION, LAB_TEXT, SCHEMA, completion, ev, make_pipeline
from gateway.doc_classifier import DocumentTypeClassifier
from gateway.fhir_validator import FhirValidator
from gateway.intermediate_schema import DocumentType
from gateway.ocr_normalizer import ground_evidence_span, normalize_ocr_output
from gateway.provenance_builder import build_provenance
from gateway.reference_resolver import ReferenceResolver
from gateway.structured_extractor import (
    StructuredExtractor,
    _chunk_text,
    estimate_tokens,
    merge_extractions,
)


def _doc(tmp_path, data=b"doc-bytes"):
    p = tmp_path / "scan.pdf"
    p.write_bytes(data)
    return p


def _run(pipeline, tmp_path, text=LAB_TEXT, layouts=None, patient_id=None):
    return pipeline.run(text, layouts or [], _doc(tmp_path), "scan.pdf", "ocr", "model", patient_id=patient_id)


# ------------------------------------------------------------------ classifier

def test_classifier_parses_llm_answer():
    llm = FakeLLM({}, classification={"doc_type": "prescription", "confidence": 0.9, "rationale": "r"})
    clf = DocumentTypeClassifier("http://fake", transport=llm.transport)
    out = clf.classify("Rx: amoxicillin")
    assert out.doc_type == DocumentType.PRESCRIPTION and clf.last_fallback is False


def test_classifier_failure_sets_fallback_flag():
    llm = FakeLLM({}, classify_status=500)
    clf = DocumentTypeClassifier("http://fake", transport=llm.transport)
    out = clf.classify("WBC 5 hemoglobin 12")
    assert out.doc_type == DocumentType.LAB_REPORT and out.confidence == 0.25
    assert clf.last_fallback is True


def test_classifier_long_input_is_sampled_and_reported_not_silently_cut():
    llm = FakeLLM({})
    clf = DocumentTypeClassifier("http://fake", transport=llm.transport)
    clf.classify("HEAD\n" + "x" * 9000 + "\nTAILMARK")
    sent = llm.requests[0]["messages"][-1]["content"]
    assert sent.startswith("HEAD") and sent.endswith("TAILMARK")
    assert any("9014" in n or "of 9" in n for n in clf.last_notes)


def test_classifier_raises_when_stage_deadline_passed():
    clf = DocumentTypeClassifier("http://fake", transport=FakeLLM({}).transport)
    clf.deadline = 0.0
    with pytest.raises(TimeoutError):
        clf.classify("text")


# ------------------------------------------------------------------- extractor

def _lab_lines(n: int) -> str:
    return "".join(f"Analyte{i:03d} {i}.5 mg/dL ref 1-9\n" for i in range(n))


def _echo_extraction(user: str) -> dict:
    names = [ln.split()[0] for ln in user.splitlines() if ln.startswith("Analyte")]
    return {"document_type": "lab_report",
            "observations": [{"name": n, "value": "1", "confidence": 0.9, "evidence": ev(n)} for n in names]}


def test_long_text_is_chunked_and_nothing_is_lost():
    text = _lab_lines(400)
    assert len(text) > 6000
    llm = FakeLLM(_echo_extraction)
    ex = StructuredExtractor("http://fake", transport=llm.transport, max_chunks=50)
    out = ex.extract(text, DocumentType.LAB_REPORT)
    assert len(llm.requests) > 1
    assert [o.name for o in out.observations] == [f"Analyte{i:03d}" for i in range(400)]
    assert ex.last_review_reasons == []
    assert any("chunks" in n for n in ex.last_notes)


def test_every_request_fits_the_context_window():
    text = _lab_lines(400)
    llm = FakeLLM(_echo_extraction)
    ex = StructuredExtractor("http://fake", transport=llm.transport, max_chunks=50, context_tokens=2048)
    ex.extract(text, DocumentType.LAB_REPORT)
    for req in llm.requests:
        prompt_tokens = sum(estimate_tokens(m["content"]) for m in req["messages"])
        assert prompt_tokens + req["max_tokens"] <= 2048
        assert req["max_tokens"] <= 2400


def test_old_defaults_would_not_fit_but_new_ones_do():
    # the removed behaviour: 6000 chars (2000 tokens) + 2400 output in a 2048 slot
    assert estimate_tokens("x" * 6000) + 2400 > 2048


def test_input_beyond_chunk_limit_is_flagged_for_review():
    text = _lab_lines(400)
    llm = FakeLLM(_echo_extraction)
    ex = StructuredExtractor("http://fake", transport=llm.transport, max_chunks=2)
    out = ex.extract(text, DocumentType.LAB_REPORT)
    assert len(llm.requests) == 2
    assert len(out.observations) < 400
    assert any("input truncated" in r and f"of {len(text)}" in r for r in ex.last_review_reasons)


def test_truncated_output_splits_the_chunk_and_retries():
    seen = {"n": 0}

    def handler(request):
        import json as _j
        payload = _j.loads(request.content)
        user = payload["messages"][-1]["content"]
        seen["n"] += 1
        if seen["n"] == 1:
            return completion("{", finish_reason="length")
        return completion(_echo_extraction(user))

    import httpx
    ex = StructuredExtractor("http://fake", transport=httpx.MockTransport(handler), max_chunks=50)
    out = ex.extract(_lab_lines(40), DocumentType.LAB_REPORT)
    assert len(out.observations) == 40
    assert seen["n"] >= 3


def test_auto_mode_dropping_the_schema_is_flagged():
    llm = FakeLLM(LAB_EXTRACTION, fail_schema_with=400)
    ex = StructuredExtractor("http://fake", transport=llm.transport, output_mode="auto")
    out = ex.extract(LAB_TEXT, DocumentType.LAB_REPORT)
    assert len(out.observations) == 2
    assert any("constraint was dropped" in r for r in ex.last_review_reasons)
    assert "response_format" not in llm.of_kind("ONLY JSON")[-1]


def test_json_schema_mode_does_not_fall_back():
    llm = FakeLLM(LAB_EXTRACTION, fail_schema_with=400)
    ex = StructuredExtractor("http://fake", transport=llm.transport, output_mode="json_schema")
    with pytest.raises(Exception):
        ex.extract(LAB_TEXT, DocumentType.LAB_REPORT)


def test_chunk_text_hard_splits_a_very_long_line_and_keeps_all_text():
    line = "a" * 5000
    chunks = _chunk_text(line + "\nshort\n", 1000)
    assert "".join(chunks) == line + "\nshort\n"
    assert all(len(c) <= 1000 for c in chunks)


def test_merge_takes_first_patient_and_concatenates_lists():
    from gateway.intermediate_schema import IntermediateExtraction
    a = IntermediateExtraction.model_validate({"document_type": "lab_report", "patient": {"name": "A"}, "observations": [{"name": "x"}]})
    b = IntermediateExtraction.model_validate({"document_type": "lab_report", "patient": {"name": "B", "dob": "1990-01-01"}, "observations": [{"name": "y"}]})
    m = merge_extractions([a, b], DocumentType.LAB_REPORT)
    assert m.patient.name == "A" and m.patient.dob == "1990-01-01"
    assert [o.name for o in m.observations] == ["x", "y"]


def test_summarize_returns_text_and_none_on_failure():
    llm = FakeLLM(LAB_EXTRACTION, summary="All fine")
    ex = StructuredExtractor("http://fake", transport=llm.transport)
    out = ex.extract(LAB_TEXT, DocumentType.LAB_REPORT)
    assert ex.summarize(out) == "All fine"
    bad = StructuredExtractor("http://fake", transport=__import__("httpx").MockTransport(lambda r: __import__("httpx").Response(500)))
    assert bad.summarize(out) is None


# ------------------------------------------------------------------- grounding

def test_grounding_normalised_unit_blocks_still_match():
    raw = "Take 500 MG daily"
    blocks = [{"text": "Take 500 MG daily", "page": 2, "bbox": [1, 2, 3, 4]}]
    n = normalize_ocr_output(raw, blocks)
    assert n.clean_text == "Take 500 mg daily"
    assert n.layout_blocks[0]["start"] == 0
    g = ground_evidence_span("500 mg", n.layout_blocks, n.clean_text)
    assert g["page"] == 2 and g["bbox"] == [1, 2, 3, 4]


def test_repeated_evidence_is_not_blindly_grounded_to_first_occurrence():
    text = "Glucose 5.5 mmol/L\nOther\nGlucose 5.5 mmol/L\n"
    claimed: set[int] = set()
    first = ground_evidence_span("Glucose 5.5 mmol/L", [], text, claimed=claimed)
    second = ground_evidence_span("Glucose 5.5 mmol/L", [], text, claimed=claimed)
    assert first["start"] == 0 and second["start"] == text.rindex("Glucose")
    assert first["ambiguous"] and second["ambiguous"]


def test_llm_start_hint_settles_a_repeated_string():
    text = "Glucose 5.5\nGlucose 5.5\n"
    g = ground_evidence_span("Glucose 5.5", [], text, start_hint=12)
    assert g["start"] == 12 and g["ambiguous"] is False


def test_grounding_whitespace_tolerant_returns_real_offsets():
    text = "WBC   4.5\n\nHb 12"
    g = ground_evidence_span("Hb 12", [], text)
    assert text[g["start"]:g["end"]] == "Hb 12"
    g2 = ground_evidence_span("WBC 4.5", [], text)
    assert text[g2["start"]:g2["end"]] == "WBC   4.5"


def test_pipeline_places_repeated_evidence_in_document_order(tmp_path):
    text = "Glucose 5.5 mmol/L\nOther\nGlucose 5.5 mmol/L\n"
    ext = {"document_type": "lab_report", "patient": {"name": "J R"},
           "observations": [{"name": "Glucose", "value": "5.5", "confidence": 0.9, "evidence": ev("Glucose 5.5 mmol/L")}] * 2}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path, text=text)
    obs = out.extraction["observations"]
    assert obs[0]["evidence"]["start"] == 0
    assert obs[1]["evidence"]["start"] == text.rindex("Glucose")
    assert any("occurs 2 times" in w for w in out.warnings)


# --------------------------------------------------------------------- the gate

def test_clean_document_passes_the_gate_with_valid_bundle(tmp_path):
    out = _run(make_pipeline(FakeLLM(LAB_EXTRACTION)), tmp_path)
    assert out.validation_ok, out.validation_errors
    assert out.review_required is False and out.review_reasons == []
    types = [e["resource"]["resourceType"] for e in out.bundle["entry"]]
    assert {"Patient", "Observation", "DiagnosticReport", "Composition", "Provenance"} <= set(types)


def test_missing_jsonschema_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "jsonschema", None)
    result = FhirValidator(SCHEMA).validate_bundle({"resourceType": "Bundle", "type": "transaction", "entry": []})
    assert result.ok is False and "jsonschema" in result.errors[0]
    out = _run(make_pipeline(FakeLLM(LAB_EXTRACTION)), tmp_path)
    assert out.validation_ok is False
    assert out.review_required and any("validation failed" in r for r in out.review_reasons)


def test_validator_names_the_bad_field():
    bad = {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"resource": {"resourceType": "Procedure", "id": "p", "status": "completed", "subject": {"reference": "Patient/1"},
                      "code": {"text": "x"}, "performedDateTime": "2024-01-01"}}]}
    res = FhirValidator(SCHEMA).validate_bundle(bad)
    assert not res.ok and "performedDateTime" in res.errors[0]


def test_validator_enabled_jar_missing_is_an_error(tmp_path):
    v = FhirValidator(SCHEMA, validator_jar=tmp_path / "nope.jar", enable_jar=True)
    res = v.validate_bundle({"resourceType": "Bundle", "type": "transaction", "entry": []})
    assert not res.ok and any("jar was not found" in e for e in res.errors)


def test_empty_extraction_is_not_a_clean_delivery(tmp_path):
    ext = {"document_type": "lab_report", "patient": {"name": "Jane Roe"}}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert out.review_required
    assert any("empty extraction" in r for r in out.review_reasons)


def test_ungrounded_evidence_is_flagged(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"][0]["evidence"] = ev("this sentence is not in the document")
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert out.review_required
    assert any("not grounded" in r and "Hemoglobin" in r for r in out.review_reasons)


def test_missing_evidence_with_a_made_up_value_is_flagged(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    del ext["observations"][1]["evidence"]
    ext["observations"][1]["value"] = "9.9"                      # not what the document prints
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert out.review_required
    assert any("no evidence quoted" in r and "WBC" in r for r in out.review_reasons)


def test_missing_evidence_is_located_by_name_and_value(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    for o in ext["observations"]:
        del o["evidence"]
    ext["observations"][1]["value"] = "4.5"                      # the document prints 4,5
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert out.review_reasons == [] and out.review_required is False
    hb, wbc = out.extraction["observations"]
    assert LAB_TEXT[hb["evidence"]["start"]:hb["evidence"]["end"]] == "Hemoglobin 13.5"
    assert LAB_TEXT[wbc["evidence"]["start"]:wbc["evidence"]["end"]] == "WBC 4,5"
    assert any("2 item(s) had no evidence quote" in w for w in out.warnings)


def test_located_value_must_be_a_whole_number_on_the_name_line(tmp_path):
    text = "Patient: J R\nGlucose 15.12 mmol/L\nNote 5.1\n"
    ext = {"document_type": "lab_report", "patient": {"name": "J R"},
           "observations": [{"name": "Glucose", "value": "5.1", "confidence": 0.9}]}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path, text=text)
    assert any("Glucose" in r and "not found on one OCR line" in r for r in out.review_reasons)


def test_located_value_is_the_first_number_after_the_name(tmp_path):
    text = "Patient: J R\nTSH | 1.34 mIU/L | (0.40 - 4.00)\nFerritin | < 5 ug/L\n"
    ext = {"document_type": "lab_report", "patient": {"name": "J R"},
           "observations": [{"name": "TSH", "value": "0.40", "confidence": 0.9},     # the range, not the result
                            {"name": "Ferritin", "value": "<5", "confidence": 0.9}]}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path, text=text)
    assert any("TSH" in r for r in out.review_reasons)
    assert not any("Ferritin" in r for r in out.review_reasons)
    assert out.extraction["observations"][1]["evidence"]["start"] == text.index("Ferritin")


def test_unquoted_repeated_rows_are_placed_in_document_order(tmp_path):
    text = "Patient: J R\nGlucose 5.5 mmol/L\nOther\nGlucose 5.5 mmol/L\n"
    ext = {"document_type": "lab_report", "patient": {"name": "J R"},
           "observations": [{"name": "Glucose", "value": "5.5", "confidence": 0.9}] * 2}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path, text=text)
    first, second = (o["evidence"]["start"] for o in out.extraction["observations"])
    assert (first, second) == (text.index("Glucose"), text.rindex("Glucose"))
    assert any("2 matching lines" in w for w in out.warnings)


def test_unquoted_condition_is_located_by_its_text(tmp_path):
    text = "Discharge summary\nPatient: J R\nHypertension, on treatment\n"
    ext = {"document_type": "discharge_summary", "patient": {"name": "J R"},
           "conditions": [{"text": "hypertension", "confidence": 0.9}, {"text": "Asthma", "confidence": 0.9}]}
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path, text=text)
    htn, asthma = out.extraction["conditions"]
    assert htn["evidence"]["start"] == text.index("Hypertension")
    assert asthma.get("evidence") is None
    assert any("Asthma" in r and "its name not found" in r for r in out.review_reasons)


def test_classifier_fallback_sends_to_review(tmp_path):
    out = _run(make_pipeline(FakeLLM(LAB_EXTRACTION, classify_status=500)), tmp_path)
    assert any("keyword fallback" in r for r in out.review_reasons)


def test_schema_constraint_dropped_sends_to_review(tmp_path):
    out = _run(make_pipeline(FakeLLM(LAB_EXTRACTION, fail_schema_with=400)), tmp_path)
    assert any("constraint was dropped" in r for r in out.review_reasons)


def test_truncated_input_sends_to_review(tmp_path):
    text = _lab_lines(400)
    ext = lambda user: _echo_extraction(user)  # noqa: E731
    out = _run(make_pipeline(FakeLLM(ext), max_chunks=1), tmp_path, text=text)
    assert any("input truncated" in r for r in out.review_reasons)


def test_ambiguous_date_in_document_sends_to_review(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["patient"]["dob"] = "03/04/1980"
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert any("ambiguous" in r for r in out.review_reasons)
    patient = next(e["resource"] for e in out.bundle["entry"] if e["resource"]["resourceType"] == "Patient")
    assert "birthDate" not in patient


def test_low_confidence_still_sends_to_review(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"][0]["confidence"] = 0.3
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert "low-confidence extraction" in out.review_reasons


def test_negated_condition_in_document_is_not_a_condition(tmp_path):
    text = "Discharge summary\nNo evidence of diabetes\nHypertension\n"
    ext = {"document_type": "discharge_summary", "patient": {"name": "J R"}, "conditions": [
        {"text": "diabetes", "confidence": 0.9, "evidence": ev("No evidence of diabetes")},
        {"text": "Hypertension", "confidence": 0.9, "evidence": ev("Hypertension")}]}
    out = _run(make_pipeline(FakeLLM(ext, classification={"doc_type": "discharge_summary", "confidence": 0.9})), tmp_path, text=text)
    conds = [e["resource"] for e in out.bundle["entry"] if e["resource"]["resourceType"] == "Condition"]
    assert [c["code"]["text"] for c in conds] == ["Hypertension"]


# ------------------------------------------- default-path problems (P0-8) fixed

def test_same_document_gives_identical_bundle_ids_and_put_requests(tmp_path):
    a = _run(make_pipeline(FakeLLM(LAB_EXTRACTION)), tmp_path, patient_id="pat-9")
    b = _run(make_pipeline(FakeLLM(LAB_EXTRACTION, summary="A different summary")), tmp_path, patient_id="pat-9")
    ids = lambda o: [(e["resource"]["resourceType"], e["resource"]["id"], e["request"]) for e in o.bundle["entry"]]  # noqa: E731
    assert ids(a) == ids(b)
    assert all(e["request"]["method"] == "PUT" for e in a.bundle["entry"])


def test_supplied_patient_id_is_used_for_every_clinical_resource(tmp_path):
    out = _run(make_pipeline(FakeLLM(LAB_EXTRACTION)), tmp_path, patient_id="pat-9")
    resources = [e["resource"] for e in out.bundle["entry"]]
    assert not any(r["resourceType"] == "Patient" for r in resources)
    for r in resources:
        if r["resourceType"] in {"Observation", "DiagnosticReport"}:
            assert r["subject"] == {"reference": "Patient/pat-9"}
        if r["resourceType"] == "Composition":
            assert r["subject"] == [{"reference": "Patient/pat-9"}]
    assert out.validation_ok, out.validation_errors


# -------------------------------------------------- resolver and provenance

def test_resolver_sets_subject_patient_and_encounter_refs():
    res = [{"resourceType": "Observation", "id": "o"}, {"resourceType": "AllergyIntolerance", "id": "a"},
           {"resourceType": "Condition", "id": "c", "subject": {"reference": "Patient/keep"}}]
    out = ReferenceResolver("p1", "e1").apply(res)
    assert out[0]["subject"] == {"reference": "urn:uuid:p1"} and out[0]["encounter"] == {"reference": "urn:uuid:e1"}
    assert out[1]["patient"] == {"reference": "urn:uuid:p1"}
    assert out[2]["subject"] == {"reference": "Patient/keep"}


def test_resolver_bundle_uses_put_with_fullurl_and_can_skip_patient():
    res = [{"resourceType": "Patient", "id": "p"}, {"resourceType": "Observation", "id": "o"}]
    bundle = ReferenceResolver.to_bundle(res, should_skip_patient=True)
    assert [e["resource"]["resourceType"] for e in bundle["entry"]] == ["Observation"]
    assert bundle["entry"][0]["fullUrl"] == "urn:uuid:o" and bundle["entry"][0]["request"] == {"method": "PUT", "url": "Observation/o"}


def test_provenance_targets_every_resource_with_stable_id_and_validates():
    res = [{"resourceType": "Observation", "id": "o1"}, {"resourceType": "Condition", "id": "c1"}]
    prov = build_provenance(res, "h" * 64, "PaddleOCR", "model-x", patient_id="p1")
    again = build_provenance(res, "h" * 64, "PaddleOCR", "model-x", patient_id="p1")
    assert [p["id"] for p in prov] == [p["id"] for p in again]
    assert [p["target"][0]["reference"] for p in prov] == ["urn:uuid:o1", "urn:uuid:c1"]
    assert prov[0]["patient"] == {"reference": "Patient/p1"}
    bundle = {"resourceType": "Bundle", "type": "transaction", "entry": [{"resource": p} for p in prov]}
    assert FhirValidator(SCHEMA).validate_bundle(bundle).ok


# ------------------------------------------------ orchestrator and configuration

def test_structured_pipeline_is_the_default_and_legacy_is_a_flag(monkeypatch):
    from gateway.config import GatewaySettings
    monkeypatch.delenv("DOC2FHIR_STRUCTURED_PIPELINE_ENABLED", raising=False)
    assert GatewaySettings().structured_pipeline_enabled is True
    assert GatewaySettings.from_env().structured_pipeline_enabled is True
    monkeypatch.setenv("DOC2FHIR_STRUCTURED_PIPELINE_ENABLED", "false")
    assert GatewaySettings.from_env().structured_pipeline_enabled is False


def test_llm_context_is_configurable(monkeypatch):
    from gateway.config import GatewaySettings
    monkeypatch.setenv("DOC2FHIR_LLM_CONTEXT_TOKENS", "4096")
    assert GatewaySettings.from_env().llm_context_tokens == 4096


def test_attached_binary_and_document_reference_ids_are_idempotent(tmp_path):
    from gateway.orchestrator import JobOrchestrator

    def attach():
        bundle = {"resourceType": "Bundle", "type": "transaction", "entry": []}
        return JobOrchestrator._attach_pdf_to_bundle(bundle, str(_doc(tmp_path)), "scan.pdf", patient_id="p", doc_hash="abc")

    a, b = attach(), attach()
    ids = lambda bun: [(e["resource"]["resourceType"], e["resource"]["id"], e["fullUrl"]) for e in bun["entry"]]  # noqa: E731
    assert ids(a) == ids(b)


# ------------------------------------------------------------- quote check and the ungrounded policy

def test_quoted_row_with_another_value_is_relocated_or_flagged(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"][0]["value"] = "12"                       # quotes the Hb row, reports another number
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert any("Hemoglobin" in r and "not in its quote" in r for r in out.review_reasons)

    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"][1]["evidence"] = ev("WBC")               # quote without the value: found on the WBC line
    out = _run(make_pipeline(FakeLLM(ext)), tmp_path)
    assert out.review_reasons == []
    assert any("value not in its quote; located by name and value" in w for w in out.warnings)


def test_drop_policy_removes_ungrounded_items_and_keeps_the_job(tmp_path):
    ext = copy.deepcopy(LAB_EXTRACTION)
    ext["observations"].append({"name": "Platelet Count", "value": "250", "confidence": 0.9})   # not in the document
    pipe = make_pipeline(FakeLLM(ext))
    pipe.ungrounded_policy = "drop"
    out = _run(pipe, tmp_path)
    assert out.review_reasons == [] and out.review_required is False
    assert [o["name"] for o in out.extraction["observations"]] == ["Hemoglobin", "WBC"]
    obs = [e["resource"] for e in out.bundle["entry"] if e["resource"]["resourceType"] == "Observation"]
    assert len(obs) == 2
    assert any("dropped 1 item(s)" in w and "Platelet Count" in w for w in out.warnings)


def test_review_policy_is_the_default_and_unknown_policies_are_refused():
    from gateway.structured_pipeline import StructuredPipeline
    assert make_pipeline(FakeLLM(LAB_EXTRACTION)).ungrounded_policy == "review"
    with pytest.raises(ValueError):
        StructuredPipeline(None, None, None, None, None, ungrounded_policy="ignore")
