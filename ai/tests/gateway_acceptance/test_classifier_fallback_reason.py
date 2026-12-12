"""A classifier fallback records and logs why (LR-L12, found on the L4 smoke 2026-12-12)."""
import json
import logging
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway.doc_classifier import DocumentTypeClassifier  # noqa: E402


def _llm(content, finish="stop"):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"finish_reason": finish,
                                                      "message": {"role": "assistant", "content": content}}]})
    return httpx.MockTransport(handler)


def test_empty_answer_after_thinking_is_explained(caplog):
    clf = DocumentTypeClassifier("http://fake", transport=_llm("", finish="length"))
    with caplog.at_level(logging.WARNING):
        result = clf.classify("GLUCOSE | 91 | | mg/dL | 70 - 99\nHEMOGLOBIN A1C | 5.7")
    assert clf.last_fallback and result.doc_type is not None
    assert "finish_reason=length" in clf.last_fallback_reason
    assert "classifier fell back to keywords" in caplog.text


def test_good_answer_has_no_fallback_reason():
    body = json.dumps({"doc_type": "lab_report", "confidence": 0.98, "rationale": "tests table"})
    clf = DocumentTypeClassifier("http://fake", transport=_llm(body))
    assert clf.classify("GLUCOSE 91").doc_type.value == "lab_report"
    assert not clf.last_fallback and clf.last_fallback_reason is None
