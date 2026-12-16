"""
Per-patient clinical event tables (SQL-on-FHIR, SQLite) built from the MIMIC-IV FHIR NDJSON.

One row per clinical event, with the patient id on every row:

  events(patient_id, resource_type, resource_id, kind, concept, value_num, value_text, unit,
         time_local, time_end_local, encounter_id, route, extra)
  patients(patient_id, gender, birth_date)

`kind` comes from the source file (lab, chart, vital_ed, micro_test, micro_org, output, input,
med_request, med_admin, dispense, med_statement, condition, procedure, encounter_hosp,
encounter_icu, encounter_ed, specimen). `time_local` is the record's own clock time
(YYYY-MM-DDTHH:MM:SS, offset dropped), the reading clinicians and the questions use.
Drug names and condition/procedure dates reuse the record renderer's resolution
(src.ingestion.record_text), so the tables and the index agree.

The schema was designed from DEV questions only. Built offline once:

    python -m src.fhirdb.tables NDJSON_DIR OUT.sqlite
"""
from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from pathlib import Path
from typing import Iterator, Optional

from src.ingestion.record_text import _cc, _med_name, _period, _ref_id, build_context

KIND_BY_STEM = {
    "MimicObservationLabevents": "lab", "MimicObservationChartevents": "chart",
    "MimicObservationDatetimeevents": "chart", "MimicObservationVitalSignsED": "vital_ed",
    "MimicObservationED": "chart", "MimicObservationMicroTest": "micro_test",
    "MimicObservationMicroOrg": "micro_org", "MimicObservationMicroSusc": "micro_susc",
    "MimicObservationOutputevents": "output", "MimicMedicationAdministrationICU": "input",
    "MimicMedicationAdministration": "med_admin", "MimicMedicationRequest": "med_request",
    "MimicMedicationDispense": "dispense", "MimicMedicationDispenseED": "dispense",
    "MimicMedicationStatementED": "med_statement", "MimicCondition": "condition",
    "MimicConditionED": "condition", "MimicProcedure": "procedure", "MimicProcedureICU": "procedure",
    "MimicProcedureED": "procedure", "MimicEncounter": "encounter_hosp", "MimicEncounterICU": "encounter_icu",
    "MimicEncounterED": "encounter_ed", "MimicSpecimen": "specimen", "MimicSpecimenLab": "specimen",
}
SHARED_STEMS = ("MimicMedication", "MimicMedicationMix", "MimicLocation", "MimicOrganization")
SCHEMA = """
CREATE TABLE events (patient_id TEXT NOT NULL, resource_type TEXT, resource_id TEXT, kind TEXT, concept TEXT,
  value_num REAL, value_text TEXT, unit TEXT, time_local TEXT, time_end_local TEXT, encounter_id TEXT,
  route TEXT, extra TEXT);
CREATE TABLE patients (patient_id TEXT PRIMARY KEY, gender TEXT, birth_date TEXT);
"""
INDEXES = """
CREATE INDEX ev_pk ON events(patient_id, kind, time_local);
CREATE INDEX ev_pc ON events(patient_id, concept);
"""


def _lines(d: Path, stem: str) -> Iterator[dict]:
    p = d / f"{stem}.ndjson.gz"
    if p.exists():
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                yield json.loads(line)


def _local(ts: Optional[str]) -> Optional[str]:
    if not ts:
        return None
    t = ts[:19]
    return t if len(t) == 19 else (t + "T00:00:00")[:19] if len(t) == 10 else t


def _subject(r: dict) -> Optional[str]:
    return _ref_id(r.get("subject") or r.get("patient"))


def _qty(q) -> tuple[Optional[float], Optional[str]]:
    if not isinstance(q, dict) or q.get("value") is None:
        return None, None
    return float(q["value"]), q.get("unit") or q.get("code")


