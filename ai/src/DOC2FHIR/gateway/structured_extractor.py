from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

from .intermediate_schema import DocumentType, IntermediateExtraction, intermediate_schema_json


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

    decoder = json.JSONDecoder()
    for start in (0, candidate.find("{"), candidate.find("[")):
        if start < 0:
            continue
        try:
            obj, _ = decoder.raw_decode(candidate[start:].lstrip())
            if isinstance(obj, dict):
                return obj
            if isinstance(obj, list) and obj:
                first = obj[0]
                if isinstance(first, dict):
                    return first
        except json.JSONDecodeError:
            continue

    obj = json.loads(candidate)
    if not isinstance(obj, dict):
        raise ValueError(f"Structured JSON must be an object, got {type(obj).__name__}")
    return obj


def _build_extraction_prompt(doc_type: DocumentType) -> str:
    profile = {
        DocumentType.LAB_REPORT: "observations-heavy",
        DocumentType.PRESCRIPTION: "medication-heavy",
        DocumentType.RADIOLOGY_REPORT: "diagnostic-report-heavy",
        DocumentType.DISCHARGE_SUMMARY: "condition-heavy",
        DocumentType.CLINICAL_NOTE: "general",
        DocumentType.VACCINATION_RECORD: "immunization-heavy",
    }[doc_type]
    return (
        "Extract into the intermediate schema only. Do not produce FHIR. "
        "Use null for missing data. Always include evidence span offsets when text is present. "
        "Copy values exactly as printed; never convert or guess a date, number or unit. "
        "Set `encounter.date` to the specimen collection date printed in the report header, "
        "exactly as printed (e.g. '06/18/2026 07:25'); leave an observation's `effective_date` null "
        "unless that row prints its own date. "
        "For each observation row: "
        "  - `value` = the numeric result ONLY as a string, e.g. '1.1'. Never include units or flags in `value`. "
        "  - `unit` = the unit string only, e.g. 'mg/dL'. "
        "  - `interpretation` = the abnormality flag only: 'H', 'L', or 'N'. "
        "  - `reference_range_low` and `reference_range_high` = lower and upper bounds as numeric strings. "
        "  - `confidence` = your confidence in the extraction, 0.0-1.0. "
        "Example: result '1.1 mg/dL (H)' -> value='1.1', unit='mg/dL', interpretation='H'. "
        "For each condition set `assertion`: 'absent' for negated findings ('no evidence of', 'denies'), "
        "'family' for a relative's condition, 'possible' for suspected ones, else 'present'. "
        "For each medication set `status` only if the document states it (active, stopped, completed). "
        "For each allergy fill `reaction` and `severity` if printed. "
        f"Profile: {profile}."
    )


# Rough, deliberately conservative estimate: clinical text with numbers and units
# tokenises worse than prose, so 3 characters per token rather than 4.
CHARS_PER_TOKEN = 3
PROMPT_OVERHEAD_TOKENS = 450  # system message + instructions + chat template
OUTPUT_RESERVE_TOKENS = 1000
MIN_OUTPUT_TOKENS = 256
# Upper bound on one extraction answer. Only binds when the context has room: with a 2048-token
# request context the room is smaller anyway. 2400 cut off reports with ~45 tests in an
# 8192-token context, which then cost a wasted call plus a split.
MAX_EXTRACTION_OUTPUT_TOKENS = 6144
MAX_SPLIT_DEPTH = 4  # a truncated chunk is halved up to 4 times (1/16 of it) before failing
MIN_SPLIT_CHARS = 150  # about two flattened table rows


def estimate_tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def _chunk_text(text: str, max_chars: int) -> list[str]:
    """Split on line boundaries into pieces of at most `max_chars` (hard split for longer lines)."""
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines(keepends=True):
        while len(line) > max_chars:
            if current:
                chunks.append("".join(current))
                current, size = [], 0
            chunks.append(line[:max_chars])
            line = line[max_chars:]
        if size + len(line) > max_chars and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)
    if current:
        chunks.append("".join(current))
    return [c for c in chunks if c.strip()]


