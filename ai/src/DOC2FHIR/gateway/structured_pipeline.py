from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from .doc_classifier import DocumentTypeClassifier
from .fhir_mapper import MappingContext, map_to_fhir
from .fhir_validator import FhirValidator
from .intermediate_schema import EvidenceSpan, IntermediateDocument
from .ocr_normalizer import ground_evidence_span, normalize_ocr_output
from .provenance_builder import build_provenance
from .reference_resolver import ReferenceResolver
from .safety_logger import SafetyLogger
from .structured_extractor import StructuredExtractor
from .terminology_client import TerminologyClient


@dataclass
class StructuredPipelineOutput:
    bundle: dict[str, Any]
    normalized: dict[str, Any]
    classification: dict[str, Any]
    extraction: dict[str, Any]
    review_required: bool
    warnings: list[str]
    validation_ok: bool
    validation_errors: list[str]
    # Every reason the job must go to human review. Non-empty means NEEDS_REVIEW.
    review_reasons: list[str] = field(default_factory=list)
    # Seconds per step (normalize, classify, extract, summarize, assemble, validate).
    stage_timings: dict[str, float] = field(default_factory=dict)


class StructuredPipelineError(RuntimeError):
    pass


def _hash_file(path: Path) -> str:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest()


def _confidence_policy(extraction: IntermediateDocument) -> tuple[bool, list[str]]:
    review_required = False
    warnings: list[str] = []

    def inspect(label: str, confidence: float, text: str | None) -> None:
        nonlocal review_required
        if confidence < 0.6:
            review_required = True
            warnings.append(f"{label} low confidence: {text}")
        elif confidence < 0.9:
            warnings.append(f"{label} warning confidence: {text}")

    for cond in extraction.conditions or []:
        inspect("condition", getattr(cond, "confidence", 0.0), getattr(cond, "text", None))
    for med in extraction.medications or []:
        inspect("medication", getattr(med, "confidence", 0.0), getattr(med, "name", None))
    for obs in extraction.observations or []:
        inspect("observation", getattr(obs, "confidence", 0.0), getattr(obs, "name", None) or getattr(obs, "text", None))
    # allergies and procedures may not exist in the IntermediateDocument model
    for allergy in getattr(extraction, "allergies", []) or []:
        inspect("allergy", getattr(allergy, "confidence", 0.0), getattr(allergy, "text", None))
    for proc in getattr(extraction, "procedures", []) or []:
        inspect("procedure", getattr(proc, "confidence", 0.0), getattr(proc, "text", None))

    return review_required, warnings


def _iter_entities_with_evidence(extraction: IntermediateDocument):
    for field in ("conditions", "medications", "observations", "allergies", "procedures"):
        for item in getattr(extraction, field, None) or []:
            yield item


