"""Root-cause analysis + debug data for a DOC2FHIR eval run. Read-only on the run folder.

usage: analyze.py PRED_JSONL SCORES_JSON RUN_DIR OUT_DIR
Writes OUT_DIR/data.js (window.D2F = {...}) and OUT_DIR/img/<job>_{in,ann}.jpg.
"""
import base64, collections as C, io, json, re, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path

AI = Path.home() / "CFI-Care/ai"
sys.path.insert(0, str(AI / "eval-data"))
import score_doc2fhir as S  # noqa: E402
from scoring_common import norm_name, same_number  # noqa: E402
from PIL import Image  # noqa: E402

pred_path, scores_path, run_dir, out = map(Path, sys.argv[1:5])
GR = run_dir / "gateway_runtime"
PADDLE_PY = str(Path.home() / "cfi/venvs/paddle/bin/python")
RENDER = "import fitz,sys\nd=fitz.open(sys.argv[1])\nfor i,pg in enumerate(d): pg.get_pixmap(dpi=110).save(f'{sys.argv[2]}_p{i}.png')"
(out / "img").mkdir(parents=True, exist_ok=True)
GD = AI / "eval-data/doc2fhir/test_primary"


def jl(p):
    return [json.loads(x) for x in open(p) if x.strip()]


gold = {g["report_id"]: g for g in jl(GD / "gold_fields.jsonl")}
gtext = {g.get("report_id") or g.get("id"): "\n".join(p["text"] for p in g["pages"]) for g in jl(GD / "gold_text.jsonl")}
gpat = {}
for b in jl(GD / "gold_fhir.jsonl"):
    for e in b.get("entry", []):
        if e["resource"]["resourceType"] == "Patient":
            gpat[e["resource"]["id"]] = e["resource"]
preds = {r["id"]: r for r in jl(pred_path)}
scores = {i["id"]: i for i in json.load(open(scores_path))["items"]}

# ---- gateway log: per-job events -> stage timings, review reasons, post-delivery exception
ev = C.defaultdict(dict)
for line in open(run_dir / "logs/gateway.log"):
    if not line.startswith("{"):
        continue
    d = json.loads(line)
    j, m = d.get("correlation_id"), d.get("message")
    if not j:
        continue
    t = datetime.fromisoformat(d["timestamp"]).timestamp()
    e = ev[j]
    e.setdefault(m, t)
    if m == "Job held for review, not delivered":
        e["reasons"] = d.get("reasons") or []
    if m == "Job processing failed":
        e["exception"] = d.get("exception")


def timings(j):
    e = ev.get(j, {})
    g = lambda a, b: round(e[b] - e[a], 2) if a in e and b in e else None
    end_x = "Starting downstream delivery" if "Starting downstream delivery" in e else "Job held for review, not delivered"
    return {"ocr": g("Starting OCR processing", "OCR stage completed"),
            "llm_pipeline": g("Starting structured extraction pipeline", end_x),
            "delivery": g("Starting downstream delivery", "Downstream delivery completed"),
            "total": g("Starting job processing", "Downstream delivery completed" if "Downstream delivery completed" in e else end_x)}


def reason_kind(r):
    r = r.lower()
    for k, pat in [("ambiguous date", "ambiguous"), ("patient name not in document", "patient name"),
                   ("ungrounded items", "not grounded"), ("low-confidence extraction", "low-confidence"),
                   ("value not in its quote", "not in its quote"), ("FHIR validation failed", "fhir validation"),
                   ("low classification confidence", "classification")]:
        if pat in r:
            return k
    return "other"


# ---- OCR helpers
def lines_of(t):
    return [l for l in re.split(r"\n|<tr>|</tr>", t or "") if l.strip()]


def num_tokens(s):
    return re.findall(r"(?<![\w.])[-+<>]?\d+(?:[.,]\d+)?", s or "")


def has_num(s, v):
    return any(same_number(x.lstrip("<>+").replace(",", "."), v) for x in num_tokens(s))


def name_lines(lines, name):
    n = norm_name(name)
    if not n:
        return []
    return [l for l in lines if n in norm_name(l)]


SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def canon_unit(u):
    if u is None:
        return None
    x = u.translate(SUP).lower().replace("µ", "u").replace("μ", "u").replace("mcg", "ug").replace("mcl", "ul")
    x = re.sub(r"\\?times|×|\bx(?=\s*10)", "*", x)
    x = re.sub(r"[\s{}^]", "", x).replace("10e", "10*").replace("**", "*")
    x = x.replace("thousand/", "10*3/").replace("million/", "10*6/").replace("*10", "10")
    x = re.sub(r"^10(\d+)/", r"10*\1/", x)
    x = x.replace("1.73m2", "1.73m2").replace("m^2", "m2")
    return x


def diagnose(g, obs, ocr_text):
    """Per gold row: status + root-cause label. Mirrors score_report matching."""
    L = lines_of(ocr_text)
    used, rows = set(), []
    for f in g["fields"]:
        best, bs = None, -1
        for i, o in enumerate(obs):
            if i in used or not S._analyte_match(o, f):
                continue
            s = 2 * same_number(o["value"], f["value"]) + (o["date"] == f["date"])
            if s > bs:
                best, bs = i, s
        o = obs[best] if best is not None else None
        if best is not None:
            used.add(best)
        rows.append([f, o, best])
    leftovers = [(i, o) for i, o in enumerate(obs) if i not in used and o["has_value"]]
    prior = g.get("prior") or []
    out = []
    for f, o, _ in rows:
        nl = name_lines(L, f["analyte_printed"])
        val_on_name_line = any(has_num(l, f["value"]) for l in nl)
        val_anywhere = has_num(ocr_text, f["value"]) if f["value"] is not None else False
        ok = o is not None and same_number(o["value"], f["value"])
        cause, status = None, "ok"
        if ok:
            if f.get("critical") and not o["interp"]:
                status, cause = "flag", "critical value not flagged abnormal"
            elif not S._same_unit(o["unit"], f["unit"], f["ucum"]):
                if o["unit"] is None:
                    status, cause = "unit", "unit missing"
                elif canon_unit(o["unit"]) in (canon_unit(f["unit"]), canon_unit(f["ucum"])):
                    status, cause = "unit_fmt", "unit right but not written as UCUM"
                else:
                    status, cause = "unit", "unit wrong (different meaning)"
        elif o is not None and o["has_value"]:
            status = "wrong"
            pv = o["value"]
            if any(same_number(pv, p["value"]) and (norm_name(p["analyte_printed"]) == norm_name(f["analyte_printed"]) or p["loinc"] == f["loinc"]) for p in prior):
                cause = "earlier-date column read instead of current"
            elif val_on_name_line:
                cause = "LLM misread: OCR line has the right value"
            elif any(has_num(l, pv) for l in nl):
                cause = "OCR misread value (LLM copied OCR)"
            elif not nl:
                cause = "OCR lost the test name; value from wrong row"
            else:
                cause = "wrong value, cause unclear"
        else:
            status = "missing"
            twin = next((lo for _, lo in leftovers if same_number(lo["value"], f["value"])), None)
            if twin is not None:
                cause = ("test name misread by OCR, no LOINC" if not nl else "test name not mapped to LOINC")
            elif o is not None and not o["has_value"] and f.get("comparator"):
                cause = "censored value (<, >) emitted without a number"
            elif o is not None and not o["has_value"]:
                cause = "row emitted without a value"
            elif not val_anywhere:
                cause = "OCR dropped the value"
            elif val_on_name_line:
                cause = "LLM skipped a row present in OCR"
            else:
                cause = "row missing, OCR layout split name from value"
        out.append({"name": f["analyte_printed"], "gold": f["value_text"] if f.get("value_text") is not None else f["value"],
                    "gold_unit": f["unit"], "gold_flag": f["interpretation"], "critical": bool(f.get("critical")),
                    "tags": f["hard_cases"], "loinc": f["loinc"],
                    "pred": None if o is None else o["value"], "pred_unit": None if o is None else o["unit"],
                    "pred_flag": None if o is None else ",".join(sorted(o["interp"])) or None,
                    "pred_loinc": None if o is None else ",".join(sorted(c for c in o["codes"] if c)) or None,
                    "pred_name": None if o is None else ", ".join(sorted(o["names"]))[:60],
                    "status": status, "cause": cause,
                    "ocr_lines": nl[:3]})
    extras = []
    gold_vals = [f["value"] for f in g["fields"]]
    for _, o in leftovers:
        if any(same_number(o["value"], v) for v in gold_vals):
            continue  # counted as a misnamed gold row above
        if any(same_number(o["value"], p["value"]) for p in prior):
            continue  # earlier-date value emitted as its own observation (allowed by the scorer)
        cause = "value is in the OCR text (header, footnote, ref range or split row)" if has_num(ocr_text, o["value"]) \
            else "value not in the OCR text (invented)"
        extras.append({"name": ", ".join(sorted(o["names"]))[:60], "value": o["value"], "unit": o["unit"], "cause": cause})
    return out, extras


