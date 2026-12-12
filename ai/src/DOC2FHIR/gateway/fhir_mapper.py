from __future__ import annotations

import hashlib
import html
import contextvars
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

from .intermediate_schema import (
    AllergyItem,
    ConditionItem,
    DocumentType,
    IntermediateExtraction,
    MedicationItem,
    ObservationItem,
    ProcedureItem,
)


NAMESPACE_UUID = uuid.UUID("2c4a93f2-8b62-4f61-9b1a-3f76df6522a2")

UCUM_SYSTEM = "http://unitsofmeasure.org"


@dataclass(frozen=True)
class MappingContext:
    document_hash: str
    source_filename: str
    ocr_engine: str
    model_version: str
    encounter_date: Optional[str] = None
    patient_id: Optional[str] = None
    # The document's text, read only to settle its day/month date order.
    source_text: Optional[str] = None
    # Reasons that must send the document to human review (dropped or ambiguous
    # values). The mapper appends to these lists; the pipeline reads them.
    review_flags: list[str] = field(default_factory=list)
    # Informational notes (for example a negated finding that was not mapped).
    warnings: list[str] = field(default_factory=list)


def _stable_id(resource_type: str, content_key: str) -> str:
    return str(uuid.uuid5(NAMESPACE_UUID, f"{resource_type}:{content_key}"))


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _name_parts(name: str) -> dict[str, Any]:
    parts = name.split()
    if not parts:
        return {"text": name}
    if len(parts) == 1:
        return {"text": name, "family": parts[0]}
    return {"text": name, "family": parts[-1], "given": parts[:-1]}