def _ground_extraction_evidence(
    extraction: IntermediateDocument,
    layout_blocks: list[dict[str, Any]],
    clean_text: str,
) -> tuple[list[str], list[str], list[tuple[str, Any]]]:
    """
    Overwrites each entity's evidence.start/end/page/bbox with values
    deterministically grounded in the OCR text and layout blocks, in place of
    whatever the LLM reported (it cannot know real offsets). evidence.text,
    the LLM's own quote, is left untouched.

    An entity the LLM gave no quote for is located deterministically instead: the
    first OCR line holding both its name and (for an observation) its value, see
    _locate_unquoted. Small models rarely quote, so without this every job would
    go to review; with it, a value that is not printed next to its name still does.

    A quoted observation must also have its value inside its quote; if it does not,
    it is located by name and value like an unquoted one (a model can quote the
    right row and still report another number).

    Returns (ungrounded, notes, ungrounded_items): labels of entities whose evidence
    is missing or cannot be found in the OCR text, notes on entities whose evidence
    text occurs several times and was placed by document order (plus a count of
    entities located without a quote), and the (field, item) pairs of the
    ungrounded entities, for the caller's policy (review the job, or drop them).
    Entities of one type are listed in document order, so each starts searching
    after the previous one and never reuses an occurrence another entity claimed.
    """
    ungrounded: list[str] = []
    ambiguous: list[str] = []
    bad: list[tuple[str, Any]] = []
    located = 0
    for field_name in ("conditions", "medications", "observations", "allergies", "procedures"):
        claimed: set[int] = set()
        cursor = 0
        for item in getattr(extraction, field_name, None) or []:
            label = f"{field_name[:-1]} {getattr(item, 'name', None) or getattr(item, 'text', None)!r}"
            evidence = getattr(item, "evidence", None)
            if evidence is None or not (evidence.text or "").strip():
                found = _locate_unquoted(item, field_name, layout_blocks, clean_text, cursor, claimed)
                if found is None:
                    what = "name and value" if field_name == "observations" and _value_of(item) else "name"
                    ungrounded.append(f"{label}: no evidence quoted, and its {what} not found on one OCR line")
                    bad.append((field_name, item))
                    continue
                item.evidence, rows = found
                cursor = item.evidence.start
                located += 1
                if rows > 1:
                    ambiguous.append(f"{label}: located by name and value; {rows} matching lines, placed by document order")
                continue
            grounded = ground_evidence_span(
                evidence.text, layout_blocks, clean_text,
                start_hint=evidence.start, min_start=cursor, claimed=claimed,
            )
            if grounded is None:
                ungrounded.append(f"{label}: evidence {evidence.text[:40]!r} not found in the OCR text")
                bad.append((field_name, item))
                continue
            value = _value_of(item) if field_name == "observations" else ""
            vpat = _value_pattern(value) if value else None
            name_pat = _term_pattern(str(getattr(item, "name", None) or ""))
            if vpat is not None and (name_pat is None or _row_match(
                    clean_text[grounded["start"]:grounded["end"]], name_pat, value, vpat) is None):
                claimed.discard(grounded["start"])
                found = _locate_unquoted(item, field_name, layout_blocks, clean_text, cursor, claimed)
                if found is None:
                    ungrounded.append(f"{label}: value {value!r} is not in its quote, nor on one OCR line with its name")
                    bad.append((field_name, item))
                    continue
                item.evidence, _ = found
                cursor = item.evidence.start
                ambiguous.append(f"{label}: value not in its quote; located by name and value")
                continue
            evidence.start = grounded["start"]
            evidence.end = grounded["end"]
            cursor = grounded["start"]
            if grounded["page"] is not None:
                evidence.page = grounded["page"]
            if grounded["bbox"] is not None:
                evidence.bbox = grounded["bbox"]
            if grounded["ambiguous"]:
                ambiguous.append(f"{label}: evidence text occurs {grounded['occurrences']} times")
    if located:
        ambiguous.append(f"{located} item(s) had no evidence quote and were located in the OCR text by name and value")
    return ungrounded, ambiguous, bad


def _value_of(item: Any) -> str:
    return str(getattr(item, "value", None) or "").strip()


def _term_pattern(term: str) -> re.Pattern[str] | None:
    """A whole-word, case-insensitive match of `term`, tolerant of whitespace and table-cell separators."""
    tokens = term.replace("|", " ").split()
    if not tokens:
        return None
    return re.compile(r"(?<!\w)" + r"(?:\s|\|)+".join(re.escape(t) for t in tokens) + r"(?!\w)", re.IGNORECASE)


_FIRST_NUMBER = re.compile(r"\d")
_COMPARATORS = "<>≤≥= "


def _value_pattern(value: str) -> re.Pattern[str] | None:
    """A whole-number match of a printed value: '4.5' also matches '4,5', and '5.1' never matches inside '15.12'.
    A leading comparator ('<0.5') is left out, since OCR often splits it off."""
    tokens = (value.lstrip(_COMPARATORS) if any(c.isdigit() for c in value) else value).split()
    if not tokens:
        return None
    body = r"\s+".join("".join("[.,]" if ch in ".," else re.escape(ch) for ch in t) for t in tokens)
    return re.compile(r"(?<![\w.,])" + body + r"(?!\w|[.,]\d)", re.IGNORECASE)


def _row_match(text: str, name_pat: re.Pattern[str], value: str,
               value_pat: re.Pattern[str] | None) -> tuple[int, int] | None:
    """(start, end) in `text` from the name to its value, or None. A numeric value must be the
    first number after the name, so a number from the reference range or another column of the
    row does not count."""
    n = name_pat.search(text)
    if n is None:
        return None
    if value_pat is None:
        return n.start(), n.end()
    if any(c.isdigit() for c in value):
        d = _FIRST_NUMBER.search(text, n.end())
        v = value_pat.match(text, d.start()) if d else None
    else:
        v = value_pat.search(text, n.end())
    return None if v is None else (min(n.start(), v.start()), max(n.end(), v.end()))


