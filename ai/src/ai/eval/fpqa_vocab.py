"""
Cohort vocabulary for the exact-value extractor (METRICS_v2 sections 1 and 3).

For each name category used by a FHIRPath-QA template, every display name that occurs in the
cohort's NDJSON (all 100 patients plus shared resources). The extractor uses it to read which
names of the right kind an answer states, identically for both arms; the confident-wrong rule
uses the drug and diagnosis lists. Built from data only, never from questions or answers.

    python eval/fpqa_vocab.py NDJSON_DIR OUT.json

The output is derived from the ODbL MIMIC-IV FHIR demo: keep it out of git.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

NDC = "mimic-medication-ndc"
FORM = "mimic-medication-formulary-drug-cd"
NAME = "mimic-medication-name"

# category -> (files, how to read names)
SOURCES = {
    "lab": (["MimicObservationLabevents"], "code"),
    "procedure": (["MimicProcedure", "MimicProcedureICU", "MimicProcedureED"], "code"),
    "micro_test": (["MimicObservationMicroTest"], "code"),
    "organism": (["MimicObservationMicroOrg"], "code_value"),
    "specimen": (["MimicSpecimen", "MimicSpecimenLab"], "type"),
    "output": (["MimicObservationOutputevents"], "code"),
    "careunit": (["MimicLocation"], "name"),
    "admission_type": (["MimicEncounter", "MimicEncounterED", "MimicEncounterICU"], "enc_type"),
    "diagnosis": (["MimicCondition", "MimicConditionED"], "code"),
}


def _displays(cc, codes: bool = False) -> list[str]:
    if not isinstance(cc, dict):
        return []
    out = [c.get("display") for c in cc.get("coding") or []]
    if codes:   # MIMIC specimen types carry the name as the code ("Blood") with no display
        out += [c.get("code") for c in cc.get("coding") or []]
    out.append(cc.get("text"))
    return [x for x in out if isinstance(x, str) and x.strip()]


def _lines(d: Path, stem: str):
    p = d / f"{stem}.ndjson.gz"
    if not p.exists():
        return
    with gzip.open(p, "rt", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def build(d: Path) -> dict:
    vocab: dict[str, set[str]] = {k: set() for k in SOURCES}
    for cat, (stems, how) in SOURCES.items():
        for stem in stems:
            for r in _lines(d, stem):
                if how == "code":
                    vocab[cat].update(_displays(r.get("code")))
                elif how == "code_value":
                    vocab[cat].update(_displays(r.get("code")) + _displays(r.get("valueCodeableConcept")))
                elif how == "type":
                    vocab[cat].update(_displays(r.get("type"), codes=True))
                elif how == "name":
                    if r.get("name"):
                        vocab[cat].add(r["name"])
                elif how == "enc_type":
                    for t in r.get("type") or []:
                        vocab[cat].update(_displays(t))
    drugs: dict[str, list[str]] = {}   # one entry per drug identity (Medication id or bare name)
    for r in _lines(d, "MimicMedication"):
        ids = {(i.get("system") or "").rsplit("/", 1)[-1]: i.get("value") for i in r.get("identifier") or []}
        group = [ids.get(NDC), ids.get(FORM), ids.get(NAME)]
        group = [g for g in group if g]
        if group:
            drugs[r["id"]] = group
    for stem in ("MimicMedicationRequest", "MimicMedicationDispense", "MimicMedicationDispenseED",
                 "MimicMedicationAdministration", "MimicMedicationAdministrationICU", "MimicMedicationStatementED"):
        for r in _lines(d, stem):
            for c in (r.get("medicationCodeableConcept") or {}).get("coding") or []:
                if c.get("code") and (c.get("system") or "").endswith(NAME):
                    drugs.setdefault("name:" + c["code"], [c["code"]])
    mixes = {}   # identifier "name--form--ndc_name--form--ndc": the drug is named by all its ingredients
    for r in _lines(d, "MimicMedicationMix"):
        for i in r.get("identifier") or []:
            if (i.get("system") or "").endswith("medication-mix") and i.get("value"):
                mixes[i["value"]] = [part.split("--")[0].strip() for part in i["value"].split("_")]
    vocab["lab"] |= vocab["micro_test"]   # FHIRPath-QA lab-name answers include microbiology tests (GRAM STAIN)
    out = {k: sorted(v) for k, v in vocab.items()}
    out["drug_mixes"] = mixes
    out["drug_alias_groups"] = sorted({tuple(g) for g in drugs.values()})
    out["drug_names"] = sorted({g[-1] for g in drugs.values()} | {n for m in mixes.values() for n in m})
    out["sex"] = ["female", "male", "other", "unknown"]
    return out


if __name__ == "__main__":
    v = build(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(v, ensure_ascii=False, indent=0))
    print({k: len(x) for k, x in v.items()})