def _evidence_extension(evidence: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    if not evidence:
        return []
    ext = {"url": "http://cfi-care.ai/fhir/StructureDefinition/evidence-span", "extension": []}
    if evidence.get("text"):
        ext["extension"].append(
            {"url": "text", "valueString": evidence["text"]})
    if evidence.get("start") is not None:
        ext["extension"].append(
            {"url": "start", "valueInteger": int(evidence["start"])})
    if evidence.get("end") is not None:
        ext["extension"].append(
            {"url": "end", "valueInteger": int(evidence["end"])})
    if evidence.get("page") is not None:
        ext["extension"].append(
            {"url": "page", "valueInteger": int(evidence["page"])})
    if evidence.get("bbox") is not None:
        ext["extension"].append(
            {"url": "bbox", "valueString": str(evidence["bbox"])})
    return [ext] if ext["extension"] else []


def _confidence_extension(confidence: float) -> list[dict[str, Any]]:
    return [
        {
            "url": "http://cfi-care.ai/fhir/StructureDefinition/extraction-confidence",
            "valueDecimal": float(confidence),
        }
    ]


def _item_extensions(item: Any) -> list[dict[str, Any]]:
    return _confidence_extension(item.confidence) + _evidence_extension(
        item.evidence.model_dump() if item.evidence else None
    )


_PLAIN_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")
_COMMA_THOUSANDS_DOT_DECIMAL = re.compile(r"^[+-]?\d{1,3}(,\d{3})+\.\d+$")
_DOT_THOUSANDS_COMMA_DECIMAL = re.compile(r"^[+-]?\d{1,3}(\.\d{3})+,\d+$")
_COMMA_DECIMAL = re.compile(r"^[+-]?\d+,\d+$")
_COMMA_THOUSANDS_MULTI = re.compile(r"^[+-]?\d{1,3}(,\d{3}){2,}$")
_AMBIGUOUS_COMMA = re.compile(r"^[+-]?[1-9]\d{0,2},\d{3}$")


def _is_ambiguous_numeric(value: Optional[str]) -> bool:
    """True for strings such as '1,234' that could be 1234 or 1.234."""
    return bool(value) and bool(_AMBIGUOUS_COMMA.match(value.strip()))


def _parse_numeric(value: Optional[str]) -> Optional[float]:
    """Parse a printed number. Handles decimal commas ('4,5' is 4.5).

    Returns None for anything that is not unambiguously a number, including
    '1,234' (thousands separator or decimal comma, the document does not say).
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if _PLAIN_NUMBER.match(text):
            return float(text)
        if _COMMA_THOUSANDS_DOT_DECIMAL.match(text):
            return float(text.replace(",", ""))
        if _DOT_THOUSANDS_COMMA_DECIMAL.match(text):
            return float(text.replace(".", "").replace(",", "."))
        if _COMMA_THOUSANDS_MULTI.match(text):
            return float(text.replace(",", ""))
        if _AMBIGUOUS_COMMA.match(text):
            return None
        if _COMMA_DECIMAL.match(text) and text.count(",") == 1:
            return float(text.replace(",", "."))
    except ValueError:
        return None
    return None


def _normalize_gender(raw_gender: Optional[str]) -> Optional[str]:
    if not raw_gender:
        return None
    text = str(raw_gender).strip().lower()
    if text in {"m", "male", "man"}:
        return "male"
    if text in {"f", "female", "woman"}:
        return "female"
    if text in {"o", "other"}:
        return "other"
    if text in {"u", "unknown", "unk"}:
        return "unknown"

    # Common OCR pattern like "M [Age / Sex : 27 YRS / M]"
    if " / m" in text or text.startswith("m ") or text.endswith("/ m"):
        return "male"
    if " / f" in text or text.startswith("f ") or text.endswith("/ f"):
        return "female"
    return "unknown"


def _clean_patient_name(name: str) -> dict[str, Any]:
    parts = [part for part in name.replace("\n", " ").split() if part]
    honorifics = {"mr.", "mr", "mrs.", "mrs", "ms.", "ms", "dr.", "dr"}
    filtered = [part for part in parts if part.lower() not in honorifics]
    if not filtered:
        filtered = parts
    if not filtered:
        return {"text": name.strip()}
    text = " ".join(parts)
    if len(filtered) == 1:
        return {"text": text, "family": filtered[0]}
    return {"text": text, "family": filtered[-1], "given": filtered[:-1]}


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _valid_ymd(y: int, m: int, d: int) -> bool:
    try:
        date(y, m, d)
        return True
    except ValueError:
        return False


# Day/month order of the document being mapped, when one of its own dates settles it
# ('18.12.1949' is day-first, '06/18/2026' month-first). One report uses one convention.
_DOC_DATE_ORDER: contextvars.ContextVar[str | None] = contextvars.ContextVar("_DOC_DATE_ORDER", default=None)
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b")


def document_date_order(texts: list[str | None]) -> str | None:
    """'DMY' or 'MDY' when the unambiguous dates in `texts` agree, else None."""
    seen = set()
    for t in texts:
        for a, b, _ in _NUMERIC_DATE.findall(t or ""):
            a, b = int(a), int(b)
            if a > 12 >= b:
                seen.add("DMY")
            elif b > 12 >= a:
                seen.add("MDY")
    return seen.pop() if len(seen) == 1 else None


def _normalize_date(raw: str | None, flags: list[str] | None = None, label: str = "date") -> str | None:
    """Return a valid FHIR date or dateTime, or None.

    A value that cannot be read with certainty is dropped and, when `flags` is
    given, a review reason is appended. Day/month order is never guessed:
    '03/04/2024' is ambiguous and is flagged, '25/12/2024' is not.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None

    def fail(reason: str) -> None:
        if flags is not None:
            flags.append(f"{label} {text!r} {reason}")
        return None

    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(Z|[+-]\d{2}:\d{2})?$", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not _valid_ymd(y, mo, d) or int(m.group(4)) > 23 or int(m.group(5)) > 59:
            return fail("is not a valid date")
        if m.group(7):
            return f"{y:04d}-{mo:02d}-{d:02d}T{m.group(4)}:{m.group(5)}:{m.group(6) or '00'}{m.group(7)}"
        # FHIR requires an offset whenever a time is present; keep the date only.
        return f"{y:04d}-{mo:02d}-{d:02d}"

    m = re.match(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$", text)
    if m:
        y = int(m.group(1))
        mo = int(m.group(2)) if m.group(2) else 1
        d = int(m.group(3)) if m.group(3) else 1
        if y < 1000 or not _valid_ymd(y, mo, d):
            return fail("is not a valid date")
        return text

    m = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})$", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not _valid_ymd(y, mo, d):
            return fail("is not a valid date")
        return f"{y:04d}-{mo:02d}-{d:02d}"

    # A printed time after the date is dropped: FHIR needs an offset with a time.
    m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})(?:,?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?)?$", text)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a > 12 and b <= 12:
            d, mo = a, b
        elif b > 12 and a <= 12:
            mo, d = a, b
        elif a <= 12 and b <= 12:
            order = _DOC_DATE_ORDER.get()
            if a == b:
                mo = d = a
            elif order == "DMY":
                d, mo = a, b
            elif order == "MDY":
                mo, d = a, b
            else:
                return fail("is ambiguous (day/month order not stated)")
        else:
            return fail("is not a valid date")
        if not _valid_ymd(y, mo, d):
            return fail("is not a valid date")
        return f"{y:04d}-{mo:02d}-{d:02d}"

    m = re.match(r"^(\d{1,2})[ \-/]([A-Za-z]{3,9})\.?,?[ \-/](\d{4})$", text)
    if m and m.group(2).lower() in _MONTHS:
        y, mo, d = int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))
        if not _valid_ymd(y, mo, d):
            return fail("is not a valid date")
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.match(r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})$", text)
    if m and m.group(1).lower() in _MONTHS:
        y, mo, d = int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))
        if not _valid_ymd(y, mo, d):
            return fail("is not a valid date")
        return f"{y:04d}-{mo:02d}-{d:02d}"

    return fail("is not a recognised date format")


