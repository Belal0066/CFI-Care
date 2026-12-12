from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from .intermediate_schema import DocumentClassification, DocumentType

logger = logging.getLogger(__name__)


def _extract_json_block(text: str) -> str:
    if not text:
        return ""
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        return match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1].strip()
    return text.strip()


def _parse_json_document(text: str) -> dict[str, Any]:
    candidate = _extract_json_block(text)
    if not candidate:
        raise ValueError("empty JSON payload")

    def balanced_slice(source: str, open_char: str, close_char: str) -> str | None:
        start = source.find(open_char)
        if start < 0:
            return None
        depth = 0
        in_string = False
        escape = False
        for idx in range(start, len(source)):
            ch = source[idx]
            if in_string:
                if escape:
                    escape = False
                    continue
                if ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
                continue
            if ch == open_char:
                depth += 1
            elif ch == close_char:
                depth -= 1
                if depth == 0:
                    return source[start : idx + 1]
        return None

    obj_slice = balanced_slice(candidate, "{", "}")
    if obj_slice:
        try:
            obj = json.loads(obj_slice)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    arr_slice = balanced_slice(candidate, "[", "]")
    if arr_slice:
        try:
            obj = json.loads(arr_slice)
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                return obj[0]
        except json.JSONDecodeError:
            pass

    # final fallback: standard parse if the payload is already clean
    obj = json.loads(candidate)
    if not isinstance(obj, dict):
        raise ValueError(f"Classifier JSON must be an object, got {type(obj).__name__}")
    return obj


def _heuristic_classification(clean_text: str) -> DocumentClassification:
    text = clean_text.lower()
    if any(token in text for token in ["prescription", "rx", "sig:", "take one", "tablet", "capsule"]):
        doc_type = DocumentType.PRESCRIPTION
        rationale = "keyword fallback: prescription-like language"
    elif any(token in text for token in ["wbc", "rbc", "hemoglobin", "platelet", "glucose", "lab", "reference range"]):
        doc_type = DocumentType.LAB_REPORT
        rationale = "keyword fallback: lab-like language"
    elif any(token in text for token in ["discharge", "admission", "hospital course", "follow-up"]):
        doc_type = DocumentType.DISCHARGE_SUMMARY
        rationale = "keyword fallback: discharge-summary language"
    elif any(token in text for token in ["x-ray", "ct ", "mri", "ultrasound", "radiology", "impression"]):
        doc_type = DocumentType.RADIOLOGY_REPORT
        rationale = "keyword fallback: radiology-like language"
    elif any(token in text for token in ["vaccine", "vaccination", "immunization", "covid-19", "influenza"]):
        doc_type = DocumentType.VACCINATION_RECORD
        rationale = "keyword fallback: vaccination-like language"
    else:
        doc_type = DocumentType.CLINICAL_NOTE
        rationale = "keyword fallback: default clinical note"
    return DocumentClassification(doc_type=doc_type, confidence=0.25, rationale=rationale)


CLASSIFIER_SAMPLE_HEAD = 2400
CLASSIFIER_SAMPLE_TAIL = 800


class DocumentTypeClassifier:
    def __init__(
        self,
        base_url: str,
        model_name: str = "default",
        timeout_sec: int = 120,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.timeout_sec = timeout_sec
        self.transport = transport
        self.deadline: float | None = None
        # Set on every classify() so the pipeline can gate on them.
        self.last_fallback = False
        self.last_fallback_reason: str | None = None
        self.last_notes: list[str] = []

    def _sample(self, clean_text: str) -> str:
        """Head and tail of long text. Classifying a document needs its type markers,
        not every line, but the sampling is reported rather than silent."""
        limit = CLASSIFIER_SAMPLE_HEAD + CLASSIFIER_SAMPLE_TAIL
        if len(clean_text) <= limit:
            return clean_text
        self.last_notes.append(
            f"classifier saw the first {CLASSIFIER_SAMPLE_HEAD} and last {CLASSIFIER_SAMPLE_TAIL} "
            f"of {len(clean_text)} characters"
        )
        return clean_text[:CLASSIFIER_SAMPLE_HEAD] + "\n[...]\n" + clean_text[-CLASSIFIER_SAMPLE_TAIL:]

    def classify(self, clean_text: str) -> DocumentClassification:
        self.last_fallback = False
        self.last_fallback_reason = None
        self.last_notes = []
        finish_reason = None
        url = f"{self.base_url}/v1/chat/completions"
        system = (
            "You are a document classification assistant. "
            "Classify the OCR text into one of: prescription, lab_report, discharge_summary, "
            "radiology_report, clinical_note, vaccination_record. "
            "Return ONLY a JSON object with keys: doc_type, confidence, rationale."
        )
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": self._sample(clean_text)},
            ],
            "temperature": 0.0,
            "max_tokens": 300,
        }

        try:
            timeout = float(self.timeout_sec)
            if self.deadline is not None:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("classification exceeded its stage deadline")
                timeout = min(timeout, remaining)
            with httpx.Client(timeout=timeout, transport=self.transport) as client:
                response = client.post(url, json=payload)
                response.raise_for_status()

            result = response.json()
            choice = result.get("choices", [{}])[0]
            finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
            message = choice.get("message", {}) if isinstance(choice, dict) else {}
            content = message.get("content", "") or message.get("reasoning_content", "") or choice.get("text", "") or ""
            raw_json = _extract_json_block(content)
            if not raw_json:
                raise ValueError(f"Classifier returned empty content: {result!r}")
            data = _parse_json_document(raw_json)
            doc_type = DocumentType(data.get("doc_type", DocumentType.CLINICAL_NOTE))
            confidence = float(data.get("confidence", 0.0))
            rationale = data.get("rationale")
            return DocumentClassification(doc_type=doc_type, confidence=confidence, rationale=rationale)
        except TimeoutError:
            raise
        except Exception as exc:
            # The cause is kept and logged: a silent fallback hid that Gemma-4 thinking
            # left every answer empty (finish_reason=length) on the L4 smoke.
            self.last_fallback = True
            self.last_fallback_reason = f"{type(exc).__name__}: {str(exc)[:200]}" + (
                f"; finish_reason={finish_reason}" if finish_reason else "")
            logger.warning("classifier fell back to keywords: %s", self.last_fallback_reason)
            return _heuristic_classification(clean_text)