def _locate_unquoted(
    item: Any,
    field_name: str,
    layout_blocks: list[dict[str, Any]],
    clean_text: str,
    cursor: int,
    claimed: set[int],
) -> tuple[EvidenceSpan, int] | None:
    """
    Finds evidence for an entity the LLM did not quote: an OCR line holding the
    entity's name and, for an observation with a value, that value too. A numeric
    value must be the first number after the name, so a value taken from the
    reference range or another column of the row is not accepted. The span
    runs from the first to the last of the two on that line. Lines already
    claimed by an earlier entity are skipped, and the first remaining line at or
    after `cursor` wins (entities are listed in document order). Returns the
    evidence and the number of matching lines, or None when no line matches.
    """
    name = getattr(item, "name", None) or getattr(item, "text", None) or ""
    name_pat = _term_pattern(str(name))
    if name_pat is None:
        return None
    value = _value_of(item) if field_name == "observations" else ""
    value_pat = _value_pattern(value) if value else None
    rows: list[tuple[int, int]] = []
    for line in re.finditer(r"[^\n]+", clean_text):
        span = _row_match(line.group(), name_pat, value, value_pat)
        if span is not None:
            rows.append((line.start() + span[0], line.start() + span[1]))
    free = [r for r in rows if r[0] not in claimed]
    if not free:
        return None
    start, end = ([r for r in free if r[0] >= cursor] or free)[0]
    grounded = ground_evidence_span(clean_text[start:end], layout_blocks, clean_text, start_hint=start, claimed=claimed)
    if grounded is None or grounded["start"] != start:   # cannot happen: the span was cut from clean_text
        claimed.add(start)
        grounded = {"start": start, "end": end, "page": None, "bbox": None}
    evidence = EvidenceSpan(text=clean_text[start:end], start=grounded["start"], end=grounded["end"],
                            page=grounded["page"], bbox=grounded["bbox"])
    return evidence, len(rows)


