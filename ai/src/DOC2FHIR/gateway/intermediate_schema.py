from __future__ import annotations

from enum import Enum
from typing import Any, Optional, List
from pydantic import BaseModel, Field, ConfigDict, model_validator


SCHEMA_VERSION = "1.0.0"


class DocumentType(str, Enum):
    PRESCRIPTION = "prescription"
    LAB_REPORT = "lab_report"
    DISCHARGE_SUMMARY = "discharge_summary"
    RADIOLOGY_REPORT = "radiology_report"
    CLINICAL_NOTE = "clinical_note"
    VACCINATION_RECORD = "vaccination_record"


class EvidenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    start: int
    end: int
    page: Optional[int] = None
    bbox: Optional[list[float]] = None

    @model_validator(mode="after")
    def _check_offsets(self) -> "EvidenceSpan":
        if self.start < 0 or self.end < 0:
            raise ValueError("Evidence offsets must be non-negative")
        if self.end < self.start:
            raise ValueError("Evidence end must be >= start")
        return self


class PatientInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    dob: Optional[str] = None
    gender: Optional[str] = None
    patient_id: Optional[str] = None


class EncounterInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: Optional[str] = Field(default=None, description="Specimen collection date of the report (header 'Collected', 'Date of collection', 'Data recoltarii', 'Fecha de extraccion'), copied exactly as printed")
    facility: Optional[str] = None


class ConditionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = None
    onset: Optional[str] = None
    status: Optional[str] = None
    assertion: Optional[str] = Field(
        default=None,
        description=(
            "Whether the document asserts this finding for THIS patient: 'present', 'absent' "
            "(negated, e.g. 'no evidence of', 'denies'), 'possible', 'family' (a relative's condition) "
            "or 'historical'. Use null only if the text does not say."
        ),
    )
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: Optional[EvidenceSpan] = None

class MedicationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    dose: Optional[str] = Field(default=None, description="Dose as printed, e.g. '500 mg'")
    route: Optional[str] = None
    frequency: Optional[str] = None
    status: Optional[str] = Field(
        default=None,
        description="'active', 'stopped' (discontinued), 'completed', 'on-hold' or 'cancelled', only if the document says so; else null.",
    )
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: Optional[EvidenceSpan] = None

class ObservationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, description="Test or analyte name, e.g. 'Hemoglobin'")
    value: Optional[str] = Field(default=None, description="Raw numeric result as a string, e.g. '1.1' or '14.5'. Do NOT include units or flags here.")
    unit: Optional[str] = Field(default=None, description="Unit of measure, e.g. 'mg/dL' or 'g/dL'. Separate from value.")
    interpretation: Optional[str] = Field(default=None, description="Abnormality flag only: 'H' (high), 'L' (low), 'N' (normal). Do NOT put the numeric value here.")
    effective_date: Optional[str] = Field(default=None, description="Only if this row prints its own date, copied exactly as printed; otherwise null (the report's collection date goes in encounter.date)")
    reference_range_low: Optional[str] = Field(default=None, description="Lower bound of the reference range as a numeric string, e.g. '0.2'")
    reference_range_high: Optional[str] = Field(default=None, description="Upper bound of the reference range as a numeric string, e.g. '1.2'")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Extraction confidence 0.0–1.0")
    evidence: Optional[EvidenceSpan] = None

class AllergyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = None
    reaction: Optional[str] = None
    severity: Optional[str] = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: Optional[EvidenceSpan] = None


class ProcedureItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = None
    performed: Optional[str] = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: Optional[EvidenceSpan] = None


class DocumentClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_type: DocumentType
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    rationale: Optional[str] = None


class IntermediateExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=SCHEMA_VERSION)
    document_type: DocumentType
    patient: PatientInfo = Field(default_factory=PatientInfo)
    encounter: EncounterInfo = Field(default_factory=EncounterInfo)
    conditions: list[ConditionItem] = Field(default_factory=list)
    medications: list[MedicationItem] = Field(default_factory=list)
    observations: list[ObservationItem] = Field(default_factory=list)
    allergies: list[AllergyItem] = Field(default_factory=list)
    procedures: list[ProcedureItem] = Field(default_factory=list)
    unmapped_sections: list[str] = Field(default_factory=list)
    document_summary: Optional[str] = None

    @model_validator(mode="after")
    def _ensure_version(self) -> "IntermediateExtraction":
        if not self.schema_version:
            self.schema_version = SCHEMA_VERSION
        return self


def intermediate_schema_json() -> dict[str, Any]:
    return IntermediateExtraction.model_json_schema()


# Compatibility aliases for other modules that expect these names
IntermediateDocument = IntermediateExtraction
DocumentTypeEnum = DocumentType
DocumentClassificationModel = DocumentClassification