LOINC_MAP: dict[str, tuple[str, str]] = {
    "hemoglobin": ("718-7", "Hemoglobin"),
    "hgb": ("718-7", "Hemoglobin"),
    "wbc": ("6690-2", "Leukocytes"),
    "white blood cell": ("6690-2", "Leukocytes"),
    "white blood cells": ("6690-2", "Leukocytes"),
    "white blood count": ("6690-2", "Leukocytes"),
    "rbc": ("789-8", "Erythrocytes"),
    "red blood cell": ("789-8", "Erythrocytes"),
    "red blood cells": ("789-8", "Erythrocytes"),
    "red blood count": ("789-8", "Erythrocytes"),
    "platelet": ("777-3", "Platelets"),
    "platelets": ("777-3", "Platelets"),
    "hematocrit": ("4544-3", "Hematocrit"),
    "hct": ("4544-3", "Hematocrit"),
    "mcv": ("787-2", "MCV"),
    "mch": ("785-6", "MCH"),
    "mchc": ("786-4", "MCHC"),
    "rdw": ("788-0", "RDW"),
    "neutrophils": ("770-8", "Neutrophils"),
    "lymphocytes": ("731-0", "Lymphocytes"),
    "monocytes": ("742-7", "Monocytes"),
    "eosinophils": ("713-8", "Eosinophils"),
    "basophils": ("704-7", "Basophils"),
    "differential": ("58410-2", "Differential"),
    "glucose": ("2339-0", "Glucose"),
    "creatinine": ("14682-9", "Creatinine"),
    "bun": ("3094-0", "BUN"),
    "sodium": ("2951-2", "Sodium"),
    "potassium": ("2823-3", "Potassium"),
    "chloride": ("2075-0", "Chloride"),
    "bicarbonate": ("1963-6", "Bicarbonate"),
    "calcium": ("17861-6", "Calcium"),
    "total protein": ("2885-2", "Total Protein"),
    "albumin": ("1751-7", "Albumin"),
    "bilirubin total": ("1975-2", "Bilirubin.total"),
    "bilirubin": ("1975-2", "Bilirubin.total"),
    "alkaline phosphatase": ("6768-6", "Alkaline Phosphatase"),
    "alt": ("1742-6", "ALT"),
    "ast": ("1920-8", "AST"),
    "tsh": ("3016-3", "TSH"),
    "free t4": ("3024-7", "Free T4"),
    "t3": ("3051-0", "T3"),
    "vitamin d": ("35365-6", "Vitamin D"),
    "vitamin b12": ("29579-0", "Vitamin B12"),
    "ferritin": ("2276-4", "Ferritin"),
    "iron": ("2498-4", "Iron"),
    "hba1c": ("4548-4", "HbA1c"),
    "hemoglobin a1c": ("4548-4", "HbA1c"),
    "cholesterol total": ("2093-3", "Cholesterol Total"),
    "total cholesterol": ("2093-3", "Cholesterol Total"),
    "hdl": ("2085-9", "HDL"),
    "ldl": ("18262-6", "LDL"),
    "triglycerides": ("2571-8", "Triglycerides"),
    "uric acid": ("3084-1", "Uric Acid"),
    "c-reactive protein": ("1988-5", "C-reactive Protein"),
    "crp": ("1988-5", "C-reactive Protein"),
    "esr": ("4537-7", "ESR"),
    "inr": ("34714-6", "INR"),
    "pt": ("5964-2", "PT"),
    "ptt": ("3173-2", "PTT"),
}


INTERPRETATION_CODES: dict[str, str] = {
    "L": "L",
    "H": "H",
    "N": "N",
    "A": "A",
    "LL": "LL",
    "HH": "HH",
    "low": "L",
    "high": "H",
    "normal": "N",
    "abnormal": "A",
    "critically low": "LL",
    "critically high": "HH",
}

INTERPRETATION_DISPLAY: dict[str, str] = {
    "L": "Low",
    "H": "High",
    "N": "Normal",
    "A": "Abnormal",
    "LL": "Critically Low",
    "HH": "Critically High",
}


_LATEX_SYMBOLS: dict[str, str] = {
    r"\mu": "μ",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\epsilon": "ε",
    r"\eta": "η",
    r"\theta": "θ",
    r"\kappa": "κ",
    r"\lambda": "λ",
    r"\nu": "ν",
    r"\pi": "π",
    r"\rho": "ρ",
    r"\sigma": "σ",
    r"\tau": "τ",
    r"\phi": "φ",
    r"\chi": "χ",
    r"\psi": "ψ",
    r"\omega": "ω",
    r"\Omega": "Ω",
}

def _sanitize_unit(raw: str) -> str:
    """Normalise AI-extracted unit strings that may contain LaTeX math notation.

    Replaces known LaTeX sequences with Unicode equivalents, strips $ delimiters,
    and collapses whitespace.  Returns the cleaned string (may still not be a
    valid UCUM code,  callers should check before claiming system = UCUM).
    """
    if not raw:
        return raw
    result = raw
    for latex, symbol in _LATEX_SYMBOLS.items():
        result = result.replace(latex, symbol)
    result = result.replace("$", "").replace("\\", "")
    return " ".join(result.split()).strip()