def save_img(b64_or_url, path, width=1400):
    try:
        data = b64_or_url.split(",", 1)[1] if b64_or_url.startswith("data:") else b64_or_url
        im = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        if im.width > width:
            im = im.resize((width, int(im.height * width / im.width)))
        im.save(path, "JPEG", quality=80)
        return True
    except Exception:
        return False


def trunc(x):
    if isinstance(x, dict):
        return {k: (v[:40] + f"...({len(v)} chars)" if k == "data" and isinstance(v, str) else trunc(v)) for k, v in x.items()}
    if isinstance(x, list):
        return [trunc(v) for v in x]
    return x


def load(sub, j):
    f = GR / f"{sub}_outputs" / f"{j}_{sub}.json"
    return json.loads(f.read_text()) if f.exists() else None


items = []
for pid, p in preds.items():
    sc, g, j = scores.get(pid), gold[p["report_id"]], p["job_id"]
    if sc is None:
        continue
    obs = S.observations(p.get("bundle"))
    ocr = load("ocr", j) or {}
    ocr_text = ocr.get("extracted_text") or p.get("ocr_text") or ""
    rows, extras = diagnose(g, obs, ocr_text)
    cls, ext = load("classification", j) or {}, load("extraction", j) or {}
    # images
    img_in, img_ann = [], []
    b64 = next((e["resource"].get("data") for e in (p.get("bundle") or {}).get("entry", []) if e["resource"]["resourceType"] == "Binary"), None) or ""
    binary_kind = "jpeg" if b64.startswith("/9j/") else "png" if b64.startswith("iVBOR") else "pdf" if b64.startswith("JVBER") else "unknown"
    if binary_kind == "pdf":
        pdf = out / "img" / f"{j}.pdf"
        pdf.write_bytes(base64.b64decode(b64))
        subprocess.run([PADDLE_PY, "-I", "-c", RENDER, str(pdf), str(out / "img" / f"{j}_in")], check=False, capture_output=True)
        pdf.unlink()
        for k, png in enumerate(sorted((out / "img").glob(f"{j}_in_p*.png"))):
            if save_img(base64.b64encode(png.read_bytes()).decode(), out / "img" / f"{j}_in{k}.jpg"):
                img_in.append(f"img/{j}_in{k}.jpg")
            png.unlink()
    elif b64 and save_img(b64, out / "img" / f"{j}_in0.jpg"):
        img_in.append(f"img/{j}_in0.jpg")
    for k, ann in enumerate(((ocr.get("raw_output") or {}).get("annotated_image_urls") or [])):
        if ann and save_img(ann, out / "img" / f"{j}_ann{k}.jpg"):
            img_ann.append(f"img/{j}_ann{k}.jpg")
    bundle = p.get("bundle") or {}
    rcount = C.Counter(e["resource"]["resourceType"] for e in bundle.get("entry", []))
    binary_ct = next((e["resource"].get("contentType") for e in bundle.get("entry", []) if e["resource"]["resourceType"] == "Binary"), None)
    fobs = []
    for e in bundle.get("entry", []):
        r = e["resource"]
        if r["resourceType"] != "Observation":
            continue
        cd = r.get("code") or {}
        lo = next((c for c in cd.get("coding", []) if "loinc" in (c.get("system") or "")), {})
        q = r.get("valueQuantity") or {}
        rr = (r.get("referenceRange") or [{}])[0]
        ev_ext = next((x for x in r.get("extension", []) if x.get("url", "").endswith("evidence-span")), None)
        evq = next((x.get("valueString") for x in (ev_ext or {}).get("extension", []) if x.get("url") == "text"), None)
        fobs.append({"text": cd.get("text"), "loinc": lo.get("code"), "display": lo.get("display"),
                     "value": q.get("value"), "comparator": q.get("comparator"), "unit": q.get("unit") or q.get("code"),
                     "absent": (r.get("dataAbsentReason") or {}).get("text") or ("yes" if "dataAbsentReason" in r else None),
                     "interp": ",".join(c.get("code", "") for i in r.get("interpretation", []) for c in i.get("coding", [])),
                     "low": (rr.get("low") or {}).get("value"), "high": (rr.get("high") or {}).get("value"),
                     "rr_unit": (rr.get("low") or rr.get("high") or {}).get("unit") or (rr.get("low") or rr.get("high") or {}).get("code"),
                     "evidence": evq})
    pt, gp = ext.get("patient") or {}, gpat.get(p["report_id"]) or {}
    gt_ = gtext.get(p["report_id"], "")
    m = re.search(r"Patient(?: name)?:\s*([^\n]+?)(?:\s{2,}|$)", gt_, re.M)
    gold_name = m.group(1).strip() if m else None
    md = re.search(r"(?:Date of birth|DOB|D\.O\.B\.?|Birth ?date)\s*:?\s*(\d{1,4}[/.-]\d{1,2}[/.-]\d{2,4})", gt_, re.I)
    printed_dob = md.group(1) if md else None
    ms = re.search(r"\bSex\b[^:\n]*:\s*(female|male|f|m)\b", gt_, re.I)
    printed_sex = ms.group(1).lower()[0] if ms else None
    dob = pt.get("dob") or ""
    digits = lambda x: re.sub(r"\D", "", x or "")
    e = ev.get(j, {})
    held = bool(sc["held_for_review"])
    errs = [r for r in rows if r["status"] in ("wrong", "missing")]
    items.append({
        "id": pid, "report": p["report_id"], "job": j, "condition": sc["condition"], "locale": sc.get("locale"),
        "state": p["state"], "held": held, "reasons": e.get("reasons", []),
        "reason_kinds": sorted({reason_kind(r) for r in e.get("reasons", [])}),
        "post_delivery_exception": e.get("exception"),
        "silent": bool(sc["silent_error"]), "value_error": bool(sc["value_error"]),
        "n_fields": sc["n_fields"], "correct": sc["correct_values"], "wrong": sc["wrong_values"],
        "extra": sc["extra_values"], "cer": round(sc["cer"], 3), "bundle_valid": sc["bundle_valid"],
        "critical_n": sc["critical_n"], "critical_caught": sc["critical_caught"],
        "sec_per_page": p.get("sec_per_page"), "timings": timings(j),
        "rows": rows, "extras": extras,
        "causes": sorted({r["cause"] for r in errs} | {x["cause"] for x in extras}),
        "patient": {"name": pt.get("name"), "dob": pt.get("dob"), "gender": pt.get("gender"),
                    "gold_name": gold_name, "printed_dob": printed_dob, "printed_sex": printed_sex,
                    "gold_fhir_birth": gp.get("birthDate"),
                    "name_ok": bool(gold_name and pt.get("name") and norm_name(pt.get("name")) == norm_name(gold_name)),
                    "dob_ok": (digits(dob) == digits(printed_dob)) if printed_dob else not dob,
                    "gender_ok": ((pt.get("gender") or "").lower()[:1] == printed_sex) if printed_sex else not pt.get("gender"),
                    "gold_fhir_birth_conflict": bool(printed_dob and gp.get("birthDate") and gp["birthDate"][:4] not in printed_dob)},
        "classification": cls, "extraction": {k: v for k, v in ext.items() if k != "observations"},
        "extraction_obs": ext.get("observations") or [],
        "ocr_text": ocr_text, "gold_text": gtext.get(p["report_id"], ""),
        "layouts": [{"o": b.get("order"), "l": b.get("label"), "t": (b.get("text") or "")[:200]} for b in sorted(ocr.get("layouts") or [], key=lambda b: b.get("order") or 0)],
        "img_in": img_in, "img_ann": img_ann,
        "fhir": {"binary_kind": binary_kind, "type": bundle.get("type"), "counts": dict(rcount), "binary_content_type": binary_ct, "obs": fobs,
                 "json": json.dumps(trunc(bundle), indent=1)},
    })

