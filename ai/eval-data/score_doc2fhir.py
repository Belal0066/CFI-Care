#!/usr/bin/env python3
"""Score DOC2FHIR predictions against the frozen gold (ai/eval-data/doc2fhir/<set>).

Predictions: JSONL, one line per manifest item:
  {"id": "<report_id>:<condition>", "ocr_text": str | null, "bundle": {FHIR Bundle} | null,
   "error": str | null, ...anything else (timings, job state) is ignored}
A manifest item with no prediction line scores as an empty output.

Every metric is a share in [0, 1] where 1 is best, with all gold fields (or all items) as the
denominator, so missing output always scores 0. Two counts are lower-is-better and are not
shares: `no_value_rows_emitted_with_value` (a value invented for a line printed without one)
and `extra_values` (values that match no current or earlier-date line on the page).

  python score_doc2fhir.py --set dev --pred results.jsonl [--out scores.json]
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from scoring_common import levenshtein, norm_name, norm_text, ocr_text_for_scoring, ratio, read_jsonl, same_number  # noqa: E402

LOINC = "http://loinc.org"
SCHEMA = HERE.parent / "src/DOC2FHIR/Mapper/schemas/r5/fhir.schema.json"
FIELD_METRICS = ("field_recall", "loinc_accuracy", "unit_accuracy", "interpretation_accuracy",
                 "reference_range_accuracy", "comparator_accuracy", "date_accuracy")


# ------------------------------------------------------------------ prediction parsing

def _ucum_aliases() -> dict[str, str]:
    with open(HERE / "maps/ucum.csv", encoding="utf-8") as f:
        table = {r["printed"]: r["ucum"] for r in csv.DictReader(f)}
    table.update({v: v for v in list(table.values())})
    return table


UCUM = _ucum_aliases()


def observations(bundle: dict | None) -> list[dict]:
    out = []
    for e in (bundle or {}).get("entry", []) or []:
        r = (e or {}).get("resource") or {}
        if r.get("resourceType") != "Observation":
            continue
        code = r.get("code") or {}
        codes = {c.get("code") for c in code.get("coding", []) or [] if c.get("system") == LOINC}
        names = {norm_name(code.get("text"))} | {norm_name(c.get("display")) for c in code.get("coding", []) or []}
        q = r.get("valueQuantity") or {}
        rr = (r.get("referenceRange") or [{}])[0] or {}
        interp = {c.get("code") for i in r.get("interpretation", []) or [] for c in i.get("coding", []) or []}
        out.append({"codes": codes, "names": names - {""}, "value": q.get("value"),
                    "has_value": "value" in q, "absent": "dataAbsentReason" in r,
                    "unit": q.get("code") or q.get("unit"), "comparator": q.get("comparator"),
                    "low": (rr.get("low") or {}).get("value"), "high": (rr.get("high") or {}).get("value"),
                    "interp": interp - {None, "N"}, "date": (r.get("effectiveDateTime") or "")[:10]})
    return out


def _same_unit(pred: str | None, gold_unit: str | None, gold_ucum: str | None) -> bool:
    if gold_unit is None:
        return pred is None
    if pred is None:
        return False
    return pred == gold_ucum or UCUM.get(pred) == gold_ucum or pred == gold_unit


def _analyte_match(o: dict, g: dict) -> bool:
    accepted = {g["loinc"], *g.get("loinc_alt", [])} - {None}
    return bool(o["codes"] & accepted) or norm_name(g["analyte_printed"]) in o["names"]


# ------------------------------------------------------------------ per-report scoring

def score_report(gold: dict, pred_obs: list[dict]) -> dict:
    used: set[int] = set()
    res = {k: 0 for k in FIELD_METRICS}
    res["n_fields"] = len(gold["fields"])
    res["per_tag"] = defaultdict(lambda: [0, 0])
    res["wrong_values"] = res["critical_n"] = res["critical_caught"] = 0
    for g in gold["fields"]:
        best, best_score = None, -1
        for i, o in enumerate(pred_obs):
            if i in used or not _analyte_match(o, g):
                continue
            s = 2 * same_number(o["value"], g["value"]) + (o["date"] == g["date"])
            if s > best_score:
                best, best_score = i, s
        ok_value = False
        if best is not None:
            used.add(best)
            o = pred_obs[best]
            ok_value = same_number(o["value"], g["value"])
            res["loinc_accuracy"] += bool(o["codes"] & ({g["loinc"], *g.get("loinc_alt", [])} - {None}))
            res["unit_accuracy"] += ok_value and _same_unit(o["unit"], g["unit"], g["ucum"])
            res["interpretation_accuracy"] += o["interp"] == ({g["interpretation"]} if g["interpretation"] else set())
            res["reference_range_accuracy"] += (
                (same_number(o["low"], g["ref_low"]) or (o["low"] is None and g["ref_low"] is None))
                and (same_number(o["high"], g["ref_high"]) or (o["high"] is None and g["ref_high"] is None)))
            res["comparator_accuracy"] += ok_value and (o["comparator"] or None) == g["comparator"]
            res["date_accuracy"] += o["date"] == g["date"]
        res["field_recall"] += ok_value
        res["wrong_values"] += best is not None and pred_obs[best]["has_value"] and not ok_value
        if g.get("critical"):
            # caught = the right value, flagged abnormal (any non-normal interpretation)
            res["critical_n"] += 1
            res["critical_caught"] += ok_value and bool(pred_obs[best]["interp"])
        for tag in g["hard_cases"] or ["none"]:
            res["per_tag"][tag][0] += ok_value
            res["per_tag"][tag][1] += 1

    # values that match neither a gold field nor an earlier-date line
    leftovers = [o for i, o in enumerate(pred_obs) if i not in used and o["has_value"]]
    prior_left = list(gold["prior"])
    extra = 0
    for o in leftovers:
        hit = next((p for p in prior_left if same_number(o["value"], p["value"])
                    and (o["codes"] & ({p["loinc"], *p.get("loinc_alt", [])} - {None})
                         or norm_name(p["analyte_printed"]) in o["names"])), None)
        if hit:
            prior_left.remove(hit)
        else:
            extra += 1
    res["extra_values"] = extra
    res["n_pred_values"] = sum(o["has_value"] for o in pred_obs)
    res["correct_values"] = res["field_recall"]

    invented = 0
    for a in gold["abstain"]:
        if any(o["has_value"] and o["date"] == a["date"] and
               (o["codes"] & ({a["loinc"], *a.get("loinc_alt", [])} - {None}) or norm_name(a["analyte_printed"]) in o["names"])
               for o in leftovers):
            invented += 1
    res["no_value_rows_emitted_with_value"] = invented
    res["n_no_value_rows"] = len(gold["abstain"])
    return res


# ------------------------------------------------------------------ set scoring

class _R5:
    def __init__(self):
        import jsonschema
        self.schema = json.loads(SCHEMA.read_text())
        self.cls = jsonschema.validators.validator_for(self.schema)
        self.per_type: dict = {}

    def ok(self, bundle: dict | None) -> bool:
        if not bundle or bundle.get("resourceType") != "Bundle":
            return False
        for e in bundle.get("entry", []) or []:
            r = (e or {}).get("resource") or {}
            t = r.get("resourceType")
            if t not in self.schema["definitions"]:
                return False
            v = self.per_type.setdefault(t, self.cls({"$ref": f"#/definitions/{t}", "definitions": self.schema["definitions"]}))
            if next(v.iter_errors(r), None) is not None:
                return False
        return True


def score_set(set_name: str, preds: list[dict], data_dir: Path = HERE, only_predicted: bool = False) -> dict:
    d = data_dir / "doc2fhir" / set_name
    manifest = read_jsonl(d / "manifest.jsonl")
    gold_fields = {g["report_id"]: g for g in read_jsonl(d / "gold_fields.jsonl")}
    gold_text = {g["report_id"]: norm_text("\n".join(p["text"] for p in g["pages"])) for g in read_jsonl(d / "gold_text.jsonl")}
    by_id = {p["id"]: p for p in preds}
    unknown = sorted(set(by_id) - {m["id"] for m in manifest})
    if only_predicted:  # smoke runs: score the items that were run, not the whole set
        manifest = [m for m in manifest if m["id"] in by_id]
    r5 = _R5()

    slices: dict[str, dict] = defaultdict(lambda: defaultdict(float))
    tags: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    items = []
    for m in manifest:
        p = by_id.get(m["id"], {})
        obs = observations(p.get("bundle"))
        rep = score_report(gold_fields[m["report_id"]], obs)
        gt = gold_text[m["report_id"]]
        ocr = ocr_text_for_scoring(p.get("ocr_text") or "")
        cer = levenshtein(ocr, gt) / max(len(gt), 1)
        wer = levenshtein(ocr.split(), gt.split()) / max(len(gt.split()), 1)
        value_error = rep["wrong_values"] + rep["extra_values"] + rep["no_value_rows_emitted_with_value"] > 0
        # Delivered = a bundle that went out without human review. A silent error is a delivered
        # bundle with at least one wrong or invented value: nobody would see it.
        delivered = bool(p.get("bundle")) and not p.get("error") and p.get("review") is False
        row = {"id": m["id"], "report_id": m["report_id"], "condition": m["condition"], "locale": m["locale"],
               "has_output": bool(p.get("bundle")), "error": p.get("error"),
               "held_for_review": bool(p.get("review")), "delivered": delivered,
               "value_error": value_error, "silent_error": delivered and value_error,
               "bundle_valid": r5.ok(p.get("bundle")), "cer": round(cer, 6), "wer": round(wer, 6),
               **{k: rep[k] for k in (*FIELD_METRICS, "n_fields", "extra_values", "n_pred_values", "correct_values", "no_value_rows_emitted_with_value", "n_no_value_rows", "wrong_values", "critical_n", "critical_caught")}}
        items.append(row)
        for key in ("all", f"condition={m['condition']}", f"locale={m['locale']}"):
            s = slices[key]
            s["items"] += 1
            s["items_with_output"] += row["has_output"]
            for k in ("held_for_review", "delivered", "value_error", "silent_error"):
                s[k] += row[k]
            s["bundle_valid"] += row["bundle_valid"]
            s["char_errors"] += levenshtein(ocr, gt)
            s["chars"] += len(gt)
            s["word_errors"] += levenshtein(ocr.split(), gt.split())
            s["words"] += len(gt.split())
            for k in (*FIELD_METRICS, "n_fields", "extra_values", "n_pred_values", "correct_values", "no_value_rows_emitted_with_value", "n_no_value_rows", "wrong_values", "critical_n", "critical_caught"):
                s[k] += rep[k]
        for t, (ok, n) in rep["per_tag"].items():
            tags[t][0] += ok
            tags[t][1] += n

    def summarise(s: dict) -> dict:
        n = s["n_fields"]
        prec = ratio(s["correct_values"], s["n_pred_values"])
        rec = ratio(s["field_recall"], n)
        return {
            "items": int(s["items"]),
            "output_rate": ratio(s["items_with_output"], s["items"]),
            "bundle_valid_rate": ratio(s["bundle_valid"], s["items"]),
            "ocr_char_accuracy": round(max(0.0, 1 - s["char_errors"] / s["chars"]), 6) if s["chars"] else 0.0,
            "ocr_word_accuracy": round(max(0.0, 1 - s["word_errors"] / s["words"]), 6) if s["words"] else 0.0,
            "field_precision": prec, "field_recall": rec,
            "field_f1": round(2 * prec * rec / (prec + rec), 6) if prec + rec else 0.0,
            **{k: ratio(s[k], n) for k in FIELD_METRICS if k != "field_recall"},
            "extra_values": int(s["extra_values"]),
            "no_value_rows_emitted_with_value": int(s["no_value_rows_emitted_with_value"]),
            "n_fields": int(n), "n_no_value_rows": int(s["n_no_value_rows"]),
            "wrong_values": int(s["wrong_values"]),
            "review_rate": ratio(s["held_for_review"], s["items"]),
            "items_with_value_error": int(s["value_error"]),
            # lower is better: share of all items delivered without review with a wrong or invented value
            "silent_error_rate": ratio(s["silent_error"], s["items"]),
            "silent_errors": int(s["silent_error"]), "delivered": int(s["delivered"]),
            "critical_caught": int(s["critical_caught"]), "critical_n": int(s["critical_n"]),
        }

    return {"set": set_name, "unknown_prediction_ids": unknown,
            "summary": {k: summarise(v) for k, v in sorted(slices.items())},
            "field_recall_by_hard_case": {t: {"recall": ratio(ok, n), "n": n} for t, (ok, n) in sorted(tags.items())},
            "items": items}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--set", required=True, choices=["dev", "test_primary", "test_generalisation"])
    ap.add_argument("--pred", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--only-predicted", action="store_true", help="score only items present in --pred (smoke)")
    args = ap.parse_args(argv)
    result = score_set(args.set, read_jsonl(args.pred), only_predicted=args.only_predicted)
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n")
    # A run with no finished items has no "all" block (e.g. a smoke stopped early).
    print(json.dumps(result["summary"].get("all", {"note": "no predicted items to score"}), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