# Printed unit (lower case, no spaces) to its case-sensitive UCUM code. Anything
# not listed here is NOT claimed to be UCUM; it is emitted as text only.
_UCUM_TABLE: dict[str, str] = {
    "mg": "mg", "g": "g", "kg": "kg", "mcg": "ug", "ug": "ug", "ng": "ng", "pg": "pg",
    "ml": "mL", "l": "L", "dl": "dL", "ul": "uL", "fl": "fL",
    "mg/dl": "mg/dL", "g/dl": "g/dL", "g/l": "g/L", "mg/l": "mg/L", "ug/dl": "ug/dL",
    "mcg/dl": "ug/dL", "ug/l": "ug/L", "ng/ml": "ng/mL", "ng/dl": "ng/dL", "pg/ml": "pg/mL",
    "mmol/l": "mmol/L", "umol/l": "umol/L", "mol/l": "mol/L", "meq/l": "meq/L",
    "iu/l": "[IU]/L", "u/l": "U/L", "iu/ml": "[IU]/mL", "miu/l": "m[IU]/L",
    "miu/ml": "m[IU]/mL", "uiu/ml": "u[IU]/mL", "iu": "[IU]", "u": "U",
    "%": "%", "mmhg": "mm[Hg]", "mm[hg]": "mm[Hg]", "cel": "Cel", "\u00b0c": "Cel",
    "bpm": "/min", "/min": "/min", "beats/min": "/min", "breaths/min": "/min",
    "kg/m2": "kg/m2", "kg/m^2": "kg/m2", "cm": "cm", "mm": "mm", "m": "m",
    "s": "s", "sec": "s", "min": "min", "h": "h", "hr": "h", "mm/h": "mm/h", "mm/hr": "mm/h",
    "10^3/ul": "10*3/uL", "x10^3/ul": "10*3/uL", "10*3/ul": "10*3/uL",
    "10^6/ul": "10*6/uL", "x10^6/ul": "10*6/uL", "10*6/ul": "10*6/uL",
    "10^9/l": "10*9/L", "x10^9/l": "10*9/L", "10*9/l": "10*9/L",
    "10^12/l": "10*12/L", "x10^12/l": "10*12/L", "10*12/l": "10*12/L",
    "/ul": "/uL", "cells/ul": "/uL", "ml/min": "mL/min", "ml/min/1.73m2": "mL/min/{1.73_m2}",
    "mosm/kg": "mosm/kg",
}


def ucum_code(unit: Optional[str]) -> Optional[str]:
    """UCUM code for a printed unit, or None when the unit is not in the table."""
    if not unit:
        return None
    key = _sanitize_unit(unit).replace("\u00b5", "u").replace("\u03bc", "u")
    key = key.replace(" ", "").lower()
    return _UCUM_TABLE.get(key)


def _quantity(value: float, unit_text: Optional[str]) -> dict[str, Any]:
    q: dict[str, Any] = {"value": value}
    clean = _sanitize_unit(unit_text or "")
    if clean:
        q["unit"] = clean
        code = ucum_code(clean)
        if code:
            q["system"] = UCUM_SYSTEM
            q["code"] = code
    return q


def _observation_coding(name: str | None) -> dict[str, Any]:
    """LOINC when the name is in the local table; otherwise text only."""
    if not name or not name.strip():
        return {"text": "Unspecified observation"}
    match = LOINC_MAP.get(name.strip().lower())
    if match:
        return {"coding": [{"system": "http://loinc.org", "code": match[0], "display": match[1]}],
                "text": name.strip()}
    return {"text": name.strip()}


def _fallback_coding(system: str, code: str, display: str) -> dict[str, Any]:
    """A coding for a code that is really known (never a placeholder)."""
    return {
        "coding": [{"system": system, "code": code, "display": display}],
        "text": display,
    }


def _text_concept(text: str | None) -> dict[str, Any]:
    """Text-only CodeableConcept: no code is claimed when none is known."""
    return {"text": (text or "").strip()}


def _narrative(resource_type: str, detail: str | None = None) -> dict[str, Any]:
    text = f"Generated narrative for {resource_type}"
    if detail:
        text += f": {detail}"
    return {
        "status": "generated",
        "div": f"<div xmlns=\"http://www.w3.org/1999/xhtml\">{html.escape(text, quote=False)}</div>",
    }


def _validate_resource(resource: dict[str, Any]) -> None:
    rtype = resource.get("resourceType")
    if not rtype:
        raise ValueError("Missing resourceType")
    if rtype == "Patient":
        # Patient.name is optional in R5 (0..*), but a name that is present must not be blank.
        if any(not (n.get("text") or n.get("family") or n.get("given")) for n in resource.get("name", [])):
            raise ValueError("Patient.name must not be empty")
        if resource.get("gender") not in {None, "male", "female", "other", "unknown"}:
            raise ValueError("Patient.gender must be a valid FHIR code")
    if rtype == "Observation":
        if "status" not in resource:
            raise ValueError("Observation.status required")
        if "code" not in resource:
            raise ValueError("Observation.code required")
    if rtype == "Condition":
        if "code" not in resource:
            raise ValueError("Condition.code required")