# ---- LLM stage stats: llama.cpp timings + output composition
import statistics as st
xl = (run_dir / "logs/extractor.log").read_text(errors="replace")
pe = [(float(a), int(b)) for a, b in re.findall(r"prompt eval time =\s*([\d.]+) ms /\s*(\d+) tokens", xl)]
gv = [(float(a), int(b)) for a, b in re.findall(r"\|\s+eval time =\s*([\d.]+) ms /\s*(\d+) tokens", xl)]
calls = list(zip(pe, gv))
def bucket(sel):
    b = [c for c in calls if sel(c[1][1])]
    if not b:
        return None
    q = lambda xs: (st.median(xs), sorted(xs)[min(len(xs) - 1, int(.9 * len(xs)))])
    return {"n": len(b), "prompt_tok": q([x[0][1] for x in b]), "out_tok": q([x[1][1] for x in b]),
            "gen_s": q([round(x[1][0] / 1000, 2) for x in b]), "prompt_s": q([round(x[0][0] / 1000, 3) for x in b]),
            "tok_s": st.median(x[1][1] / (x[1][0] / 1000) for x in b if x[1][0])}
share, tot, conf, interp, chars_per_obs = C.Counter(), 0, C.Counter(), C.Counter(), []
for it in items:
    ex = load("extraction", it["job"]) or {}
    obs = ex.get("observations") or []
    s_ = len(json.dumps(ex, separators=(",", ":")))
    tot += s_
    if obs:
        chars_per_obs.append(s_ / len(obs))
    inner = 0
    for o in obs:
        for k, v in o.items():
            share[k] += len(json.dumps({k: v}, separators=(",", ":")))
        inner += len(json.dumps(o, separators=(",", ":")))
        conf[str(o.get("confidence"))] += 1
        interp[str(o.get("interpretation"))] += 1
    share["(patient, encounter, summary, other)"] += s_ - inner
    it["llm_out_chars"], it["llm_n_obs"] = s_, len(obs)