def _extract_ids(resources: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    patient_id = None
    encounter_id = None
    for res in resources:
        if not isinstance(res, dict):
            continue
        if res.get("resourceType") == "Patient" and res.get("id"):
            patient_id = res.get("id")
        if res.get("resourceType") == "Encounter" and res.get("id"):
            encounter_id = res.get("id")
    return patient_id, encounter_id


def _unmapped_sections_basic_resource(
    unmapped_sections: list[str],
    patient_id: str | None = None,
) -> dict[str, Any] | None:
    if not unmapped_sections:
        return None
    resource: dict[str, Any] = {
        "resourceType": "Basic",
        "text": {
            "status": "generated",
            "div": "<div xmlns=\"http://www.w3.org/1999/xhtml\">Basic resource containing unmapped clinical document sections.</div>",
        },
        "code": {
            "coding": [
                {
                    "system": "http://cfi-care.ai/fhir/CodeSystem/unmapped-sections",
                    "code": "unmapped-sections",
                }
            ],
            "text": "Unmapped Sections",
        },
        "extension": [
            {
                "url": "http://cfi-care.ai/fhir/StructureDefinition/unmapped-sections",
                "extension": [
                    {"url": "text", "valueString": text}
                    for text in unmapped_sections
                    if text
                ],
            }
        ],
    }
    if patient_id:
        resource["subject"] = {"reference": f"Patient/{patient_id}"}
    return resource


class StructuredPipeline:
    def __init__(
        self,
        classifier: DocumentTypeClassifier,
        extractor: StructuredExtractor,
        validator: FhirValidator,
        terminology: TerminologyClient,
        safety_logger: SafetyLogger,
        stage_timeout_sec: float | None = None,
        ungrounded_policy: str = "review",
    ):
        if ungrounded_policy not in ("review", "drop"):
            raise ValueError(f"ungrounded_policy must be 'review' or 'drop', not {ungrounded_policy!r}")
        self.ungrounded_policy = ungrounded_policy
        self.stage_timeout_sec = stage_timeout_sec
        self.classifier = classifier
        self.extractor = extractor
        self.validator = validator
        self.terminology = terminology
        self.safety_logger = safety_logger

    def run(
        self,
        ocr_text: str,
        layouts: list[dict[str, Any]],
        upload_path: Path,
        filename: str,
        ocr_engine: str,
        model_version: str,
        patient_id: str | None = None,
    ) -> StructuredPipelineOutput:
        deadline = time.monotonic() + self.stage_timeout_sec if self.stage_timeout_sec else None
        for stage in (self.classifier, self.extractor):
            if hasattr(stage, "deadline"):
                stage.deadline = deadline
        review_reasons: list[str] = []
        timings: dict[str, float] = {}
        mark = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal mark
            now = time.perf_counter()
            timings[f"{name}_sec"] = round(now - mark, 4)
            mark = now

        normalized = normalize_ocr_output(ocr_text, layouts)
        lap("normalize")
        if not normalized.clean_text.strip():
            review_reasons.append("OCR produced no text")
        try:
            classification = self.classifier.classify(normalized.clean_text)
        except Exception as exc:
            raise StructuredPipelineError(f"classification failed: {type(exc).__name__}: {exc}") from exc
        lap("classify")

        if getattr(self.classifier, "last_fallback", False):
            why = getattr(self.classifier, "last_fallback_reason", None)
            review_reasons.append("document classification failed" + (f" ({why})" if why else "") + ", keyword fallback used")
        elif classification.confidence < 0.5:
            review_reasons.append(f"low classification confidence ({classification.confidence:.2f})")

        try:
            extraction = self.extractor.extract(normalized.clean_text, classification.doc_type)
        except Exception as exc:
            raise StructuredPipelineError(f"extraction failed: {type(exc).__name__}: {exc}") from exc
        lap("extract")

        try:
            summary = self.extractor.summarize(extraction)
            if summary:
                extraction.document_summary = summary
        except Exception as exc:
            logger.warning("pipeline: summarize raised unexpectedly: %s: %s", type(exc).__name__, exc)
        lap("summarize")

        review_reasons.extend(getattr(self.extractor, "last_review_reasons", []) or [])
        notes = list(getattr(self.classifier, "last_notes", []) or []) + list(getattr(self.extractor, "last_notes", []) or [])

        ungrounded, ambiguous, bad = _ground_extraction_evidence(extraction, normalized.layout_blocks, normalized.clean_text)
        if ungrounded and self.ungrounded_policy == "drop":
            # Items not found in the document are removed before mapping; the job is not
            # held for them. Each removal is kept as a note for the reviewer and provenance.
            for field_name, item in bad:
                getattr(extraction, field_name).remove(item)
            notes.append(f"dropped {len(ungrounded)} item(s) not found in the OCR text: " + "; ".join(ungrounded[:3]))
        elif ungrounded:
            review_reasons.append(
                f"{len(ungrounded)} extracted item(s) are not grounded in the OCR text: " + "; ".join(ungrounded[:3])
            )
        notes.extend(ambiguous)

        review_required, warnings = _confidence_policy(extraction)
        if review_required:
            review_reasons.append("low-confidence extraction")
        warnings = warnings + notes
        for warn in warnings:
            self.safety_logger.log_confidence("warning", warn, 0.0)

        doc_hash = _hash_file(upload_path)
        ctx = MappingContext(
            document_hash=doc_hash,
            source_filename=filename,
            ocr_engine=ocr_engine,
            model_version=model_version,
            encounter_date=extraction.encounter.date if extraction.encounter else None,
            patient_id=patient_id,
            source_text=normalized.clean_text,
        )

        resources = map_to_fhir(extraction, ctx)
        review_reasons.extend(dict.fromkeys(ctx.review_flags))
        warnings = warnings + list(dict.fromkeys(ctx.warnings))
        if not any(r.get("resourceType") not in {"Patient", "Composition"} for r in resources):
            review_reasons.append("empty extraction: no clinical entity was extracted from the document")
        if patient_id:
            resolver = ReferenceResolver(patient_id, None, external_patient_id=patient_id)
        else:
            pid, encounter_id = _extract_ids(resources)
            resolver = ReferenceResolver(pid, encounter_id)
        resources = resolver.apply(resources)

        resources = [self.terminology.enrich_condition(r) for r in resources]

        provenance = build_provenance(resources, doc_hash, ocr_engine, model_version, patient_id=patient_id)
        resources.extend(provenance)

        bundle = resolver.to_bundle(resources, should_skip_patient=bool(patient_id))
        basic = _unmapped_sections_basic_resource(extraction.unmapped_sections, patient_id=patient_id)
        if basic:
            stable_basic_id = str(uuid.uuid5(
                uuid.UUID("2c4a93f2-8b62-4f61-9b1a-3f76df6522a2"),
                f"Basic:{doc_hash}",
            ))
            basic["id"] = stable_basic_id
            bundle["entry"].append(
                {
                    "fullUrl": f"urn:uuid:{stable_basic_id}",
                    "resource": basic,
                    "request": {"method": "PUT", "url": f"Basic/{stable_basic_id}"},
                }
            )

        lap("assemble")
        validation = self.validator.validate_bundle(bundle)
        lap("validate")
        if not validation.ok:
            self.safety_logger.log_validation_errors(validation.errors)
            logger.warning("FHIR validation failed: %s", "; ".join(validation.errors[:3]))
            review_reasons.append(f"FHIR validation failed ({len(validation.errors)} error(s)): " + "; ".join(validation.errors[:2]))
        warnings = warnings + list(validation.warnings)
        review_reasons = list(dict.fromkeys(review_reasons))

        return StructuredPipelineOutput(
            bundle=bundle,
            normalized={
                "raw_text": normalized.raw_text,
                "clean_text": normalized.clean_text,
                "layout_blocks": normalized.layout_blocks,
            },
            classification=classification.model_dump(),
            extraction=extraction.model_dump(),
            review_required=bool(review_reasons),
            warnings=warnings,
            validation_ok=validation.ok,
            validation_errors=validation.errors,
            review_reasons=review_reasons,
            stage_timings=timings,
        )