_NEGATION_START = re.compile(
    r"^\W*(no|not|denies|denied|denying|without|negative for|neg for|absence of|absent|ruled out|"
    r"free of|never had|no history of|no evidence of|no signs? of|no known)\b", re.I)
_NEGATION_BEFORE = re.compile(
    r"\b(no|denies|denied|denying|without|negative for|absence of|ruled out|free of|never had|"
    r"no history of|no evidence of|no signs? of|no known)\W+(?:\w+\W+){0,2}$", re.I)
_FAMILY = re.compile(
    r"\b(family history|fhx|father|mother|brother|sister|sibling|siblings|grandfather|grandmother|"
    r"grandparent|uncle|aunt|maternal|paternal|son|daughter|parent|parents)\b", re.I)
_ASSERTION_SYNONYMS = {
    "present": "present", "confirmed": "present", "positive": "present", "active": "present",
    "absent": "absent", "negated": "absent", "negative": "absent", "denied": "absent", "no": "absent",
    "possible": "possible", "suspected": "possible", "probable": "possible", "likely": "possible",
    "uncertain": "possible", "rule out": "possible",
    "family": "family", "family history": "family", "relative": "family",
    "historical": "historical", "past": "historical", "history": "historical", "resolved": "historical",
}


def _classify_assertion(item: ConditionItem) -> str:
    """present | absent | possible | family | historical.

    The LLM's `assertion` is honoured when it says absent or family. A
    deterministic check of the finding text and the text just before it in the
    evidence span can also force absent or family, because a negated or
    family-history finding must never become the patient's active Condition.
    """
    explicit = _ASSERTION_SYNONYMS.get((item.assertion or "").strip().lower())
    if explicit in {"absent", "family"}:
        return explicit
    text = (item.text or "").strip()
    context_before = ""
    ev_text = item.evidence.text if item.evidence else ""
    if text and ev_text:
        idx = ev_text.lower().find(text.lower())
        if idx > 0:
            context_before = ev_text[max(0, idx - 30):idx]
    if _NEGATION_START.match(text) or (context_before and _NEGATION_BEFORE.search(context_before)):
        return "absent"
    if _FAMILY.search(text) or (context_before and _FAMILY.search(context_before)):
        return "family"
    return explicit or "present"


def _map_condition(item: ConditionItem, ctx: MappingContext) -> dict[str, Any] | None:
    if not (item.text and item.text.strip()):
        ctx.review_flags.append("condition without a name was not mapped")
        return None
    assertion = _classify_assertion(item)
    if assertion in {"absent", "family"}:
        ctx.warnings.append(f"condition {item.text.strip()!r} not mapped: asserted as {assertion}, not a diagnosis of this patient")
        return None
    content_key = f"{item.text}:{item.onset}:{ctx.document_hash}"
    res_id = _stable_id("Condition", content_key)
    status = (item.status or "active").lower()
    clinical_code = "active" if status in {"active", "confirmed"} else "inactive"
    verification_code = "confirmed" if status in {"active", "confirmed"} else "unconfirmed"
    if assertion == "possible":
        verification_code = "provisional"
    elif assertion == "historical":
        clinical_code = "inactive"
    resource = {
        "resourceType": "Condition",
        "id": res_id,
        "text": _narrative("Condition", item.text),
        "clinicalStatus": {
            "coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": clinical_code}]
        },
        "verificationStatus": {
            "coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-ver-status", "code": verification_code}]
        },
        "code": _text_concept(item.text),
        "extension": _item_extensions(item),
    }
    onset = _normalize_date(item.onset, ctx.review_flags, f"condition {item.text.strip()!r} onset")
    if onset:
        resource["onsetDateTime"] = onset
    _validate_resource(resource)
    return resource


_RANGE_DOSE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:-|\u2013|to)\s*(\d+(?:[.,]\d+)?)\s*([A-Za-z\u00b5\u03bc%/\[\]\.\^\*0-9]*)\s*$")
_SINGLE_DOSE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([A-Za-z\u00b5\u03bc%/\[\]\.\^\*0-9]*)\s*$")


def _parse_dose(dose: str) -> dict[str, Any] | None:
    """doseQuantity or doseRange for a dose such as '500 mg' or '1-2 tablets'; None when unclear."""
    m = _RANGE_DOSE.match(dose)
    if m:
        low, high = _parse_numeric(m.group(1)), _parse_numeric(m.group(2))
        if low is None or high is None or high < low:
            return None
        return {"doseRange": {"low": _quantity(low, m.group(3)), "high": _quantity(high, m.group(3))}}
    m = _SINGLE_DOSE.match(dose)
    if m:
        value = _parse_numeric(m.group(1))
        if value is None:
            return None
        return {"doseQuantity": _quantity(value, m.group(2))}
    return None


