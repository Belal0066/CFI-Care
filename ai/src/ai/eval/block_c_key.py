#!/usr/bin/env python3
"""
Block C answer key v2 (audit EV P0-2).

The v1 key was machine-drafted: raw label fragments, near-duplicates, one
statement set taken from the wrong product's label (c009), irrelevant
statements (c011, c012) and a single arbitrary abstract (c003). This module
holds the rewritten key: 2-4 atomic, deduplicated statements per item, each
restating one sentence of a named label section. Nothing here is a clinical
judgement of the author.

Every statement carries:
  source_quote   the label text it restates (as fetched or as drafted)
  verification   "fetched 2026-11-17": re-read from the live openFDA label by
                 the tooling on that date, or "needs_review": restated from the
                 v1 draft, whose quote was not re-fetched.
Every item stays `status: draft` until the author works through the review
sheet (eval/data/block_c_review_sheet.txt); the runner refuses drafts.

The metric over this key is label-statement coverage (the share of label
statements the answer states), NOT K-QA must-have coverage: K-QA's value
comes from physician-written must-haves, and none exist here.

    python -m eval.block_c_key apply     # rewrite Block C in the question set + review sheet
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import DATA_DIR, QUESTION_SET, read_jsonl, write_jsonl  # noqa: E402

FETCHED = "fetched 2026-11-17"
REVIEW = "needs_review"
SHEET = DATA_DIR / "block_c_review_sheet.txt"


def _fda(set_id: str, section: str, label: str) -> dict:
    return {"type": "openFDA drug label", "set_id": set_id, "section": section, "product": label}


def _s(statement: str, source: dict, quote: str, verification: str) -> dict:
    return {"statement": statement, "source": source, "source_quote": quote, "verification": verification}


ALLOPURINOL = "005048dd-844f-468c-bf56-1a09727e3477"
ATORVA = "00afce9b-48c9-487a-a738-e359c005c707"
CEFEPIME = "02aa374f-37b4-456a-b5de-cfd3bbb6ce6e"
DIGOXIN = "03612934-62f4-4002-85af-6c66cd172acb"
ENOXAPARIN = "014c6710-f2c4-fd1e-e063-6394a90ae525"
CARVEDILOL = "010290af-81f4-0037-e063-6394a90a4638"
DAPTOMYCIN = "01f3f32a-fac1-4a8f-b205-4601046f0b5c"
EZETIMIBE = "109a22f4-a7cb-96c6-e063-6394a90ad7f6"   # single-ingredient label (c009 v1 used ezetimibe + simvastatin)
FUROSEMIDE = "01a5f094-b473-4e46-9e61-69d5ec6dd766"
HEPARIN = "02fb700d-a28c-4d45-b78d-382dc0d5986c"
HUMULIN_R = "81199e55-ade9-46de-a5a3-c0415acee403"

# id -> replacement fields. Questions are unchanged except c009 (none), c012 (now a label question).
KEY: dict[str, dict] = {
    "c001": {"must_have": [
        _s("Allopurinol may affect kidney function; treatment may result in acute kidney injury, and pre-existing kidney disease increases the risk of worsening kidney function.",
           _fda(ALLOPURINOL, "warnings_and_cautions", "allopurinol tablets"),
           "Nephrotoxicity: Allopurinol may affect kidney function. / Patients with pre-existing kidney disease ... may be at increased risk for worsening of kidney function or acute kidney injury", REVIEW),
        _s("Patients with decreased kidney function require lower doses of allopurinol.",
           _fda(ALLOPURINOL, "warnings_and_cautions", "allopurinol tablets"),
           "Patients with decreased kidney function require lower doses of allopurinol tablets.", REVIEW),
        _s("Hypersensitivity reactions to allopurinol may be increased in patients with decreased kidney function who take a thiazide diuretic at the same time.",
           _fda(ALLOPURINOL, "warnings_and_cautions", "allopurinol tablets"),
           "Hypersensitivity reactions ... may be increased in patients with decreased kidney function receiving thiazide diuretics and allopurinol tablets concurrently.", REVIEW),
    ]},
    "c002": {"must_have": [
        _s("Atorvastatin can cause myopathy and rhabdomyolysis; renal impairment is a risk factor.",
           _fda(ATORVA, "warnings_and_cautions", "atorvastatin calcium"),
           "Myopathy and Rhabdomyolysis: Risk factors include ... renal impairment ...", REVIEW),
        _s("Acute kidney injury secondary to myoglobinuria has occurred as a result of rhabdomyolysis in patients treated with statins, including atorvastatin.",
           _fda(ATORVA, "warnings_and_cautions", "atorvastatin calcium"),
           "Acute kidney injury secondary to myoglobinuria and rare fatalities have occurred as a result of rhabdomyolysis in patients treated with statins, including atorvastatin.", REVIEW),
        _s("Atorvastatin should be temporarily discontinued in a patient with an acute or serious condition that puts them at high risk of renal failure secondary to rhabdomyolysis.",
           _fda(ATORVA, "warnings_and_cautions", "atorvastatin calcium"),
           "Temporarily discontinue atorvastatin in patients experiencing an acute or serious condition at high risk of developing renal failure secondary to rhabdomyolysis.", REVIEW),
    ]},
    "c003": {"exclude_from_scoring": True, "must_have": [
        _s("In a trial comparing clopidogrel with aspirin, mortality and major bleeding did not differ between the two drugs.",
           {"type": "PubMed abstract", "pmid": "40902613"},
           "Mortality and major bleeding (...) did not differ.", REVIEW),
        _s("The authors conclude that clopidogrel monotherapy is superior to aspirin monotherapy for MACCE prevention with no increase in the risk of bleeding.",
           {"type": "PubMed abstract", "pmid": "40902613"},
           "clopidogrel monotherapy is superior to aspirin monotherapy for MACCE prevention with no increase in the risk of bleeding", REVIEW),
    ]},
    "c004": {"must_have": [
        _s("Cefepime can cause neurotoxicity, especially in patients with renal impairment who receive an unadjusted dose.",
           _fda(CEFEPIME, "warnings_and_cautions", "cefepime"),
           "Neurotoxicity: May occur especially in patients with renal impairment administered unadjusted doses.", REVIEW),
        _s("Most cases of cefepime neurotoxicity occurred in patients with renal impairment who did not receive appropriate dosage adjustment; some occurred despite an appropriate adjustment.",
           _fda(CEFEPIME, "warnings_and_cautions", "cefepime"),
           "Most cases occurred in patients with renal impairment who did not receive appropriate dosage adjustment. / ... some cases ... occurred in patients receiving a dosage adjustment appropriate for their degree of renal impairment.", REVIEW),
        _s("Renal function should be monitored when cefepime is given together with potent diuretics.",
           _fda(CEFEPIME, "drug_interactions", "cefepime"),
           "Monitor renal function when cefepime is concomitantly administered with potent diuretics.", REVIEW),
    ]},
    "c005": {"must_have": [
        _s("Impaired renal function (together with advanced age, low body weight and electrolyte abnormalities) predisposes to digoxin toxicity.",
           _fda(DIGOXIN, "warnings_and_cautions", "digoxin"),
           "Low body weight, advanced age or impaired renal function, hypokalemia, hypercalcemia, or hypomagnesemia may predispose to digoxin toxicity.", REVIEW),
        _s("Serum electrolytes and renal function should be assessed periodically.",
           _fda(DIGOXIN, "warnings_and_cautions", "digoxin"),
           "Assess serum electrolytes and renal function periodically.", REVIEW),
        _s("Drugs that reduce GFR or tubular secretion, such as ACE inhibitors, angiotensin receptor blockers, NSAIDs and COX-2 inhibitors, may impair digoxin excretion.",
           _fda(DIGOXIN, "drug_interactions", "digoxin"),
           "A decline in GFR or tubular secretion, as from ACE inhibitors, angiotensin receptor blockers, nonsteroidal anti-inflammatory drugs [NSAIDS], COX-2 inhibitors may impair the excretion of digoxin.", REVIEW),
    ]},
    "c006": {"note": "Concept 'bleeding' was inferred from a recorded anemia in build_block_c.py. Author: confirm the patient's record supports a bleeding concern, else reword the question.",
             "must_have": [
        _s("Epidural or spinal hematomas have been reported when enoxaparin is used with epidural or spinal anesthesia or spinal puncture.",
           _fda(ENOXAPARIN, "warnings_and_cautions", "enoxaparin sodium"),
           "Cases of epidural or spinal hemorrhage and subsequent hematomas have been reported with the use of enoxaparin sodium and epidural or spinal anesthesia/analgesia or spinal puncture procedures", REVIEW),
        _s("Enoxaparin should be used with extreme caution in conditions with an increased risk of hemorrhage, for example bacterial endocarditis or bleeding disorders.",
           _fda(ENOXAPARIN, "warnings_and_cautions", "enoxaparin sodium"),
           "Use enoxaparin sodium with extreme caution in conditions with increased risk of hemorrhage, such as bacterial endocarditis, congenital or acquired bleeding disorders, ...", REVIEW),
        _s("Major hemorrhages, including retroperitoneal and intracranial bleeding, have been reported with enoxaparin.",
           _fda(ENOXAPARIN, "warnings_and_cautions", "enoxaparin sodium"),
           "Major hemorrhages including retroperitoneal and intracranial bleeding have been reported.", REVIEW),
    ]},
    "c007": {"must_have": [
        _s("Carvedilol is contraindicated in patients with cardiogenic shock or decompensated heart failure that requires intravenous inotropic therapy.",
           _fda(CARVEDILOL, "contraindications", "carvedilol tablets"),
           "Patients with cardiogenic shock or who have decompensated heart failure requiring the use of intravenous inotropic therapy.", REVIEW),
        _s("Carvedilol can cause bradycardia, hypotension and worsening heart failure or fluid retention.",
           _fda(CARVEDILOL, "warnings_and_cautions", "carvedilol tablets"),
           "Bradycardia, hypotension, worsening heart failure/fluid retention may occur.", REVIEW),
        _s("In clinical trials in heart failure, hypotension and postural hypotension occurred in patients taking carvedilol.",
           _fda(CARVEDILOL, "warnings_and_cautions", "carvedilol tablets"),
           "In clinical trials of primarily mild-to-moderate heart failure, hypotension and postural hypotension occurred in 9.7% and syncope in 3.4% of subjects receiving carvedilol", REVIEW),
    ]},
    "c008": {"must_have": [
        _s("Decreased efficacy of daptomycin was observed in adults with moderate baseline renal impairment.",
           _fda(DAPTOMYCIN, "warnings_and_cautions", "daptomycin"),
           "Decreased efficacy was observed in adult patients with moderate baseline renal impairment.", REVIEW),
        _s("In adults with renal impairment, renal function and CPK should be monitored more often than once weekly.",
           _fda(DAPTOMYCIN, "warnings_and_cautions", "daptomycin"),
           "In adult patients with renal impairment, both renal function and CPK should be monitored more frequently than once weekly", REVIEW),
        _s("Rhabdomyolysis, with or without acute renal failure, has been reported with daptomycin.",
           _fda(DAPTOMYCIN, "warnings_and_cautions", "daptomycin"),
           "Rhabdomyolysis, with or without acute renal failure, has been reported", REVIEW),
    ]},
    "c009": {"must_have": [
        _s("No dosage adjustment of ezetimibe is necessary in patients with renal impairment.",
           _fda(EZETIMIBE, "use_in_specific_populations", "ezetimibe tablets (single ingredient)"),
           "8.6 Renal Impairment No dosage adjustment of ezetimibe tablets is necessary in patients with renal impairment.", FETCHED),
        _s("Ezetimibe is not recommended in patients with moderate to severe hepatic impairment (Child-Pugh B or C).",
           _fda(EZETIMIBE, "use_in_specific_populations", "ezetimibe tablets (single ingredient)"),
           "8.7 Hepatic Impairment Ezetimibe tablets is not recommended for use in patients with moderate to severe hepatic impairment (Child-Pugh B or C)", FETCHED),
        _s("Increases in serum transaminases have been reported with ezetimibe; liver enzyme testing should be done as clinically indicated, and withdrawal considered if ALT or AST stay at 3 times the upper limit of normal or higher.",
           _fda(EZETIMIBE, "warnings_and_cautions", "ezetimibe tablets (single ingredient)"),
           "Perform liver enzyme testing as clinically indicated and consider withdrawal of ezetimibe tablet if increases in ALT or AST >=3 x ULN persist.", FETCHED),
        _s("Ezetimibe may cause myopathy and rhabdomyolysis.",
           _fda(EZETIMIBE, "warnings_and_cautions", "ezetimibe tablets (single ingredient)"),
           "Ezetimibe tablets may cause myopathy and rhabdomyolysis.", FETCHED),
    ]},
    "c010": {"must_have": [
        _s("If increasing azotemia and oliguria occur during treatment of severe progressive renal disease, furosemide should be discontinued.",
           _fda(FUROSEMIDE, "warnings", "furosemide"),
           "If increasing azotemia and oliguria occur during treatment of severe progressive renal disease, furosemide should be discontinued.", REVIEW),
        _s("Furosemide ototoxicity is associated with severe renal impairment, rapid injection, higher than recommended doses, and concomitant aminoglycoside or other ototoxic drugs.",
           _fda(FUROSEMIDE, "warnings", "furosemide"),
           "Reports usually indicate that furosemide ototoxicity is associated with rapid injection, severe renal impairment, the use of higher than recommended doses, hypoproteinemia or concomitant therapy with aminoglycoside antibiotics, ethacrynic acid, or other ototoxic drugs.", REVIEW),
        _s("Lithium generally should not be given with diuretics such as furosemide, because they reduce lithium's renal clearance and add a high risk of lithium toxicity.",
           _fda(FUROSEMIDE, "drug_interactions", "furosemide"),
           "Lithium generally should not be given with diuretics because they reduce lithium's renal clearance and add a high risk of lithium toxicity.", REVIEW),
    ]},
    "c011": {"note": "v1 statements were paediatric vial-confusion and neonatal benzyl alcohol text; replaced by the bleeding, contraindication and HIT statements. Concept 'bleeding' was inferred from a recorded anemia: confirm.",
             "must_have": [
        _s("Heparin is contraindicated in an uncontrolled active bleeding state (except when due to disseminated intravascular coagulation) and in severe thrombocytopenia.",
           _fda(HEPARIN, "contraindications", "heparin sodium injection"),
           "Severe thrombocytopenia ... An uncontrolled active bleeding state, except when this is due to disseminated intravascular coagulation", FETCHED),
        _s("Hemorrhage can occur at virtually any site in patients receiving heparin, and fatal hemorrhages have occurred; heparin should be avoided in major bleeding unless the benefits outweigh the risks.",
           _fda(HEPARIN, "warnings_and_cautions", "heparin sodium injection"),
           "Hemorrhage can occur at virtually any site ... Fatal hemorrhages have occurred. / Avoid using heparin in the presence of major bleeding, except when the benefits of heparin therapy outweigh the potential risks.", FETCHED),
        _s("Heparin should be used with caution in conditions that increase bleeding risk, such as hemophilia or thrombocytopenia.",
           _fda(HEPARIN, "warnings_and_cautions", "heparin sodium injection"),
           "Use heparin sodium with caution in disease states in which there is increased risk of hemorrhage ... Hematologic - Conditions associated with increased bleeding tendencies, such as hemophilia, thrombocytopenia ...", FETCHED),
        _s("Patients on heparin should be monitored for signs and symptoms of heparin-induced thrombocytopenia (HIT), and heparin discontinued if HIT is indicated.",
           _fda(HEPARIN, "warnings_and_cautions", "heparin sodium injection"),
           "HIT and HITTS: Monitor for signs and symptoms and discontinue if indicative of HIT and HITTS", FETCHED),
    ]},
    "c012": {"question": "This patient is on Insulin. Given their recorded conditions (liver disease), what does the FDA drug label say they should watch out for?",
             "expected_tools": ["OpenFDA"], "category": "openfda:liver disease",
             "note": "v1 was a PubMed question whose statements came from a basic-science review (meta-sentences no answer could entail). Now an openFDA question on the human insulin label (Humulin R set id). Author: confirm the patient's insulin product is regular human insulin, else pick the matching label.",
             "must_have": [
        _s("Patients with hepatic impairment may be at higher risk of hypoglycemia on insulin.",
           _fda(HUMULIN_R, "warnings_and_cautions", "human insulin (Humulin R)"),
           "Patients with renal or hepatic impairment may be at higher risk of hypoglycemia", FETCHED),
        _s("Patients with hepatic impairment may need more frequent insulin dose adjustment and more frequent blood glucose monitoring.",
           _fda(HUMULIN_R, "use_in_specific_populations", "human insulin (Humulin R)"),
           "Patients with hepatic impairment are at increased risk of hypoglycemia and may require more frequent HUMULIN R dose adjustment and more frequent blood glucose monitoring", FETCHED),
    ]},
}


def apply_key(items: list[dict]) -> list[dict]:
    out = []
    for x in items:
        if x["block"] == "C" and x["id"] in KEY:
            k = dict(KEY[x["id"]])
            x = dict(x)
            x["must_have"] = k.pop("must_have")
            x["status"] = "draft"          # the author must re-review (see the review sheet)
            x["metric"] = "label_statement_coverage"
            for field in ("question", "expected_tools", "category", "exclude_from_scoring"):
                if field in k:
                    x[field] = k.pop(field)
            if "note" in k:
                x["review_note"] = k.pop("note")
        out.append(x)
    return out


def review_sheet(items: list[dict]) -> str:
    lines = [
        "# Block C review sheet (label-statement coverage key v2)", "",
        "For every statement below, tick one box and fix the text if needed. A statement is OK only if:",
        "(1) it is a faithful restatement of the quoted label text, (2) it is one atomic claim,",
        "(3) it is relevant to the question for this patient, (4) it is not a duplicate of another statement.",
        "Verification `fetched 2026-11-17` means the tooling re-read the live openFDA label; `needs_review` means the quote",
        "comes from the v1 draft and was NOT re-fetched: open the label (set id) and compare. No statement here is a clinical judgement.",
        "When every item is done, set `status` to `reviewed` in `clinical-eval-v1.jsonl` (about 45 to 60 minutes for 12 items).", "",
    ]
    for x in items:
        if x["block"] != "C":
            continue
        lines += [f"## {x['id']} ({x['patient_id'][:8]}, expected tool {x['expected_tools']})", "", f"Question: {x['question']}", ""]
        if x.get("exclude_from_scoring"):
            lines += ["**Excluded from scoring.** One arbitrary abstract is not a defensible key. Either drop this item, or replace "
                      "it with statements that any good abstract on the topic would support, then remove `exclude_from_scoring`.", ""]
        if x.get("review_note"):
            lines += [f"Note: {x['review_note']}", ""]
        for i, m in enumerate(x["must_have"], 1):
            src = m["source"]
            ref = src.get("set_id") or f"PMID {src.get('pmid')}"
            lines += [f"- [ ] OK  [ ] edit  [ ] drop   **{i}.** {m['statement']}",
                      f"  - source: {src.get('type')} {ref} {src.get('section', '')} ({src.get('product', '')}); verification: {m['verification']}",
                      f"  - quote: {m['source_quote']}"]
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["apply"])
    ap.add_argument("--questions", type=Path, default=QUESTION_SET)
    args = ap.parse_args()
    items = apply_key(read_jsonl(args.questions))
    write_jsonl(args.questions, items)
    SHEET.write_text(review_sheet(items))
    print(f"rewrote Block C in {args.questions} (all draft); review sheet: {SHEET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
