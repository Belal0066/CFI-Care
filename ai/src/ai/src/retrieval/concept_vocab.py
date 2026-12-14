"""
Concept names of the cohort's records (the data dictionary, never questions or answers): lab,
chart/vital, microbiology, output, drug, diagnosis and procedure names, from the MIMIC NDJSON.
The query planner matches them in a question to boost records that name the same concept.

    python -m src.retrieval.concept_vocab NDJSON_DIR OUT.json

The output derives from the ODbL MIMIC-IV FHIR demo: keep it out of git.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

SOURCES = {
    "lab": ["MimicObservationLabevents"],
    "chart": ["MimicObservationChartevents", "MimicObservationVitalSignsED", "MimicObservationDatetimeevents",
              "MimicObservationED"],
    "micro": ["MimicObservationMicroTest", "MimicObservationMicroOrg"],
    "output": ["MimicObservationOutputevents"],
    "diagnosis": ["MimicCondition", "MimicConditionED"],
    "procedure": ["MimicProcedure", "MimicProcedureICU", "MimicProcedureED"],
    "drug_admin": ["MimicMedicationAdministration", "MimicMedicationAdministrationICU",
                   "MimicMedicationStatementED", "MimicMedicationDispenseED"],
}
MED_NAME = "mimic-medication-name"


def _names(cc) -> list[str]:
    if not isinstance(cc, dict):
        return []
    out = [c.get("display") for c in cc.get("coding") or []] + [cc.get("text")]
    out += [c.get("code") for c in cc.get("coding") or [] if (c.get("system") or "").endswith(MED_NAME)]
    return [x.strip() for x in out if isinstance(x, str) and x.strip()]


def _lines(d: Path, stem: str):
    p = d / f"{stem}.ndjson.gz"
    if p.exists():
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                yield json.loads(line)


def build(d: Path) -> dict[str, list[str]]:
    out: dict[str, set[str]] = {k: set() for k in SOURCES}
    out["drug"] = set()
    for kind, stems in SOURCES.items():
        for stem in stems:
            for r in _lines(d, stem):
                out[kind].update(_names(r.get("code")))
                out["drug"].update(_names(r.get("medicationCodeableConcept")))
    for r in _lines(d, "MimicMedication"):
        for i in r.get("identifier") or []:
            if (i.get("system") or "").endswith(MED_NAME) and i.get("value"):
                out["drug"].add(i["value"].strip())
    for r in _lines(d, "MimicMedicationRequest"):
        out["drug"].update(_names(r.get("medicationCodeableConcept")))
    out["drug"] |= out.pop("drug_admin")
    return {k: sorted(v) for k, v in out.items()}


if __name__ == "__main__":
    v = build(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(v, ensure_ascii=False))
    print({k: len(x) for k, x in v.items()})