_MED_STATUS = {
    "active": "active", "current": "active", "ongoing": "active", "continue": "active", "continued": "active",
    "stopped": "stopped", "discontinued": "stopped", "d/c": "stopped", "dc": "stopped", "stop": "stopped",
    "completed": "completed", "finished": "completed",
    "on-hold": "on-hold", "on hold": "on-hold", "held": "on-hold", "hold": "on-hold",
    "cancelled": "cancelled", "canceled": "cancelled", "ended": "ended",
}


def _map_medication(item: MedicationItem, ctx: MappingContext, doc_type: DocumentType | None = None) -> dict[str, Any] | None:
    if not (item.name and item.name.strip()):
        ctx.review_flags.append("medication without a name was not mapped")
        return None
    content_key = f"{item.name}:{item.dose}:{item.route}:{item.frequency}:{ctx.document_hash}"
    res_id = _stable_id("MedicationRequest", content_key)
    dosage: dict[str, Any] = {}
    if item.dose and item.dose.strip():
        parsed = _parse_dose(item.dose)
        if parsed:
            dosage["doseAndRate"] = [parsed]
        else:
            dosage["text"] = item.dose.strip()
    if item.route:
        dosage["route"] = {"text": item.route}
    if item.frequency:
        dosage["timing"] = {"code": {"text": item.frequency}}

    status = _MED_STATUS.get((item.status or "").strip().lower())
    if status is None:
        status = "unknown"
        ctx.review_flags.append(f"medication {item.name.strip()!r}: status not stated in the document, recorded as unknown")
    intent = "order" if doc_type == DocumentType.PRESCRIPTION else "plan"

    resource = {
        "resourceType": "MedicationRequest",
        "id": res_id,
        "text": _narrative("MedicationRequest", item.name),
        "status": status,
        "intent": intent,
        "medication": {"concept": _text_concept(item.name)},
        "extension": _item_extensions(item),
    }
    if dosage:
        resource["dosageInstruction"] = [dosage]
    _validate_resource(resource)
    return resource


def _map_observation(item: ObservationItem, ctx: MappingContext) -> dict[str, Any]:
    content_key = f"{item.name}:{item.value}:{item.unit}:{ctx.document_hash}"
    res_id = _stable_id("Observation", content_key)
    label = (item.name or "observation").strip()
    raw_value = (item.value or "").strip()
    value_num = _parse_numeric(raw_value)
    if not (item.name and item.name.strip()):
        ctx.review_flags.append(f"observation with value {raw_value!r} has no name")

    resource = {
        "resourceType": "Observation",
        "id": res_id,
        "text": _narrative("Observation", item.name),
        "status": "final",
        "code": _observation_coding(item.name),
        "performer": [{"display": "Unknown Lab"}],
        "extension": _item_extensions(item),
    }
    date_val = (
        _normalize_date(item.effective_date, ctx.review_flags, f"observation {label!r} date")
        or _normalize_date(ctx.encounter_date, ctx.review_flags, "encounter date")
    )
    if date_val:
        resource["effectiveDateTime"] = date_val
    if value_num is not None:
        resource["valueQuantity"] = _quantity(value_num, item.unit)
    elif raw_value:
        if _is_ambiguous_numeric(raw_value):
            ctx.review_flags.append(
                f"observation {label!r}: value {raw_value!r} is ambiguous (thousands separator or decimal comma), kept as text"
            )
        resource["valueString"] = raw_value
    else:
        # FHIR R5 requires value[x] OR dataAbsentReason on every Observation.
        resource["dataAbsentReason"] = {
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                "code": "unknown",
                "display": "Unknown",
            }]
        }

    if item.interpretation and item.interpretation.strip():
        raw_interp = item.interpretation.strip()
        code = INTERPRETATION_CODES.get(raw_interp.lower()) or INTERPRETATION_CODES.get(raw_interp)
        if code:
            coding: dict[str, Any] = {
                "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                "code": code,
            }
            if code in INTERPRETATION_DISPLAY:
                coding["display"] = INTERPRETATION_DISPLAY[code]
            resource["interpretation"] = [{"coding": [coding]}]
        else:
            resource["interpretation"] = [{"text": raw_interp}]

    if item.reference_range_low is not None or item.reference_range_high is not None:
        rr: dict[str, Any] = {}
        low = _parse_numeric(item.reference_range_low)
        high = _parse_numeric(item.reference_range_high)
        if low is not None:
            rr["low"] = {"value": low}
        if high is not None:
            rr["high"] = {"value": high}
        if not rr:
            # Numeric parsing failed; store raw text so the UI can still display it
            parts = [p for p in [item.reference_range_low,
                                 item.reference_range_high] if p]
            if parts:
                rr["text"] = " - ".join(parts)
        if rr:
            resource["referenceRange"] = [rr]

    _validate_resource(resource)
    return resource


