"""Fakes for the structured path: an in-process fake of the llama.cpp
/v1/chat/completions endpoint (httpx.MockTransport). No model, no network."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import httpx

from gateway.doc_classifier import DocumentTypeClassifier
from gateway.fhir_validator import FhirValidator
from gateway.safety_logger import SafetyLogger
from gateway.structured_extractor import StructuredExtractor
from gateway.structured_pipeline import StructuredPipeline
from gateway.terminology_client import TerminologyClient

SCHEMA = Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR" / "Mapper" / "schemas" / "r5" / "fhir.schema.json"


def completion(content: Any, finish_reason: str = "stop") -> httpx.Response:
    text = content if isinstance(content, str) else json.dumps(content)
    return httpx.Response(200, json={"choices": [{"finish_reason": finish_reason, "message": {"content": text}}]})


class FakeLLM:
    """Routes by the system prompt. `extraction` is a dict or a callable(user_text) -> dict."""

    def __init__(self, extraction: dict | Callable[[str], dict], classification: dict | None = None,
                 summary: str = "Summary", fail_schema_with: int | None = None, classify_status: int = 200):
        self.extraction = extraction
        self.classification = classification or {"doc_type": "lab_report", "confidence": 0.95, "rationale": "x"}
        self.summary = summary
        self.fail_schema_with = fail_schema_with
        self.classify_status = classify_status
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        self.requests.append(payload)
        system = payload["messages"][0]["content"]
        user = payload["messages"][-1]["content"]
        if "classification assistant" in system:
            if self.classify_status != 200:
                return httpx.Response(self.classify_status, json={})
            return completion(self.classification)
        if "clinical summarizer" in system:
            return completion({"summary": self.summary})
        if self.fail_schema_with and "response_format" in payload:
            return httpx.Response(self.fail_schema_with, json={})
        data = self.extraction(user) if callable(self.extraction) else self.extraction
        return completion(data)

    def of_kind(self, marker: str) -> list[dict]:
        return [r for r in self.requests if marker in r["messages"][0]["content"]]

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def make_pipeline(llm: FakeLLM, **extractor_kw) -> StructuredPipeline:
    return StructuredPipeline(
        classifier=DocumentTypeClassifier("http://fake", transport=llm.transport),
        extractor=StructuredExtractor("http://fake", transport=llm.transport, **extractor_kw),
        validator=FhirValidator(SCHEMA),
        terminology=TerminologyClient(base_url=None, api_key=None),
        safety_logger=SafetyLogger(__import__("logging").getLogger("df-test")),
    )


def ev(text: str) -> dict:
    return {"text": text, "start": 0, "end": len(text)}


LAB_TEXT = (
    "Patient: Jane Roe\nDOB: 1980-02-03\nSex: F\nDate: 2024-03-04\n"
    "Hemoglobin 13.5 g/dL 12-16\nWBC 4,5 10^3/uL 4-11\n"
)

LAB_EXTRACTION = {
    "document_type": "lab_report",
    "patient": {"name": "Jane Roe", "dob": "1980-02-03", "gender": "F"},
    "encounter": {"date": "2024-03-04"},
    "observations": [
        {"name": "Hemoglobin", "value": "13.5", "unit": "g/dL", "confidence": 0.95, "evidence": ev("Hemoglobin 13.5 g/dL 12-16")},
        {"name": "WBC", "value": "4,5", "unit": "10^3/uL", "confidence": 0.95, "evidence": ev("WBC 4,5 10^3/uL 4-11")},
    ],
}