def index_products(ctx, resources) -> None:
    """Exact product of every medication row: Medication id -> its own codes (NDC, formulary) or its mix label, and
    MedicationRequest id -> Medication id (administrations and dispenses name the order they came from)."""
    ctx.med_codes, ctx.med_product, ctx.request_med = {}, {}, {}
    for r in resources:
        if r.get("resourceType") == "Medication":
            ids = [((i.get("system") or "").rsplit("/", 1)[-1], i.get("value")) for i in r.get("identifier") or []]
            mix = next((v for s, v in ids if s == "medication-mix" and v), None)
            if mix:
                ctx.med_product[r["id"]] = mix
            codes = [v for s, v in ids if v and s not in ("medication-mix", "mimic-medication-name")]
            codes += [c.get("code") for c in (r.get("code") or {}).get("coding") or [] if c.get("code")]
            if codes:
                ctx.med_codes[r["id"]] = list(dict.fromkeys(codes))
        elif r.get("resourceType") == "MedicationRequest" and r.get("medicationReference"):
            ctx.request_med[r["id"]] = _ref_id(r["medicationReference"])


def row_for(r: dict, kind: str, ctx) -> Optional[tuple]:
    pid = _subject(r)
    if not pid:
        return None
    t = r.get("resourceType")
    vnum = vtext = unit = route = None
    start = end = None
    concept = None
    extra: dict = {}
    enc = _ref_id(r.get("encounter") or r.get("context"))
    if t == "Observation":
        concept = _cc(r.get("code"))
        vnum, unit = _qty(r.get("valueQuantity"))
        vtext = _cc(r.get("valueCodeableConcept")) or r.get("valueString") or r.get("valueDateTime")
        if r.get("valueInteger") is not None:
            vnum = float(r["valueInteger"])
        start = r.get("effectiveDateTime") or _period(r.get("effectivePeriod"))[0] or r.get("issued")
        end = _period(r.get("effectivePeriod"))[1]
        if r.get("interpretation"):
            extra["interpretation"] = _cc((r.get("interpretation") or [{}])[0])
        rr = (r.get("referenceRange") or [{}])[0]
        if rr.get("low") or rr.get("high"):
            extra["ref_low"] = (rr.get("low") or {}).get("value")
            extra["ref_high"] = (rr.get("high") or {}).get("value")
        if r.get("specimen"):
            extra["specimen_id"] = _ref_id(r.get("specimen"))
        if r.get("derivedFrom"):      # organism -> its microbiology test; susceptibility -> its organism
            extra["derived_from"] = _ref_id((r.get("derivedFrom") or [{}])[0])
    elif t in ("MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement"):
        concept = _med_name(r, ctx)
        codes = [c.get("code") for c in ((r.get("medicationCodeableConcept") or {}).get("coding") or []) if c.get("code")]
        rev = getattr(ctx, "_codes_by_name", None)
        if rev is None:
            rev = {}
            for code, name in ctx.formulary.items():
                rev.setdefault(name, []).append(code)
            ctx._codes_by_name = rev
        req = _ref_id(r.get("request") or (r.get("authorizingPrescription") or [{}])[0])
        med = _ref_id(r.get("medicationReference")) or getattr(ctx, "request_med", {}).get(req or "")
        exact = getattr(ctx, "med_codes", {}).get(med or "")
        # this record's own product; the codes of every product with that name only when the product is unknown
        codes += exact or ([] if getattr(ctx, "med_product", {}).get(med or "") else rev.get(concept or "", [])[:3])
        if getattr(ctx, "med_product", {}).get(med or ""):
            extra["product"] = ctx.med_product[med]
        if codes:
            extra["codes"] = list(dict.fromkeys(codes))
        if r.get("medicationReference"):   # the Medication resource (one product), for "how many medications"
            extra["med_ref"] = _ref_id(r.get("medicationReference"))
        if t == "MedicationRequest":
            di = (r.get("dosageInstruction") or [{}])[0]
            vnum, unit = _qty(((di.get("doseAndRate") or [{}])[0]).get("doseQuantity"))
            route = _cc(di.get("route"))
            start = r.get("authoredOn") or _period((r.get("dispenseRequest") or {}).get("validityPeriod"))[0]
            end = _period((r.get("dispenseRequest") or {}).get("validityPeriod"))[1]
        elif t == "MedicationAdministration":
            dz = r.get("dosage") or {}
            vnum, unit = _qty(dz.get("dose"))
            route = _cc(dz.get("route"))
            start = r.get("effectiveDateTime") or _period(r.get("effectivePeriod"))[0]
            end = _period(r.get("effectivePeriod"))[1]
        elif t == "MedicationDispense":
            di = (r.get("dosageInstruction") or [{}])[0]
            route = _cc(di.get("route"))
            req = _ref_id((r.get("authorizingPrescription") or [{}])[0])
            start = r.get("whenHandedOver") or ctx.requests.get(req or "", (None, None))[0]
        else:
            start = r.get("dateAsserted") or r.get("effectiveDateTime")
    elif t in ("Condition", "Procedure"):
        concept = _cc(r.get("code"))
        es, ee, _ = ctx.encounters.get(enc or "", (None, None, None))
        if t == "Condition":
            start = r.get("onsetDateTime") or r.get("recordedDate") or es
            end = r.get("abatementDateTime") or (ee if not r.get("onsetDateTime") else None)
        else:
            start = r.get("performedDateTime") or _period(r.get("performedPeriod"))[0] or es
            end = _period(r.get("performedPeriod"))[1]
    elif t == "Encounter":
        cls = r.get("class") or {}
        concept = cls.get("display") or cls.get("code")
        start, end = _period(r.get("period"))
        hosp = r.get("hospitalization") or {}
        extra = {"type": "; ".join(filter(None, (_cc(x) for x in r.get("type") or []))) or None,
                 "admit_source": _cc(hosp.get("admitSource")),
                 "discharge": _cc(hosp.get("dischargeDisposition")),
                 "service": _cc(r.get("serviceType")),
                 "units": [ctx.locations.get(_ref_id(l.get("location")) or "") for l in r.get("location") or []] or None,
                 "part_of": _ref_id(r.get("partOf"))}
        enc = r["id"]
    elif t == "Specimen":
        concept = _cc(r.get("type")) or next((c.get("code") for c in (r.get("type") or {}).get("coding") or []), None)
        col = r.get("collection") or {}
        start = col.get("collectedDateTime") or _period(col.get("collectedPeriod"))[0]
    else:
        return None
    extra = {k: v for k, v in extra.items() if v not in (None, [], "")}
    return (pid, t, r["id"], kind, concept, vnum, vtext, unit, _local(start), _local(end), enc, route,
            json.dumps(extra) if extra else None)