_NKDA = re.compile(r"^\W*(nkda|nka|nkfa|no known|no drug allerg|no allerg|nil known|none known)", re.I)
_SEVERITY = {
    "severe": "severe", "life-threatening": "severe", "life threatening": "severe", "serious": "severe",
    "moderate": "moderate", "mild": "mild", "minor": "mild", "slight": "mild",
}
_SEVERE_REACTION = re.compile(r"anaphyla|angioedema|difficulty breathing|shortness of breath", re.I)


def _map_allergy(item: AllergyItem, ctx: MappingContext) -> dict[str, Any] | None:
    if not (item.text and item.text.strip()):
        ctx.review_flags.append("allergy without a substance was not mapped")
        return None
    if _NKDA.match(item.text):
        ctx.warnings.append(f"allergy {item.text.strip()!r} not mapped: states the absence of allergies")
        return None
    content_key = f"{item.text}:{item.reaction}:{item.severity}:{ctx.document_hash}"
    res_id = _stable_id("AllergyIntolerance", content_key)
    resource: dict[str, Any] = {
        "resourceType": "AllergyIntolerance",
        "id": res_id,
        "text": _narrative("AllergyIntolerance", item.text),
        "code": _text_concept(item.text),
        "extension": _item_extensions(item),
    }
    severity = _SEVERITY.get((item.severity or "").strip().lower())
    if severity is None and item.reaction and _SEVERE_REACTION.search(item.reaction):
        severity = "severe"
    # Criticality is only set when the document supports it; unknown stays absent.
    if severity == "severe":
        resource["criticality"] = "high"
    elif severity == "mild":
        resource["criticality"] = "low"
    if item.reaction and item.reaction.strip():
        reaction: dict[str, Any] = {"manifestation": [{"concept": {"text": item.reaction.strip()}}]}
        if severity:
            reaction["severity"] = severity
        resource["reaction"] = [reaction]
    return resource


def _map_procedure(item: ProcedureItem, ctx: MappingContext) -> dict[str, Any] | None:
    if not (item.text and item.text.strip()):
        ctx.review_flags.append("procedure without a name was not mapped")
        return None
    content_key = f"{item.text}:{item.performed}:{ctx.document_hash}"
    res_id = _stable_id("Procedure", content_key)
    resource = {
        "resourceType": "Procedure",
        "id": res_id,
        "text": _narrative("Procedure", item.text),
        "status": "completed",
        "code": _text_concept(item.text),
        "extension": _item_extensions(item),
    }
    performed = _normalize_date(item.performed, ctx.review_flags, f"procedure {item.text.strip()!r} date")
    if performed:
        resource["occurrenceDateTime"] = performed
    return resource


def _map_diagnostic_report(
    observation_ids: list[str],
    patient_id: str,
    encounter_id: str | None,
    ctx: MappingContext,
    effective_date: str | None = None,
) -> dict[str, Any]:
    content_key = f"DiagnosticReport:{ctx.document_hash}"
    res_id = _stable_id("DiagnosticReport", content_key)
    report: dict[str, Any] = {
        "resourceType": "DiagnosticReport",
        "id": res_id,
        "text": _narrative("DiagnosticReport", "Laboratory Report"),
        "status": "final",
        "code": _fallback_coding("http://loinc.org", "11502-2", "Laboratory Report"),
        "subject": {"reference": f"urn:uuid:{patient_id}"},
        "result": [{"reference": f"urn:uuid:{oid}"} for oid in observation_ids],
        "extension": _confidence_extension(1.0),
    }
    eff = _normalize_date(effective_date)
    if eff:
        report["effectiveDateTime"] = eff
    return report


DOC_TYPE_LOINC: dict[DocumentType, tuple[str, str]] = {
    DocumentType.LAB_REPORT: ("11502-2", "Laboratory Report"),
    DocumentType.PRESCRIPTION: ("57833-6", "Prescription"),
    DocumentType.DISCHARGE_SUMMARY: ("18842-5", "Discharge Summary"),
    DocumentType.RADIOLOGY_REPORT: ("18748-4", "Radiology Report"),
    DocumentType.CLINICAL_NOTE: ("34117-4", "History and physical note"),
    DocumentType.VACCINATION_RECORD: ("11369-6", "Immunization Record"),
}


