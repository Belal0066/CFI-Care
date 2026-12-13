"""Build data.js for the Clinical RAG console.

Usage: python build_data.py INPUT_DIR OUT_DIR
INPUT_DIR holds: rag_patients.json, rag_questions.json, index_manifest.json, index-p0.jsonl, index-p1.jsonl
and optionally results.json (filled in as the evaluation runs; see the console's "How to update" tab).
Read-only on everything; writes OUT_DIR/data.js only.
"""
import json
import statistics as st
import sys
import time
from collections import Counter
from pathlib import Path

FAMILIES = [
    ("ICU chart events", ["MimicObservationChartevents"]),
    ("Lab results", ["MimicObservationLabevents", "MimicSpecimenLab", "MimicSpecimen"]),
    ("Medications", ["MimicMedicationAdministration", "MimicMedicationAdministrationICU", "MimicMedicationRequest",
                     "MimicMedicationDispense", "MimicMedicationDispenseED", "MimicMedicationStatementED",
                     "MimicMedication", "MimicMedicationMix"]),
    ("Other observations", ["MimicObservationDatetimeevents", "MimicObservationOutputevents",
                            "MimicObservationVitalSignsED", "MimicObservationED", "MimicObservationMicroTest",
                            "MimicObservationMicroSusc", "MimicObservationMicroOrg"]),
    ("Conditions, procedures, encounters", ["MimicCondition", "MimicConditionED", "MimicProcedure", "MimicProcedureED",
                                            "MimicProcedureICU", "MimicEncounter", "MimicEncounterED",
                                            "MimicEncounterICU", "MimicPatient", "MimicLocation", "MimicOrganization"]),
]
FAM_OF = {t: f for f, ts in FAMILIES for t in ts}


def main(inp: Path, out: Path) -> None:
    P = json.loads((inp / "rag_patients.json").read_text())
    Q = json.loads((inp / "rag_questions.json").read_text())
    man = json.loads((inp / "index_manifest.json").read_text())
    shards = []
    for part in ("p0", "p1"):
        for line in (inp / f"index-{part}.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                shards.append({"file": r["file"], "stream": part, "points": r["points"], "sha256": r["sha256"]})

    indexed = Counter()
    for p in P["patients"]:
        indexed.update(p["types"])
    by_type = [{"type": t, "source": P["by_type"][t], "indexed": indexed.get(t, 0),
                "family": FAM_OF.get(t, "Other"), "avg_bytes": round(P["bytes"][t] / P["by_type"][t])}
               for t in sorted(P["by_type"], key=lambda k: -P["by_type"][k])]

    gold = Counter(g for q in Q for g in q["gold"] if g)
    fam_index, fam_gold = Counter(), Counter()
    for t, n in indexed.items():
        fam_index[FAM_OF[t]] += n
    for t, n in gold.items():
        fam_gold[FAM_OF[t]] += n
    families = [{"family": f, "index": fam_index[f], "gold": fam_gold[f]} for f, _ in FAMILIES]

    size = {p["id"]: p["total"] for p in P["patients"]}
    questions = [{**q, "patient_size": size.get(q["patient"])} for q in Q]
    totals = sorted(p["total"] for p in P["patients"])
    evals = [p["total"] for p in P["patients"] if p["eval"]]

    results_path = inp / "results.json"
    results = json.loads(results_path.read_text()) if results_path.exists() else {}

    data = {
        "generated": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "manifest": man,
        "shards": shards,
        "by_type": by_type,
        "families": families,
        "patients": sorted(P["patients"], key=lambda p: -p["total"]),
        "patient_stats": {"n": len(totals), "min": totals[0], "median": st.median(totals),
                          "p90": totals[int(0.9 * len(totals))], "max": totals[-1],
                          "eval_median": st.median(evals), "eval_n": len(evals),
                          "top10_share": sum(totals[-10:]) / sum(totals)},
        "source_lines": sum(P["by_type"].values()),
        "shared_skipped": P["unref"],
        "questions": questions,
        "gold_total": sum(gold.values()),
        "results": results,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.js").write_text("window.RAG = " + json.dumps(data) + ";\n")
    print("data.js:", len(data["patients"]), "patients,", len(shards), "shards,", len(questions), "questions,",
          len(results), "result blocks")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