llm = {"classify": bucket(lambda t: t < 200), "mid": bucket(lambda t: 200 <= t < 600), "extract": bucket(lambda t: t >= 600),
       "total_prompt_s": round(sum(x[0] for x in pe) / 1000, 1), "total_gen_s": round(sum(x[0] for x in gv) / 1000, 1),
       "total_out_tok": sum(x[1] for x in gv), "n_calls": len(calls),
       "field_share": {k: round(v / tot, 4) for k, v in share.most_common()},
       "confidence": dict(conf.most_common()), "interpretation": dict(interp.most_common()),
       "chars_per_obs_median": round(st.median(chars_per_obs)) if chars_per_obs else None}

meta = {"run": run_dir.name, "n_items": len(items), "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "total_planned": 200, "summary": json.load(open(scores_path))["summary"], "hard_cases": json.load(open(scores_path))["field_recall_by_hard_case"], "llm": llm}
(out / "data.js").write_text("window.D2F = " + json.dumps({"meta": meta, "items": items}) + ";\n")
print("items", len(items))
cc = C.Counter()
for it in items:
    for r in it["rows"]:
        if r["cause"]:
            cc[(r["status"], r["cause"], it["condition"], "held" if it["held"] else "delivered")] += 1
    for x in it["extras"]:
        cc[("extra", x["cause"], it["condition"], "held" if it["held"] else "delivered")] += 1
for k, v in sorted(cc.items(), key=lambda kv: -kv[1]):
    print(v, k)
rk = C.Counter(k for it in items for k in it["reason_kinds"])
print("review reasons", rk)
P = [i["patient"] for i in items]
print("name ok", sum(p["name_ok"] for p in P), "of", sum(bool(p["gold_name"]) for p in P), "| dob ok", sum(p["dob_ok"] for p in P), "printed", sum(bool(p["printed_dob"]) for p in P),
      "ok-when-printed", sum(p["dob_ok"] for p in P if p["printed_dob"]), "| sex ok", sum(p["gender_ok"] for p in P), "printed", sum(bool(p["printed_sex"]) for p in P),
      "ok-when-printed", sum(p["gender_ok"] for p in P if p["printed_sex"]), "| gold fhir birth conflicts", sum(p["gold_fhir_birth_conflict"] for p in P))
print("unmatched names sample", [(p["name"], p["gold_name"]) for p in P if not p["name_ok"]][:8])
print("post-delivery exceptions", sum(bool(i["post_delivery_exception"]) for i in items))
print("binary kind vs contentType", C.Counter((i["fhir"]["binary_kind"], i["fhir"]["binary_content_type"]) for i in items))
print("rr units present", sum(1 for i in items for o in i["fhir"]["obs"] if o["rr_unit"]), "of", sum(1 for i in items for o in i["fhir"]["obs"] if o["low"] is not None or o["high"] is not None))
