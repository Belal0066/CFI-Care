"""
Short clinical sentence per FHIR record, for embedding and retrieval (rag-v2, DRAFT).

The v1 index embedded a TOON dump of each resource, which starts with its id and the code system
URL, so every record of a type begins with the same tokens. Here each record becomes one sentence
that keeps what a question names (test, drug, diagnosis, procedure, value, unit, date) and drops
ids and URLs:

    Lab: Hemoglobin 10.2 g/dL (low; reference 12-16), blood, 2150-03-01 08:15.

`render(resource, ctx)` returns the sentence and payload fields (resource_type, code, code_system,
code_display, category, date, date_end) that a hard filter on type and date can use. `ctx` holds
small lookups built once per load: Medication id -> name, Encounter id -> (start, end, class),
Location id -> name. Unknown shapes fall back to "<Type>: <display>, <date>." so nothing is dropped.
Designed from FHIR R4 and the MIMIC-IV FHIR profiles; checked on dev patients only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SYSTEM_NAMES = {
    "http://loinc.org": "LOINC",
    "http://snomed.info/sct": "SNOMED",
    "http://hl7.org/fhir/sid/icd-10": "ICD-10",
    "http://hl7.org/fhir/sid/icd-10-cm": "ICD-10-CM",
    "http://hl7.org/fhir/sid/icd-9-cm": "ICD-9-CM",
    "http://www.nlm.nih.gov/research/umls/rxnorm": "RxNorm",
    "http://hl7.org/fhir/sid/ndc": "NDC",
}


@dataclass
class Context:
    medications: Dict[str, str] = field(default_factory=dict)
    encounters: Dict[str, Tuple[Optional[str], Optional[str], Optional[str]]] = field(default_factory=dict)
    locations: Dict[str, str] = field(default_factory=dict)
    formulary: Dict[str, str] = field(default_factory=dict)  # formulary drug code -> name
    requests: Dict[str, Tuple[Optional[str], Optional[str]]] = field(default_factory=dict)  # id -> (date, name)


@dataclass
class RecordText:
    text: str
    fields: Dict[str, Any]


# ---------- small helpers ----------

def _coding(cc: Optional[dict]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    for c in (cc or {}).get("coding") or []:
        return c.get("system"), c.get("code"), c.get("display")
    return None, None, None


def _cc(cc: Optional[dict]) -> Optional[str]:
    if not cc:
        return None
    if cc.get("text"):
        return cc["text"].strip()
    for c in cc.get("coding") or []:
        if c.get("display"):
            return c["display"].strip()
    for c in cc.get("coding") or []:
        if c.get("code"):
            return str(c["code"]).strip()
    return None


def _ccs(ccs: Optional[List[dict]]) -> Optional[str]:
    vals = [v for v in (_cc(c) for c in ccs or []) if v]
    return ", ".join(dict.fromkeys(vals)) or None


def _num(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _qty(q: Optional[dict]) -> Optional[str]:
    if not q or q.get("value") is None:
        return None
    unit = q.get("unit") or q.get("code") or ""
    cmp_ = q.get("comparator") or ""
    return f"{cmp_}{_num(q['value'])} {unit}".strip()


def _dt(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}))?", s)
    if not m:
        return s
    return m.group(1) + (f" {m.group(2)}" if m.group(2) else "")


def _period(p: Optional[dict]) -> Tuple[Optional[str], Optional[str]]:
    return ((p or {}).get("start"), (p or {}).get("end"))


def _span(start: Optional[str], end: Optional[str]) -> Optional[str]:
    a, b = _dt(start), _dt(end)
    if a and b and a != b:
        return f"{a} to {b}"
    return a or b


def _ref_id(ref: Optional[dict]) -> Optional[str]:
    r = (ref or {}).get("reference") or ""
    return r.split("/")[-1] if "/" in r else None


MARITAL = {"A": "annulled", "D": "divorced", "I": "interlocutory", "L": "legally separated", "M": "married",
           "P": "polygamous", "S": "never married", "T": "domestic partner", "U": "unmarried", "W": "widowed"}


def _system_name(system: Optional[str]) -> Optional[str]:
    s = system or ""
    if s in SYSTEM_NAMES:
        return SYSTEM_NAMES[s]
    if "mimic" in s and "icd10" in s:
        return "ICD-10"
    if "mimic" in s and "icd9" in s:
        return "ICD-9"
    return None


def _code_label(cc: Optional[dict]) -> Optional[str]:
    system, code, _ = _coding(cc)
    name = _system_name(system)
    return f"{name} {code}" if name and code else None


def _join(*parts: Optional[str]) -> str:
    return ", ".join(p for p in parts if p)


def _sentence(label: str, head: Optional[str], rest: str) -> str:
    body = head or "unnamed"
    s = f"{label}: {body}"
    if rest:
        s += f", {rest}"
    return s.rstrip(".") + "."


def _med_name(r: dict, ctx: Context) -> Optional[str]:
    cc = r.get("medicationCodeableConcept")
    if cc:
        for c in cc.get("coding") or []:
            if (c.get("system") or "").endswith("formulary-drug-cd") and c.get("code") in ctx.formulary:
                return ctx.formulary[c["code"]]
        name = _cc(cc)
        if name and not (cc.get("coding") or [{}])[0].get("system", "").endswith("formulary-drug-cd"):
            return name
        req = _ref_id(r.get("request"))
        return (ctx.requests.get(req or "", (None, None))[1]) or name
    mid = _ref_id(r.get("medicationReference"))
    return ctx.medications.get(mid or "") or (r.get("medicationReference") or {}).get("display")


def _dose(d: Optional[dict]) -> Optional[str]:
    """Dosage (MedicationRequest.dosageInstruction[i]) or MedicationAdministration.dosage."""
    if not d:
        return None
    dose = _qty(d.get("dose"))
    rate = _qty(d.get("rateQuantity"))
    for dr in d.get("doseAndRate") or []:
        dose = dose or _qty(dr.get("doseQuantity"))
        rate = rate or _qty(dr.get("rateQuantity"))
    route = _cc(d.get("route"))
    timing = _cc((d.get("timing") or {}).get("code"))
    rep = (d.get("timing") or {}).get("repeat") or {}
    if not timing and rep.get("frequency") and rep.get("period") and rep.get("periodUnit"):
        timing = f"{_num(rep['frequency'])} per {_num(rep['period'])} {rep['periodUnit']}"
    text = d.get("text")
    text = None if text and re.fullmatch(r"[\d.\s]+", text) else text
    return _join(dose, f"rate {rate}" if rate else None, route, timing, text)


# ---------- per type ----------

def _observation(r: dict, ctx: Context) -> Tuple[str, Optional[str], Optional[str]]:
    cats = [(_coding(c)[1] or "", _cc(c) or "") for c in r.get("category") or []]
    codes = {c.lower() for c, _ in cats} | {d.lower() for _, d in cats}
    if "laboratory" in codes or "lab" in codes:
        label = "Lab"
    elif "vital-signs" in codes or any("vital" in c for c in codes):
        label = "Vital sign"
    elif any("micro" in c for c in codes):
        label = "Microbiology"
    else:
        label = (cats[0][1] or cats[0][0]).strip().capitalize() if cats else "Observation"
    name = _cc(r.get("code"))
    value = (_qty(r.get("valueQuantity")) or _cc(r.get("valueCodeableConcept")) or r.get("valueString")
             or (_dt(r.get("valueDateTime")) if r.get("valueDateTime") else None)
             or (_num(r["valueInteger"]) if r.get("valueInteger") is not None else None)
             or (("yes" if r["valueBoolean"] else "no") if r.get("valueBoolean") is not None else None))
    comps = []
    for c in r.get("component") or []:
        cv = _qty(c.get("valueQuantity")) or _cc(c.get("valueCodeableConcept")) or c.get("valueString")
        if cv:
            comps.append(f"{_cc(c.get('code')) or 'component'} {cv}")
    interp = _ccs(r.get("interpretation"))
    rr = (r.get("referenceRange") or [{}])[0]
    lo, hi = _qty(rr.get("low")), _qty(rr.get("high"))
    ref = f"reference {lo or ''}-{hi or ''}".replace(" -", "-") if (lo or hi) else (rr.get("text") and f"reference {rr['text']}")
    flag = "; ".join(x for x in (interp, ref) if x)
    start, end = r.get("effectiveDateTime") or _period(r.get("effectivePeriod"))[0], _period(r.get("effectivePeriod"))[1]
    rest = _join(f"{value} ({flag})" if value and flag else value or (f"({flag})" if flag else None),
                 "; ".join(comps) or None, _cc(r.get("bodySite")),
                 (r.get("note") or [{}])[0].get("text"), _span(start, end))
    return _sentence(label, name, rest), start, end


def _medication_request(r: dict, ctx: Context):
    disp = r.get("dispenseRequest") or {}
    vstart, vend = _period(disp.get("validityPeriod"))
    start = r.get("authoredOn") or vstart
    dose = _join(*[_dose(d) for d in r.get("dosageInstruction") or []][:2])
    rest = _join(dose, f"from {_span(start, vend)}" if start or vend else None,
                 f"status {r['status']}" if r.get("status") else None)
    return _sentence("Medication order", _med_name(r, ctx), rest), start, vend


def _medication_administration(r: dict, ctx: Context):
    start = r.get("effectiveDateTime") or _period(r.get("effectivePeriod"))[0]
    end = _period(r.get("effectivePeriod"))[1]
    rest = _join(_dose(r.get("dosage")), _span(start, end), f"status {r['status']}" if r.get("status") not in (None, "completed") else None)
    return _sentence("Medication given", _med_name(r, ctx), rest), start, end


def _medication_dispense(r: dict, ctx: Context):
    when = r.get("whenHandedOver") or r.get("whenPrepared")
    if not when:
        for ref in r.get("authorizingPrescription") or []:
            when = ctx.requests.get(_ref_id(ref) or "", (None, None))[0]
            if when:
                break
    dose = _join(*[_dose(d) for d in r.get("dosageInstruction") or []][:1])
    rest = _join(f"quantity {_qty(r.get('quantity'))}" if _qty(r.get("quantity")) else None, dose, _dt(when))
    return _sentence("Medication dispensed", _med_name(r, ctx), rest), when, None


def _medication_statement(r: dict, ctx: Context):
    when = r.get("dateAsserted") or r.get("effectiveDateTime") or _period(r.get("effectivePeriod"))[0]
    return _sentence("Medication the patient reported taking", _med_name(r, ctx), _join(_dt(when))), when, None


def _encounter_span(r: dict, ctx: Context) -> Tuple[Optional[str], Optional[str]]:
    eid = _ref_id(r.get("encounter") or r.get("context"))
    s, e, _ = ctx.encounters.get(eid or "", (None, None, None))
    return s, e


def _condition(r: dict, ctx: Context):
    start = r.get("onsetDateTime") or r.get("recordedDate")
    end = r.get("abatementDateTime")
    es, ee = _encounter_span(r, ctx)
    cat = _ccs(r.get("category"))
    when = _span(start, end) or (f"during the stay {_span(es, ee)}" if es or ee else None)
    rest = _join(_code_label(r.get("code")) and f"({_code_label(r.get('code'))})", cat and cat.lower(), when)
    return _sentence("Diagnosis", _cc(r.get("code")), rest).replace(", (", " ("), start or es, end or ee


def _procedure(r: dict, ctx: Context):
    start = r.get("performedDateTime") or _period(r.get("performedPeriod"))[0]
    end = _period(r.get("performedPeriod"))[1]
    es, ee = _encounter_span(r, ctx)
    when = _span(start, end) or (f"during the stay {_span(es, ee)}" if es or ee else None)
    rest = _join(_code_label(r.get("code")) and f"({_code_label(r.get('code'))})", _cc(r.get("bodySite")) if isinstance(r.get("bodySite"), dict) else _ccs(r.get("bodySite")), when)
    return _sentence("Procedure", _cc(r.get("code")), rest).replace(", (", " ("), start or es, end or ee


def _encounter(r: dict, ctx: Context):
    start, end = _period(r.get("period"))
    cls = r.get("class") or {}
    kind = cls.get("display") or cls.get("code")
    hosp = r.get("hospitalization") or {}
    locs = [ctx.locations.get(_ref_id(l.get("location")) or "") for l in r.get("location") or []]
    rest = _join(_span(start, end), _ccs(r.get("type")), f"service {_cc(r.get('serviceType'))}" if r.get("serviceType") else None,
                 f"admitted from {_cc(hosp.get('admitSource')).lower()}" if _cc(hosp.get("admitSource")) else None,
                 f"discharged to {_cc(hosp.get('dischargeDisposition')).lower()}" if _cc(hosp.get("dischargeDisposition")) else None,
                 ("units " + ", ".join(dict.fromkeys(l for l in locs if l))) if any(locs) else None)
    return _sentence("Hospital encounter", kind, rest), start, end


def _specimen(r: dict, ctx: Context):
    col = r.get("collection") or {}
    when = col.get("collectedDateTime") or _period(col.get("collectedPeriod"))[0]
    return _sentence("Specimen", _cc(r.get("type")), _join(_dt(when))), when, None


def _patient(r: dict, ctx: Context):
    ext = []
    for e in r.get("extension") or []:
        for sub in e.get("extension") or []:
            if sub.get("url") == "text" and sub.get("valueString"):
                ext.append(sub["valueString"])
    rest = _join(f"born {r['birthDate']}" if r.get("birthDate") else None,
                 f"died {_dt(r['deceasedDateTime'])}" if r.get("deceasedDateTime") else None,
                 _marital(r.get("maritalStatus")),
                 "; ".join(ext) or None,
                 _ccs([c.get("language") for c in r.get("communication") or []]) and f"language {_ccs([c.get('language') for c in r.get('communication') or []])}")
    return _sentence("Patient", r.get("gender"), rest), r.get("birthDate"), r.get("deceasedDateTime")


def _marital(cc: Optional[dict]) -> Optional[str]:
    if not cc:
        return None
    _, code, display = _coding(cc)
    word = display or MARITAL.get((code or "").upper()) or cc.get("text")
    return f"marital status {word.lower()}" if word else None


RENDERERS = {
    "Observation": _observation,
    "MedicationRequest": _medication_request,
    "MedicationAdministration": _medication_administration,
    "MedicationDispense": _medication_dispense,
    "MedicationStatement": _medication_statement,
    "Condition": _condition,
    "Procedure": _procedure,
    "Encounter": _encounter,
    "Specimen": _specimen,
    "Patient": _patient,
}


def _fallback(r: dict, ctx: Context):
    when = next((r.get(k) for k in ("effectiveDateTime", "date", "issued", "recordedDate", "authoredOn") if r.get(k)), None)
    return _sentence(r.get("resourceType", "Record"), _cc(r.get("code")) or _cc(r.get("type")), _join(_dt(when))), when, None


def render(resource: dict, ctx: Optional[Context] = None) -> RecordText:
    ctx = ctx or Context()
    rt = resource.get("resourceType", "")
    text, start, end = RENDERERS.get(rt, _fallback)(resource, ctx)
    text = re.sub(r"\s+", " ", text).strip()
    code_res = resource.get("code") if rt not in ("MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement") \
        else resource.get("medicationCodeableConcept")
    system, code, display = _coding(code_res)
    if rt.startswith("Medication") and not display:
        display = _med_name(resource, ctx)
    cats = resource.get("category")
    cat = _ccs(cats) if isinstance(cats, list) else _cc(cats) if isinstance(cats, dict) else None
    return RecordText(text=text, fields={
        "resource_type": rt, "code_system": system, "code": code, "code_display": display,
        "category": cat, "date": start, "date_end": end,
    })


def build_context(resources) -> Context:
    """One pass over Medication, Encounter and Location resources (any iterable of dicts)."""
    ctx = Context()
    mixes: List[dict] = []
    requests: List[dict] = []
    for r in resources:
        t = r.get("resourceType")
        if t == "Medication":
            ids = {(i.get("system") or "").rsplit("/", 1)[-1]: i.get("value") for i in r.get("identifier") or []}
            name = ids.get("mimic-medication-name") or (r.get("code") or {}).get("text") or next(
                (c.get("display") for c in (r.get("code") or {}).get("coding") or [] if c.get("display")), None)
            if name:
                ctx.medications[r["id"]] = name
                if ids.get("mimic-medication-formulary-drug-cd"):
                    ctx.formulary.setdefault(ids["mimic-medication-formulary-drug-cd"], name)
            elif r.get("ingredient"):
                mixes.append(r)
            else:
                ctx.medications[r["id"]] = _cc(r.get("code")) or "unnamed medication"
        elif t == "MedicationRequest":
            requests.append(r)
        elif t == "Encounter":
            s, e = _period(r.get("period"))
            ctx.encounters[r["id"]] = (s, e, (r.get("class") or {}).get("code"))
        elif t == "Location":
            ctx.locations[r["id"]] = r.get("name") or "unnamed unit"
    for r in mixes:  # a mix is named by its ingredients
        parts = [ctx.medications.get(_ref_id(i.get("itemReference")) or "") for i in r["ingredient"]]
        ctx.medications[r["id"]] = " + ".join(p for p in parts if p) or "unnamed medication mix"
    for r in requests:  # resolved after all Medications are known
        vstart = _period((r.get("dispenseRequest") or {}).get("validityPeriod"))[0]
        ctx.requests[r["id"]] = (r.get("authoredOn") or vstart, _med_name(r, ctx))
    return ctx
