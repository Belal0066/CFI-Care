"""OCR comparison before and after text normalisation (Unicode NFKC + dash folding), both engines. Read-only.

Run from ai/eval-data:  python analysis/ocr_regions.py PADDLE_PRED TESS_PRED > out.json
Measures per engine x condition x {raw, normalised}:
- whole page: pooled character and word error rate, computed exactly as score_doc2fhir.py does
  (gold = norm_text(transcript), OCR = ocr_text_for_scoring(raw)), then the same with NFKC + dash folding on both sides;
- words missing (multiset difference), split by page region;
- current result values whose printed text is absent from the OCR text (a ceiling on values lost, not accuracy).
Region rule (defined after the test run, on the test set): a gold line is a 'result row' if it contains the
printed name of any gold field of that report (current, earlier-date or no-value) and a digit; lines before the
first result row are 'header', after the last 'footer/notes', the rest between them 'other in table'.
"""
import collections as C
import json
import re
import sys
import unicodedata

sys.path.insert(0, ".")  # run from ai/eval-data
from scoring_common import levenshtein, norm_text, ocr_text_for_scoring  # noqa: E402

DASHES = re.compile("[‐‑‒–—―−﹘﹣－]")


def nfkc(s):
    return DASHES.sub("-", unicodedata.normalize("NFKC", s))


GOLD_RAW, F = {}, {}
for l in open("doc2fhir/test_primary/gold_text.jsonl"):
    g = json.loads(l)
    GOLD_RAW[g["report_id"]] = "\n".join(p["text"] for p in g["pages"])
for l in open("doc2fhir/test_primary/gold_fields.jsonl"):
    g = json.loads(l)
    F[g["report_id"]] = g


def regions(rep, fn):
    lines = fn(GOLD_RAW[rep]).split("\n")
    names = {fn(f["analyte_printed"]).lower() for f in F[rep]["fields"] + F[rep].get("prior", []) + F[rep].get("abstain", [])
             if f.get("analyte_printed")}
    is_row = [any(n in ln.lower() for n in names) and any(ch.isdigit() for ch in ln) for ln in lines]
    rows = [i for i, r in enumerate(is_row) if r]
    first, last = (rows[0], rows[-1]) if rows else (len(lines), -1)
    return [("result row" if is_row[i] else "header" if i < first else "footer/notes" if i > last else "other in table", ln)
            for i, ln in enumerate(lines)]


def measure(pred_path, cond, fn):
    s = C.Counter()
    for l in open(pred_path):
        r = json.loads(l)
        if not r["id"].endswith(":" + cond):
            continue
        rep = r["id"].split(":")[0]
        gt = norm_text(fn(GOLD_RAW[rep]))
        ocr = fn(ocr_text_for_scoring(r.get("ocr_text") or ""))
        ocr = norm_text(ocr)
        s["items"] += 1
        s["char_err"] += levenshtein(ocr, gt); s["chars"] += len(gt)
        s["word_err"] += levenshtein(ocr.split(), gt.split()); s["words"] += len(gt.split())
        have = C.Counter(ocr.split())
        for reg, ln in regions(rep, fn):
            for w in ln.split():
                s["w_" + reg] += 1
                if have[w] > 0:
                    have[w] -= 1
                else:
                    s["m_" + reg] += 1
        for f in F[rep]["fields"]:
            if f.get("value_text"):
                s["values"] += 1
        vals = C.Counter(fn(f["value_text"]) for f in F[rep]["fields"] if f.get("value_text"))
        for v, n in vals.items():
            s["values_absent"] += max(0, n - ocr.count(v))
    regs = ("header", "result row", "other in table", "footer/notes")
    W = sum(s["w_" + r] for r in regs); M = sum(s["m_" + r] for r in regs)
    return {"items": s["items"], "cer": round(s["char_err"] / s["chars"], 4), "wer": round(s["word_err"] / s["words"], 4),
            "words_missing_pct": round(100 * M / W, 1),
            "regions": {r: {"words": s["w_" + r], "missing": s["m_" + r], "missing_pct": round(100 * s["m_" + r] / max(s["w_" + r], 1), 1)} for r in regs},
            "values": s["values"], "values_absent": s["values_absent"], "values_absent_pct": round(100 * s["values_absent"] / s["values"], 2)}


out = {}
for eng, path in (("PaddleOCR-VL", sys.argv[1]), ("Tesseract 5.3.4 default", sys.argv[2])):
    for cond in ("scan_clean", "photo"):
        for label, fn in (("raw", lambda x: x), ("nfkc_dash", nfkc)):
            out[f"{eng}|{cond}|{label}"] = measure(path, cond, fn)
            print(f"{eng}|{cond}|{label}", json.dumps(out[f'{eng}|{cond}|{label}']), file=sys.stderr, flush=True)
print(json.dumps(out, indent=1))