class _OutputTruncated(ValueError):
    """The model hit max_tokens (finish_reason == "length")."""


def merge_extractions(parts: list[IntermediateExtraction], doc_type: DocumentType) -> IntermediateExtraction:
    merged = IntermediateExtraction(document_type=doc_type)
    for part in parts:
        for name in ("name", "dob", "gender", "patient_id"):
            if not getattr(merged.patient, name) and getattr(part.patient, name):
                setattr(merged.patient, name, getattr(part.patient, name))
        for name in ("date", "facility"):
            if not getattr(merged.encounter, name) and getattr(part.encounter, name):
                setattr(merged.encounter, name, getattr(part.encounter, name))
        merged.conditions.extend(part.conditions)
        merged.medications.extend(part.medications)
        merged.observations.extend(part.observations)
        merged.allergies.extend(part.allergies)
        merged.procedures.extend(part.procedures)
        merged.unmapped_sections.extend(part.unmapped_sections)
    return merged


class StructuredExtractor:
    def __init__(
        self,
        base_url: str,
        model_name: str = "default",
        timeout_sec: int = 120,
        output_mode: str = "auto",
        context_tokens: int = 2048,
        max_chunks: int = 12,
        transport: httpx.BaseTransport | None = None,
    ):
        """
        `context_tokens` is the context available to ONE request: the llama.cpp
        `--ctx-size` divided by `--parallel` (the committed example config is
        4096 / 2 = 2048). Prompt plus completion must fit in it.
        `deadline` (a time.monotonic() value) is set by the pipeline so client
        timeouts never outlive the stage timeout.
        """
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.timeout_sec = timeout_sec
        self.output_mode = output_mode
        self.context_tokens = context_tokens
        self.max_chunks = max_chunks
        self.transport = transport
        self.deadline: float | None = None
        self.last_review_reasons: list[str] = []
        self.last_notes: list[str] = []

    @property
    def chunk_chars(self) -> int:
        tokens = self.context_tokens - PROMPT_OVERHEAD_TOKENS - OUTPUT_RESERVE_TOKENS
        return max(600, tokens * CHARS_PER_TOKEN)

    def _client(self) -> httpx.Client:
        timeout = float(self.timeout_sec)
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("structured extraction exceeded its stage deadline")
            timeout = min(timeout, remaining)
        return httpx.Client(timeout=timeout, transport=self.transport)

    def _max_tokens(self, prompt_text: str, wanted: int) -> int:
        available = self.context_tokens - estimate_tokens(prompt_text) - PROMPT_OVERHEAD_TOKENS // 3
        return max(MIN_OUTPUT_TOKENS, min(wanted, available))

    def extract(self, clean_text: str, doc_type: DocumentType) -> IntermediateExtraction:
        """Extract the whole document, chunking it so no text is silently dropped."""
        self.last_review_reasons = []
        self.last_notes = []
        chunks = _chunk_text(clean_text, self.chunk_chars)
        if len(chunks) > self.max_chunks:
            kept = chunks[: self.max_chunks]
            done = sum(len(c) for c in kept)
            self.last_review_reasons.append(
                f"input truncated: {done} of {len(clean_text)} characters were extracted "
                f"({len(chunks)} chunks needed, limit {self.max_chunks})"
            )
            chunks = kept
        if len(chunks) > 1:
            self.last_notes.append(f"document extracted in {len(chunks)} chunks")
        parts = [self._extract_chunk(chunk, doc_type) for chunk in chunks] or [
            self._extract_chunk(clean_text, doc_type)
        ]
        return merge_extractions(parts, doc_type)

    def _extract_chunk(self, chunk: str, doc_type: DocumentType, depth: int = 0) -> IntermediateExtraction:
        try:
            return self._call_extract(chunk, doc_type)
        except _OutputTruncated:
            # Dense table text (flattened OCR tables) needs more halving than prose before
            # one chunk's observations fit the output budget; give up only on a few rows.
            if depth >= MAX_SPLIT_DEPTH or len(chunk) < MIN_SPLIT_CHARS:
                raise ValueError(
                    "LLM output truncated at max_tokens even for a small chunk. "
                    "Increase the server context or reduce the input."
                )
            pieces = _chunk_text(chunk, max(200, len(chunk) // 2 + 1))
            self.last_notes.append(f"chunk of {len(chunk)} characters split after a truncated output")
            return merge_extractions([self._extract_chunk(piece, doc_type, depth + 1) for piece in pieces], doc_type)

    def _call_extract(self, chunk: str, doc_type: DocumentType, retry: bool = False) -> IntermediateExtraction:
        schema = intermediate_schema_json()
        prompt = _build_extraction_prompt(doc_type)
        url = f"{self.base_url}/v1/chat/completions"
        user_content = prompt + "\n\n" + chunk

        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": "You output ONLY JSON for the intermediate schema. Do not output FHIR."},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.0,
            "max_tokens": self._max_tokens(user_content, MAX_EXTRACTION_OUTPUT_TOKENS),
        }

        if self.output_mode in {"json_schema", "auto"}:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "intermediate", "schema": schema}}

        with self._client() as client:
            response = client.post(url, json=payload)
            if response.status_code >= 400 and self.output_mode == "auto" and "response_format" in payload:
                payload.pop("response_format", None)
                reason = (
                    f"structured-output constraint was dropped after HTTP {response.status_code}; "
                    "the extraction is unconstrained"
                )
                if reason not in self.last_review_reasons:
                    self.last_review_reasons.append(reason)
                response = client.post(url, json=payload)
            response.raise_for_status()

        result = response.json()
        choice = result.get("choices", [{}])[0]
        finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        message = choice.get("message", {}) if isinstance(choice, dict) else {}
        content = message.get("content", "") or message.get("reasoning_content", "") or choice.get("text", "") or ""

        if finish_reason == "length":
            raise _OutputTruncated(f"LLM output truncated at {payload.get('max_tokens', '?')} max_tokens")

        raw_json = _extract_json_block(content)
        if not raw_json:
            raise ValueError(f"Structured extractor returned empty content: {result!r}")
        data = _parse_json_document(raw_json)

        try:
            return IntermediateExtraction.model_validate(data)
        except Exception:
            if retry:
                raise
            return self._call_extract(chunk, doc_type, retry=True)

    def summarize(self, extraction: IntermediateExtraction) -> str | None:
        extraction_json = extraction.model_dump_json(indent=2)
        prompt = (
            "Given the following structured clinical data extracted from a medical report, "
            "write a single-line clinical insight summarizing the key findings.\n\n"
            f"{extraction_json}\n\n"
            "Respond with a JSON object: {\"summary\": \"<your insight here>\"}"
        )
        summary_schema = {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        }
        url = f"{self.base_url}/v1/chat/completions"
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": "You are a clinical summarizer. Output JSON only."},
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_schema", "json_schema": {"name": "summary", "schema": summary_schema}},
            "temperature": 0.1,
            "max_tokens": 500,
        }
        try:
            with self._client() as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
            result = resp.json()
            choice = result.get("choices", [{}])[0]
            message = choice.get("message", {}) if isinstance(choice, dict) else {}
            content = (message.get("content") or "").strip()
            if content:
                data = json.loads(content)
                summary = data.get("summary", "").strip()
                if summary:
                    return summary
                logger.warning("summarize: LLM returned no summary key in %s", content)
                return None
            reasoning = (message.get("reasoning_content") or "").strip()
            if reasoning:
                logger.warning("summarize: content empty, reasoning present (%d chars)", len(reasoning))
            else:
                logger.warning("summarize: both content and reasoning_content empty")
            return None
        except Exception as exc:
            logger.warning("summarize failed: %s: %s", type(exc).__name__, exc)
            return None