def build(ndjson_dir: Path, out: Path) -> dict:
    d = Path(ndjson_dir)
    shared = [r for s in SHARED_STEMS for r in _lines(d, s)]
    enc_and_req = [r for s in ("MimicEncounter", "MimicEncounterICU", "MimicEncounterED", "MimicMedicationRequest")
                   for r in _lines(d, s)]
    ctx = build_context(shared + enc_and_req)
    index_products(ctx, shared + enc_and_req)
    if out.exists():
        out.unlink()
    con = sqlite3.connect(out)
    con.executescript(SCHEMA)
    counts: dict[str, int] = {}
    for stem, kind in KIND_BY_STEM.items():
        batch = []
        for r in _lines(d, stem):
            row = row_for(r, kind, ctx)
            if row:
                batch.append(row)
            if len(batch) >= 20000:
                con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                counts[kind] = counts.get(kind, 0) + len(batch)
                batch = []
        if batch:
            con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            counts[kind] = counts.get(kind, 0) + len(batch)
    pats = [(r["id"], r.get("gender"), r.get("birthDate")) for r in _lines(d, "MimicPatient")]
    con.executemany("INSERT INTO patients VALUES (?,?,?)", pats)
    con.executescript(INDEXES)
    con.commit()
    con.close()
    return {"events_by_kind": counts, "patients": len(pats)}


if __name__ == "__main__":
    print(json.dumps(build(Path(sys.argv[1]), Path(sys.argv[2])), indent=1))
