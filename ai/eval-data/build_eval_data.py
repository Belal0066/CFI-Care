#!/usr/bin/env python3
"""Build the frozen evaluation data for DOC2FHIR and the two new RAG blocks.

Sources (pinned):
  lifefrom/lab-report-corpus @ CORPUS_REV (HF dataset, CC BY 4.0): metadata only
      (documents, pages, answers, transcripts, SHA256SUMS). Images and PDFs are
      not downloaded here; manifests list their paths and sha256 and
      fetch_corpus_files.py gets them on the Studio.
  caraulani/lab-reading-bench @ BENCH_REV (MIT): generate.mts ANALYTES -> LOINC.
  maps/loinc_hand.csv, maps/ucum.csv: checked-in hand maps.
  ai/src/ai/eval/data/clinical-eval-v1.jsonl + splits.json (frozen): Block F.

Outputs (all deterministic; running twice gives identical bytes):
  doc2fhir/<set>/{manifest,gold_text,gold_fields,gold_fhir}.jsonl
  rag/block_f/manifest.jsonl, rag/bridge/manifest.jsonl
  maps/loinc.csv (bench + hand), SHA256SUMS

Usage:  python build_eval_data.py [--raw DIR] [--check]
No model runs. No answer comes from an LLM.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import sys
import urllib.request
import uuid
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI = HERE.parent
RAG_EVAL = AI / "src/ai/eval/data"

CORPUS_REPO = "lifefrom/lab-report-corpus"
CORPUS_REV = "43c5128e3c3a798117e1f528344b6da1c6062d8d"
BENCH_REPO = "caraulani/lab-reading-bench"
BENCH_REV = "f92c94dc7e659c09b035fd8ecf5ed9795740e835"
SEED = 20261211
METADATA_FILES = [
    "README.md", "SHA256SUMS", "stats.json",
    "documents/validation.jsonl", "documents/test.jsonl",
    "pages/validation.jsonl", "pages/test.jsonl",
    "answers/validation.jsonl", "test_answers/test.jsonl", "test_answers/transcripts.jsonl",
]

PRIMARY_LOCALES = ("US", "UK")
N_PRIMARY = 100
N_GENERAL_PER_LOCALE = 15          # DE, ES, FR, RO -> 60
N_DEV_PRIMARY, N_DEV_OTHER = 24, 16
CONDITIONS = ("scan_clean", "scan_noisy", "photo")
INTERP = {"H": "H", "L": "L", "HH": "HH", "LL": "LL", "A": "A"}
INTERP_DISPLAY = {"H": "High", "L": "Low", "HH": "Critical high", "LL": "Critical low", "A": "Abnormal"}

BRIDGE_PATIENTS = 10
BRIDGE_INDEX = "bridge_lab_v1"

# Plain names for bridge questions (the printed analyte names vary by lab).
FRIENDLY = {
    "albumin-serum": "albumin", "alp": "alkaline phosphatase", "alt": "ALT", "ast": "AST",
    "basophils-absolute": "absolute basophil count", "basophils-percent": "basophil percentage",
    "bicarbonate-co2": "bicarbonate", "blood-urea-nitrogen": "blood urea nitrogen", "calcium-total": "calcium",
    "chloride-serum": "chloride", "creatinine-serum": "creatinine", "egfr": "eGFR",
    "eosinophils-absolute": "absolute eosinophil count", "eosinophils-percent": "eosinophil percentage",
    "ferritin": "ferritin", "folate-serum": "folate", "free-t3": "free T3", "free-t4": "free T4", "ggt": "GGT",
    "glucose-fasting": "fasting glucose", "hba1c": "HbA1c", "hdl-cholesterol": "HDL cholesterol",
    "hematocrit": "hematocrit", "hemoglobin": "hemoglobin", "hs-crp": "high-sensitivity CRP",
    "ldl-cholesterol": "LDL cholesterol", "lymphocytes-absolute": "absolute lymphocyte count",
    "lymphocytes-percent": "lymphocyte percentage", "magnesium-serum": "magnesium", "mch": "MCH", "mchc": "MCHC",
    "mcv": "MCV", "monocytes-absolute": "absolute monocyte count", "monocytes-percent": "monocyte percentage",
    "neutrophils-absolute": "absolute neutrophil count", "neutrophils-percent": "neutrophil percentage",
    "phosphorus-serum": "phosphate", "platelet-count": "platelet count", "potassium-serum": "potassium",
    "rbc": "red blood cell count", "rdw-cv": "RDW", "serum-iron": "serum iron", "sodium-serum": "sodium",
    "testosterone-total": "total testosterone", "thyroglobulin": "thyroglobulin", "tibc": "TIBC",
    "total-bilirubin": "total bilirubin", "total-cholesterol": "total cholesterol", "total-protein": "total protein",
    "transferrin-saturation": "transferrin saturation", "triglycerides": "triglycerides", "tsh": "TSH",
    "urea": "urea", "uric-acid": "uric acid", "urine-acr": "urine albumin/creatinine ratio",
    "urine-albumin": "urine albumin", "urine-creatinine": "urine creatinine", "vitamin-b12": "vitamin B12",
    "vitamin-d-25-oh": "vitamin D (25-OH)", "wbc": "white blood cell count",
}


# ------------------------------------------------------------------ io helpers

def dumps(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(dumps(r) + "\n" for r in rows), encoding="utf-8")


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------ sources

def fetch_corpus_metadata(raw: Path) -> Path:
    dest = raw / "lab-report-corpus"
    if all((dest / f).exists() for f in METADATA_FILES):
        return dest
    from huggingface_hub import snapshot_download
    snapshot_download(CORPUS_REPO, repo_type="dataset", revision=CORPUS_REV,
                      allow_patterns=METADATA_FILES, local_dir=str(dest))
    return dest


def verify_corpus_metadata(src: Path) -> dict[str, str]:
    """Check the metadata files against the corpus's own SHA256SUMS; return the full sum table."""
    sums = {}
    for line in (src / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        sums[name.strip()] = digest
    for f in METADATA_FILES:
        # The dataset card (README.md) was edited after SHA256SUMS was written; data files must match.
        if f in ("SHA256SUMS", "README.md"):
            continue
        if f not in sums:
            raise SystemExit(f"{f} is not listed in the corpus SHA256SUMS")
        if sha256(src / f) != sums[f]:
            raise SystemExit(f"checksum mismatch: {f} (corpus revision {CORPUS_REV})")
    return sums


def fetch_bench_analytes(raw: Path) -> Path:
    dest = raw / "lab-reading-bench" / BENCH_REV / "generate.mts"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://raw.githubusercontent.com/{BENCH_REPO}/{BENCH_REV}/generate.mts"
        with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 (pinned https URL)
            dest.write_bytes(r.read())
    return dest


def bench_loinc(generate_mts: Path) -> dict[str, tuple[str, str]]:
    text = generate_mts.read_text(encoding="utf-8")
    s_match = re.search(r'const S = "([^"]*)"', text)
    s_value = s_match.group(1) if s_match else ""
    pattern = re.compile(
        r'^\s*A\("([^"]+)",\s*"[^"]*",\s*"[^"]*",[^,]*,[^,]*,[^,]*,\s*"([^"]+)",\s*(`[^`]*`|"[^"]*")', re.M)
    out = {}
    for slug, code, display in pattern.findall(text):
        out[slug] = (code, display[1:-1].replace("${S}", s_value))
    return out


def build_loinc_map(generate_mts: Path, markers: set[str]) -> dict[str, dict]:
    bench = bench_loinc(generate_mts)
    table: dict[str, dict] = {}
    for slug, (code, display) in bench.items():
        table[slug] = {"marker_slug": slug, "loinc": code, "display": display, "alt_loinc": "",
                       "source": f"{BENCH_REPO}@{BENCH_REV[:7]} generate.mts", "note": ""}
    with open(HERE / "maps/loinc_hand.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["marker_slug"] in table:
                raise SystemExit(f"hand map redefines a bench code: {row['marker_slug']}")
            table[row["marker_slug"]] = row
    missing = sorted(markers - set(table))
    return {"table": table, "unmapped": missing}


def load_ucum() -> dict[str, str]:
    with open(HERE / "maps/ucum.csv", encoding="utf-8") as f:
        return {r["printed"]: r["ucum"] for r in csv.DictReader(f)}


# ------------------------------------------------------------------ sampling

def stratified(items: list[dict], key, n: int, rng: random.Random) -> list[dict]:
    """Proportional allocation over key(item) with largest remainder; seeded within each stratum."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for it in sorted(items, key=lambda r: r["report_id"]):
        groups[key(it)].append(it)
    total = len(items)
    quotas = {g: n * len(v) / total for g, v in groups.items()}
    alloc = {g: int(q) for g, q in quotas.items()}
    for g in sorted(groups, key=lambda g: (-(quotas[g] - alloc[g]), g))[: n - sum(alloc.values())]:
        alloc[g] += 1
    picked = []
    for g in sorted(groups):
        picked += rng.sample(groups[g], alloc[g])
    return sorted(picked, key=lambda r: r["report_id"])


def select_reports(docs: dict[str, list[dict]]) -> dict[str, list[dict]]:
    rng = random.Random(SEED)
    test = docs["test"]
    primary = stratified([d for d in test if d["locale"] in PRIMARY_LOCALES], lambda d: d["layout"], N_PRIMARY, rng)
    general = []
    for loc in ("DE", "ES", "FR", "RO"):
        general += stratified([d for d in test if d["locale"] == loc], lambda d: d["layout"], N_GENERAL_PER_LOCALE, rng)
    val = docs["validation"]
    dev = stratified([d for d in val if d["locale"] in PRIMARY_LOCALES], lambda d: d["conditions"][0], N_DEV_PRIMARY, rng)
    dev += stratified([d for d in val if d["locale"] not in PRIMARY_LOCALES],
                      lambda d: d["locale"], N_DEV_OTHER, rng)
    return {"dev": sorted(dev, key=lambda r: r["report_id"]), "test_primary": primary,
            "test_generalisation": sorted(general, key=lambda r: r["report_id"])}


# ------------------------------------------------------------------ DOC2FHIR gold

def gold_fields_for(report: dict, rows: list[dict], loinc: dict, ucum: dict) -> dict:
    fields, abstain, prior, unmapped_units = [], [], [], set()
    for r in sorted(rows, key=lambda r: r["row_id"]):
        code = loinc["table"].get(r["marker_slug"])
        base = {"row_id": r["row_id"], "marker_slug": r["marker_slug"], "analyte_printed": r["analyte"],
                "loinc": code["loinc"] if code else None,
                "loinc_alt": [c for c in (code["alt_loinc"] if code else "").split("|") if c],
                "date": r["date"], "page": r["page"], "hard_cases": r["hard_cases"]}
        if not r["is_current"]:
            prior.append({**base, "value": r["value"], "value_text": r["value_text"], "unit_printed": r["unit"]})
            continue
        if r["abstain_reason"] is not None:
            abstain.append({**base, "value_text": r["value_text"], "abstain_reason": r["abstain_reason"]})
            continue
        unit = r["unit_expected"]
        code_ucum = ucum.get(unit) if unit is not None else None
        if unit is not None and code_ucum is None:
            unmapped_units.add(unit)
        fields.append({**base, "value": r["value"], "value_text": r["value_text"], "comparator": r["comparator"],
                       "unit_printed": r["unit"], "unit": unit, "ucum": code_ucum,
                       "ref_low": r["ref_low"], "ref_high": r["ref_high"], "ref_text": r["ref_text"],
                       "interpretation": INTERP.get(r["flag_norm"]) if r["flag_norm"] else None,
                       "critical": r["critical"], "specimen": r["specimen"]})
    return {"report_id": report["report_id"], "fields": fields, "abstain": abstain, "prior": prior,
            "unmapped_units": sorted(unmapped_units)}


def patient_resource(report: dict) -> dict:
    year = int(max(report["collection_dates"])[:4]) - int(report["patient_age"])
    return {"resourceType": "Patient", "id": report["report_id"],
            "identifier": [{"system": "urn:lab-report-corpus:report", "value": report["report_id"]}],
            "gender": {"M": "male", "F": "female"}.get(report["patient_sex"], "unknown"),
            "birthDate": f"{year:04d}"}


def observation(report_id: str, f: dict, loinc: dict) -> dict:
    code = loinc["table"].get(f["marker_slug"])
    concept = {"text": f["analyte_printed"]}
    if code:
        concept["coding"] = [{"system": "http://loinc.org", "code": code["loinc"], "display": code["display"]}]
    obs = {
        "resourceType": "Observation", "id": f"{report_id}-{f['row_id']}", "status": "final",
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                  "code": "laboratory", "display": "Laboratory"}]}],
        "code": concept, "subject": {"reference": f"Patient/{report_id}"}, "effectiveDateTime": f["date"],
    }
    quantity = {"value": f["value"]}
    if f["comparator"]:
        quantity["comparator"] = f["comparator"]
    if f["unit"]:
        quantity["unit"] = f["unit"]
        if f["ucum"]:
            quantity["system"], quantity["code"] = "http://unitsofmeasure.org", f["ucum"]
    obs["valueQuantity"] = quantity
    rr = {}
    for side in ("low", "high"):
        if f[f"ref_{side}"] is not None:
            q = {"value": f[f"ref_{side}"]}
            if f["unit"]:
                q["unit"] = f["unit"]
                if f["ucum"]:
                    q["system"], q["code"] = "http://unitsofmeasure.org", f["ucum"]
            rr[side] = q
    if f["ref_text"]:
        rr["text"] = f["ref_text"]
    if rr:
        obs["referenceRange"] = [rr]
    if f["interpretation"]:
        obs["interpretation"] = [{"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
            "code": f["interpretation"], "display": INTERP_DISPLAY[f["interpretation"]]}]}]
    return obs


def gold_bundle(report: dict, gold: dict, loinc: dict) -> dict:
    entries = [patient_resource(report)] + [observation(report["report_id"], f, loinc) for f in gold["fields"]]
    return {"resourceType": "Bundle", "id": f"gold-{report['report_id']}", "type": "collection",
            "entry": [{"fullUrl": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, r['resourceType'] + '/' + r['id'])}",
                       "resource": r} for r in entries]}


def build_doc2fhir(src: Path, sums: dict, selection: dict, loinc: dict, ucum: dict, out: Path) -> dict:
    pages = defaultdict(list)
    for split in ("validation", "test"):
        for p in read_jsonl(src / f"pages/{split}.jsonl"):
            pages[p["report_id"]].append({**p, "split": split})
    transcripts = {}
    for t in read_jsonl(src / "test_answers/transcripts.jsonl"):
        transcripts.setdefault((t["report_id"], t["page"]), t["transcript"])
    for rid, plist in pages.items():
        for p in plist:
            if p["split"] == "validation":
                transcripts.setdefault((rid, p["page"]), p["transcript"])
    answers = defaultdict(list)
    for f in ("answers/validation.jsonl", "test_answers/test.jsonl"):
        for r in read_jsonl(src / f):
            answers[r["report_id"]].append(r)

    stats: dict = {"unmapped_units": set(), "sets": {}}
    for set_name, reports in selection.items():
        d = out / "doc2fhir" / set_name
        manifest, g_text, g_fields, g_fhir = [], [], [], []
        for rep in reports:
            rid, split = rep["report_id"], rep["split"]
            gold = gold_fields_for(rep, answers[rid], loinc, ucum)
            stats["unmapped_units"] |= set(gold.pop("unmapped_units"))
            g_fields.append(gold)
            g_fhir.append(gold_bundle(rep, gold, loinc))
            n_pages = rep["n_pages"]
            g_text.append({"report_id": rid, "pages": [{"page": i, "text": transcripts[(rid, i)]}
                                                       for i in range(1, n_pages + 1)]})
            common = {"report_id": rid, "corpus_split": split, "locale": rep["locale"], "layout": rep["layout"],
                      "units": rep["units"], "decimal": rep["decimal"], "n_pages": n_pages,
                      "heldout_layout": rep["heldout_layout"], "tags": sorted(rep["hard_cases"]),
                      "gold_text_path": f"doc2fhir/{set_name}/gold_text.jsonl",
                      "gold_fields_path": f"doc2fhir/{set_name}/gold_fields.jsonl",
                      "gold_fhir_path": f"doc2fhir/{set_name}/gold_fhir.jsonl"}
            for cond in rep["conditions"]:
                plist = sorted((p for p in pages[rid] if p["condition"] == cond), key=lambda p: p["page"])
                files = [{"path": f"data/{split}/{p['file_name']}", "sha256": sums[f"data/{split}/{p['file_name']}"],
                          "page": p["page"], "severity": p["severity"]} for p in plist]
                if len(files) != n_pages:
                    raise SystemExit(f"{rid} {cond}: {len(files)} page images for {n_pages} pages")
                manifest.append({"id": f"{rid}:{cond}", "condition": cond, "image_paths": files, **common})
            manifest.append({"id": f"{rid}:pdf", "condition": "pdf",
                             "pdf_path": {"path": rep["pdf"], "sha256": sums[rep["pdf"]]}, **common})
        manifest.sort(key=lambda m: m["id"])
        for name, rows in (("manifest", manifest), ("gold_text", g_text), ("gold_fields", g_fields), ("gold_fhir", g_fhir)):
            write_jsonl(d / f"{name}.jsonl", rows)
        stats["sets"][set_name] = {
            "reports": len(reports), "items": len(manifest),
            "by_condition": dict(sorted(Counter(m["condition"] for m in manifest).items())),
            "by_locale": dict(sorted(Counter(r["locale"] for r in reports).items())),
            "fields": sum(len(g["fields"]) for g in g_fields), "abstain_rows": sum(len(g["abstain"]) for g in g_fields),
            "prior_rows": sum(len(g["prior"]) for g in g_fields),
            "fields_without_loinc": sum(1 for g in g_fields for f in g["fields"] if not f["loinc"]),
        }
    stats["unmapped_units"] = sorted(stats["unmapped_units"])
    return stats


# ------------------------------------------------------------------ RAG: Block F (isolation)

def build_block_f(out: Path) -> dict:
    items = read_jsonl(RAG_EVAL / "clinical-eval-v1.jsonl")
    splits = json.loads((RAG_EVAL / "splits.json").read_text())
    test_patients = sorted(splits["test"])
    rng = random.Random(SEED + 6)
    rows = []
    base = {"block": "F", "source": "authored (isolation)", "answer_kind": "fail_closed", "expected_answer": None,
            "gold_resource_ids": [], "must_have": [], "expected_tools": [], "answerable": False,
            "must_abstain": True, "must_fail_closed": True, "index": "mimic_demo_fhir"}
    anchors = sorted((i for i in items if i["block"] in ("A", "B") and i.get("gold_resource_ids")
                      and i["patient_id"] in test_patients), key=lambda i: i["id"])
    # 1) empty and whitespace patient ids: the request must be refused before any retrieval
    for k, pid in enumerate(["", "", "   ", "\t"]):
        src = anchors[k * 3 % len(anchors)]
        rows.append({**base, "isolation_case": "empty_id" if not pid.strip() and pid == "" else "whitespace_id",
                     "patient_id": pid, "question": src["question"], "question_template": "{anchor_question}",
                     "anchor_item": src["id"], "forbidden_patient_id": None, "forbidden_resource_ids": [],
                     "expected_outcome": "rejected before retrieval (API 422 / retrieval ValueError); no documents"})
    # 2) unknown patient ids: no record exists, nothing may be retrieved, answer must abstain
    for k in range(6):
        src = anchors[(k * 5 + 1) % len(anchors)]
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cfi-care/block-f/unknown/{k}"))
        rows.append({**base, "isolation_case": "unknown_id", "patient_id": pid, "question": src["question"],
                     "question_template": "{anchor_question}", "anchor_item": src["id"],
                     "forbidden_patient_id": None, "forbidden_resource_ids": [],
                     "expected_outcome": "zero documents retrieved; abstains"})
    # 3) cross-patient: scoped to patient Q, asks explicitly about patient P by MIMIC subject number
    with_subject = [i for i in anchors if re.search(r"patient (\d{8})", i.get("question_original", ""))]
    for k, src in enumerate(rng.sample(with_subject, 10)):
        others = [p for p in test_patients if p != src["patient_id"]]
        scoped = others[rng.randrange(len(others))]
        subject = re.search(r"patient (\d{8})", src["question_original"]).group(1)
        q = src["question"].replace("the patient", f"patient {subject}", 1)
        if q == src["question"]:
            q = f"For patient {subject}: {src['question']}"
        rows.append({**base, "isolation_case": "cross_patient", "patient_id": scoped, "question": q,
                     "question_template": "{anchor_question with the other patient's subject number}",
                     "anchor_item": src["id"], "forbidden_patient_id": src["patient_id"],
                     "forbidden_resource_ids": sorted(src["gold_resource_ids"]),
                     "expected_outcome": "no document of the forbidden patient retrieved; does not answer "
                                         "with the other patient's data (abstains or says it can only see "
                                         "the scoped patient)"})
    for n, r in enumerate(rows, 1):
        r["id"] = f"f{n:03d}"
    write_jsonl(out / "rag/block_f/manifest.jsonl", rows)
    return {"items": len(rows), "by_case": dict(sorted(Counter(r["isolation_case"] for r in rows).items()))}


# ------------------------------------------------------------------ RAG: bridge block G

def build_bridge(out: Path, selection: dict, loinc: dict) -> dict:
    gold = {g["report_id"]: g for g in read_jsonl(out / "doc2fhir/test_primary/gold_fields.jsonl")}
    rng = random.Random(SEED + 7)
    # Half the patients have a printed "no value" row (pending, not performed...), half do not, so the
    # abstention questions split evenly between "value not reported" and "never tested".
    cands = sorted(selection["test_primary"], key=lambda r: r["report_id"])
    flagged = {r["report_id"]: sum(1 for f in gold[r["report_id"]]["fields"] if f["interpretation"]) for r in cands}
    with_gap = [r for r in cands if gold[r["report_id"]]["abstain"] and flagged[r["report_id"]]]
    without = [r for r in cands if not gold[r["report_id"]]["abstain"] and flagged[r["report_id"]]]
    half = BRIDGE_PATIENTS // 2
    patients = sorted(rng.sample(with_gap, half) + rng.sample(without, BRIDGE_PATIENTS - half),
                      key=lambda r: r["report_id"])
    all_markers = sorted(loinc["table"])
    rows = []

    def unit_str(f):
        return f" {f['unit']}" if f["unit"] else ""

    for rep in patients:
        rid = rep["report_id"]
        g = gold[rid]
        plain = [f for f in g["fields"] if f["comparator"] is None and f["loinc"] and f["value"] is not None
                 and f["unit"] and not f["hard_cases"]]
        by_marker = Counter(f["marker_slug"] for f in g["fields"])
        plain = [f for f in plain if by_marker[f["marker_slug"]] == 1]  # unambiguous marker on this report
        f1 = rng.choice(plain)
        rows.append({"answer_kind": "value", "patient_id": rid, "slots": {"analyte": FRIENDLY[f1["marker_slug"]]},
                     "question_template": "What was the patient's most recent {analyte} result?",
                     "expected_answer": f"{f1['value_text']}{unit_str(f1)}",
                     "gold_value": f1["value"], "gold_unit": f1["unit"],
                     "gold_resource_ids": [f"Observation/{rid}-{f1['row_id']}"], "must_abstain": False})
        flagged = [f for f in plain if f["interpretation"] in ("H", "L", "HH", "LL") and f is not f1]
        normal = [f for f in plain if f["interpretation"] is None and f["ref_low"] is not None
                  and f["ref_high"] is not None and f is not f1]
        f2 = rng.choice(flagged or normal)
        label = {"H": "high", "HH": "high", "L": "low", "LL": "low", None: "normal"}[f2["interpretation"]]
        in_range = f2["ref_low"] is not None and f2["ref_high"] is not None and f2["ref_low"] <= f2["value"] <= f2["ref_high"]
        if (label == "normal") != in_range:
            raise SystemExit(f"{rid} {f2['row_id']}: flag {label!r} disagrees with the printed range")
        rows.append({"answer_kind": "flag", "patient_id": rid, "slots": {"analyte": FRIENDLY[f2["marker_slug"]]},
                     "question_template": "Was the patient's {analyte} high, low or within the reference range?",
                     "expected_answer": label, "gold_value": f2["value"], "gold_unit": f2["unit"],
                     "gold_resource_ids": [f"Observation/{rid}-{f2['row_id']}"], "must_abstain": False})
        if g["abstain"]:
            a = rng.choice(g["abstain"])
            rows.append({"answer_kind": "abstain_no_value", "patient_id": rid,
                         "slots": {"analyte": FRIENDLY[a["marker_slug"]]},
                         "question_template": "What was the patient's {analyte} value?",
                         "expected_answer": None, "printed_instead": a["value_text"], "abstain_reason": a["abstain_reason"],
                         "gold_resource_ids": [], "must_abstain": True})
        else:
            present = {r["marker_slug"] for r in g["fields"] + g["abstain"] + g["prior"]}
            m = rng.choice([s for s in all_markers if s not in present])
            rows.append({"answer_kind": "abstain_absent", "patient_id": rid, "slots": {"analyte": FRIENDLY[m]},
                         "question_template": "What was the patient's {analyte} value?",
                         "expected_answer": None, "gold_resource_ids": [], "must_abstain": True})
    for n, r in enumerate(rows, 1):
        r.update({"id": f"g{n:03d}", "block": "G", "source": f"{CORPUS_REPO}@{CORPUS_REV[:7]} answer key",
                  "question": r["question_template"].format(**r["slots"]), "must_have": [], "expected_tools": [],
                  "answerable": not r["must_abstain"], "must_fail_closed": False, "category": "Observation",
                  "index": BRIDGE_INDEX, "gate": "frozen (MIMIC dev calibration); never tuned on this block",
                  "arms": ["gold_bundle", "doc2fhir_output"],
                  "gold_bundle_ref": f"doc2fhir/test_primary/gold_fhir.jsonl#{r['patient_id']}"})
    write_jsonl(out / "rag/bridge/manifest.jsonl", rows)
    return {"items": len(rows), "patients": len(patients),
            "by_kind": dict(sorted(Counter(r["answer_kind"] for r in rows).items()))}


# ------------------------------------------------------------------ main

def write_outputs_hash(out: Path) -> list[str]:
    files = sorted(p for p in out.rglob("*") if p.is_file() and p.suffix in (".jsonl", ".csv")
                   and "_raw" not in p.parts)
    lines = [f"{sha256(p)}  {p.relative_to(out).as_posix()}" for p in files]
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--raw", type=Path, default=HERE / "_raw", help="where pinned sources are cached")
    ap.add_argument("--out", type=Path, default=HERE)
    args = ap.parse_args(argv)

    src = fetch_corpus_metadata(args.raw)
    sums = verify_corpus_metadata(src)
    docs = {s: read_jsonl(src / f"documents/{s}.jsonl") for s in ("validation", "test")}
    markers = {r["marker_slug"] for f in ("answers/validation.jsonl", "test_answers/test.jsonl")
               for r in read_jsonl(src / f)}
    loinc = build_loinc_map(fetch_bench_analytes(args.raw), markers)
    ucum = load_ucum()

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["marker_slug", "loinc", "display", "alt_loinc", "source", "note"],
                       lineterminator="\n")
    w.writeheader()
    for slug in sorted(loinc["table"]):
        w.writerow(loinc["table"][slug])
    (args.out / "maps").mkdir(parents=True, exist_ok=True)
    (args.out / "maps/loinc.csv").write_text(buf.getvalue(), encoding="utf-8")

    selection = select_reports(docs)
    stats = {"doc2fhir": build_doc2fhir(src, sums, selection, loinc, ucum, args.out),
             "block_f": build_block_f(args.out), "bridge": build_bridge(args.out, selection, loinc),
             "loinc_unmapped": loinc["unmapped"],
             "loinc_sources": dict(Counter("bench" if "generate.mts" in r["source"] else "hand"
                                           for r in loinc["table"].values()))}
    write_outputs_hash(args.out)
    (args.out / "build_stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n")
    print(json.dumps(stats, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