def _map_composition(
    document_summary: str | None,
    doc_type: DocumentType,
    patient_id: str,
    encounter_date: str | None = None,
    observation_ids: list[str] | None = None,
    is_external: bool = False,
    ctx: MappingContext | None = None,
) -> dict[str, Any] | None:
    if not document_summary:
        return None
    summary = document_summary

    code_info = DOC_TYPE_LOINC.get(doc_type, ("11502-2", "Laboratory Report"))

    # The id is derived from the document, not from the LLM's summary text, so the
    # same document always maps to the same Composition.
    doc_key = ctx.document_hash if ctx is not None else summary[:100]
    res_id = _stable_id("Composition", f"Composition:{doc_key}:{patient_id}")

    patient_ref = f"Patient/{patient_id}" if is_external else f"urn:uuid:{patient_id}"

    section: dict[str, Any] = {
        "title": "Summary",
        "text": {
            "status": "generated",
            "div": f"<div xmlns=\"http://www.w3.org/1999/xhtml\"><p>{html.escape(summary, quote=False)}</p></div>",
        },
    }
    if observation_ids:
        section["entry"] = [{"reference": f"urn:uuid:{oid}"}
                            for oid in observation_ids]

    flags = ctx.review_flags if ctx is not None else None
    return {
        "resourceType": "Composition",
        "id": res_id,
        "text": _narrative("Composition", code_info[1]),
        "status": "final",
        "type": {
            "coding": [{"system": "http://loinc.org", "code": code_info[0], "display": code_info[1]}],
            "text": code_info[1],
        },
        "title": f"{code_info[1]}: Clinical Summary",
        "date": _normalize_date(encounter_date, flags, "encounter date") or str(date.today()),
        "subject": [{"reference": patient_ref}],
        "author": [{"display": "DOC2FHIR AI Pipeline"}],
        "section": [section],
        "extension": _confidence_extension(1.0),
    }


def map_to_fhir(intermediate: IntermediateExtraction, ctx: MappingContext) -> list[dict[str, Any]]:
    order = document_date_order(
        [ctx.source_text, ctx.encounter_date, intermediate.patient.dob]
        + [o.effective_date for o in intermediate.observations]
    )
    token = _DOC_DATE_ORDER.set(order)
    try:
        return _map_to_fhir(intermediate, ctx)
    finally:
        _DOC_DATE_ORDER.reset(token)


def _map_to_fhir(intermediate: IntermediateExtraction, ctx: MappingContext) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []

    patient = intermediate.patient
    patient_name = patient.name or ""
    patient_dob = patient.dob or ""
    patient_gender = patient.gender or ""
    if ctx.patient_id:
        patient_id = ctx.patient_id
    else:
        patient_key = f"{patient_name}:{patient_dob}:{patient_gender}:{ctx.document_hash}"
        patient_id = _stable_id("Patient", patient_key)
        patient_resource = {
            "resourceType": "Patient",
            "id": patient_id,
            "text": _narrative("Patient", patient_name),
        }
        # FHIR forbids empty strings: a Patient with no name found gets no name element,
        # not name[0].text = "" (2 of 9 bundles failed R5 validation on the L4 smoke).
        if patient_name.strip():
            patient_resource["name"] = [_clean_patient_name(patient_name)]
        if not patient_name.strip():
            ctx.review_flags.append("patient name not found in the document")
        normalized_gender = _normalize_gender(patient_gender)
        if normalized_gender:
            patient_resource["gender"] = normalized_gender
        birth = _normalize_date(patient_dob, ctx.review_flags, "patient birth date")
        if birth:
            patient_resource["birthDate"] = birth[:10]
        resources.append(patient_resource)

    for cond in intermediate.conditions:
        mapped = _map_condition(cond, ctx)
        if mapped:
            resources.append(mapped)

    for med in intermediate.medications:
        mapped = _map_medication(med, ctx, intermediate.document_type)
        if mapped:
            resources.append(mapped)

    obs_resources: list[dict[str, Any]] = []
    obs_ids: list[str] = []
    first_effective_date: str | None = None
    for obs in intermediate.observations:
        if not (obs.name and obs.name.strip()) and not (obs.value and obs.value.strip()):
            continue
        r = _map_observation(obs, ctx)
        obs_resources.append(r)
        rid = r.get("id")
        if rid:
            obs_ids.append(rid)
        if not first_effective_date and obs.effective_date:
            first_effective_date = obs.effective_date
    resources.extend(obs_resources)

    if obs_ids:
        report = _map_diagnostic_report(
            obs_ids, patient_id, intermediate.encounter.date, ctx, first_effective_date
        )
        resources.append(report)

    for allergy in intermediate.allergies:
        mapped = _map_allergy(allergy, ctx)
        if mapped:
            resources.append(mapped)

    for proc in intermediate.procedures:
        mapped = _map_procedure(proc, ctx)
        if mapped:
            resources.append(mapped)

    composition = _map_composition(
        intermediate.document_summary,
        intermediate.document_type,
        patient_id,
        intermediate.encounter.date if intermediate.encounter else None,
        observation_ids=obs_ids or None,
        is_external=bool(ctx.patient_id),
        ctx=ctx,
    )
    if composition:
        resources.append(composition)

    return [_drop_empty(r) for r in resources]


def _drop_empty(value: Any) -> Any:
    """FHIR forbids empty strings, objects and arrays; remove them at every depth.

    A blank extracted field (Patient.name[0].text = "") made whole bundles fail R5
    validation on the L4 smoke; this keeps any other blank field from doing the same.
    """
    if isinstance(value, dict):
        out = {k: _drop_empty(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in ("", None, [], {})}
    if isinstance(value, list):
        out = [_drop_empty(v) for v in value]
        return [v for v in out if v not in ("", None, [], {})]
    if isinstance(value, str) and not value.strip():
        return ""
    return value
