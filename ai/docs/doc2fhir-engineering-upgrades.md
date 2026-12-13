# DOC2FHIR: proposed engineering upgrades, with root-cause evidence

**Status:** proposal for review. Nothing here has been implemented.
**Evidence base:** the held-out test run of 2026-12-13: all 200 items (100 reports × clean scan and phone photo), 0 failed.
**Code under test:** branch `ai-eval-v1`, tag `doc2fhir-eval-freeze-2026-12-13` (commit `e355141`). All file references below are to that commit, paths relative to `ai/src/DOC2FHIR/`.
**What I am asking reviewers:** for each proposal, is the root cause right, is the fix the right one, and is the order right? Specific questions are at the end of each section and in section 6.

---

## 1. Context in one page

### 1.1 What the system does

DOC2FHIR turns a photo or scan of a lab report into a FHIR R5 transaction Bundle.

```
upload (image/PDF)
  -> OCR: PaddleOCR-VL-1.5 (0.9B VLM, vLLM) + PP-DocLayoutV3 layout   [GPU]
  -> classify document type: Gemma-4 E4B Q4_K_M (llama.cpp)           [GPU]
  -> extract rows to an intermediate JSON schema: same Gemma model,
     JSON-schema-constrained decoding, temperature 0                    [GPU]
  -> ground: check each extracted value against the OCR text
  -> review gate: hold the job (NEEDS_REVIEW) or deliver it
  -> map to FHIR R5 (Patient, DiagnosticReport, Observation per test,
     Binary + DocumentReference for the source, Composition, Provenance)
  -> validate against the R5 JSON schema
  -> deliver to the downstream service (here a local stub)
```

Deployment measured here: a single NVIDIA L4 (24 GB) running both models, one request at a time. During the test run (04:39 to 07:52 UTC, sampled every 0.5 s) the GPU used a constant 7,647 MiB of 23,034 MiB, median utilisation 91% (mean 80%), median power 72 W (max 78 W).

### 1.2 How it was evaluated

- **Data:** a synthetic lab-report corpus with fictional patients and frozen gold answers (fields, printed text, FHIR). The held-out test set `test_primary` has 100 reports. Each report is run twice: as a clean scan and as a phone photo, giving 200 items. Rows carry "hard case" tags such as `prior_date_column`, `censored_value` and `critical_value`.
- **Protocol:** design decisions were confirmed on 20 dev items (10 scans, 10 photos, 20 reports; the first 20 by report ID of the 29 dev reports that come as a scan or photo). The code was then frozen and tagged, and the test set was run once. **Disclosure:** two exploratory runs before the freeze used 34 `test_primary` reports, and what they showed (every job held; some invented values) shaped the speed and gate changes. None of their numbers is reported, but those changes were not designed blind to those reports. The 9 unrun dev items and the dev PDFs and noisy scans are still unused, but they are far too few to choose gate thresholds; that still needs its own calibration split. None of the proposals below may be tuned on the test set: each must be built and measured on dev, then frozen again before any new test run.
- **Scorer:** `ai/eval-data/score_doc2fhir.py`. A gold row counts as right when a FHIR Observation with the same analyte (LOINC code or printed name) carries the same number.
- **Root-cause labels:** produced by a separate read-only analysis script (see section 7). Each gold row is matched the same way the scorer matches it. The label then comes from checking the OCR text: is the right value on the OCR line with the test name? Is the predicted value an earlier-date column of the same test? Is the right number present under a different name? These labels are heuristics. Every class below was confirmed by reading example items, which are listed by id.

### 1.3 Results (all 200 items)

| | All (200) | Clean scan (100) | Photo (100) |
|---|---|---|---|
| Field F1 (precision / recall) | 0.855 (0.862 / 0.848) | 0.926 | 0.783 |
| FHIR R5 JSON-schema valid | 100% | 100% | 100% |
| OCR character error rate vs printed text (PaddleOCR-VL) | 0.241 | 0.223 | 0.258 |
| Same metric, Tesseract 5.3.4 default settings, same pages | 0.285 | 0.092 | 0.478 |
| Current result values absent from the OCR text (ceiling on values lost), PaddleOCR-VL | 99 of 5,760 | 3 of 2,880 | 96 (3.3%) |
| Same, Tesseract 5.3.4 default settings | 1,848 of 5,760 | 35 (1.2%) | 1,813 (63%) |
| Sent to human review | 48% | 44% | 52% |
| **Silent errors** (delivered without review, with a wrong, extra or invented value) | **19 (9.5%)** | 3 (3%) | 16 (16%) |
| Critical values caught (right value and flagged abnormal) | 12/16 | 8/8 | 4/8 |
| Unit accuracy / LOINC accuracy | 0.775 / 0.757 | 0.847 / 0.773 | 0.704 / 0.742 |
| Time per page, median / p90 | 46.4 s / 62.6 s | 46.5 / 62.6 | 46.4 / 62.6 |

**Review gate outcome**

| | Job had a value error | No value error |
|---|---|---|
| Held for review | 46 (caught) | 50 (false alarm) |
| Delivered | **19 (silent error)** | 85 (clean) |

**Recall by hard case** (lowest first): `censored_value` 0.32 (96 rows), `unit_change_between_dates` 0.43 (28), `footnote_method_change` 0.64 (22), `ambiguous_name` 0.68 (68), `calculated` 0.76 (412), `critical_value` 0.81 (16), `missing_unit` 0.82 (40), rows with no hard case 0.86 (4,572), `pct_abs_differential` 0.88 (580), `comment_in_value` 0.90 (10), `split_table` 0.93 (92).

**Latency by stage** (from gateway log timestamps, median / p90): OCR 6.7 / 10.5 s, LLM stages (classify, extract, ground, map, validate) 43.7 / 76.3 s, delivery 0.02 s, whole job 50.6 / 86.6 s.

**Cost:** the test run cost $2.58 for 200 pages, **$0.013 per page by wall clock**. Counting processing time only, a 50.6 s page at $0.80/h is about $0.011, of which the LLM stage is about $0.0097. The whole L4 session (setup, the 20-item dev pass, two exploratory runs and this test run) ran from 02:05 to 07:53 UTC: 5.80 h, about $4.64 at list price.

---

## 2. Where the errors come from

All wrong, missing and extra values (906 rows), plus unit and flag problems on rows whose value was right. "Got past the gate" counts rows in jobs that were delivered without review.

| Root cause | Stage | Rows | Jobs | Photo / scan rows | Got past the gate |
|---|---|---|---|---|---|
| Earlier-date column read instead of the current one | LLM | **519** | 33 | 394 / 125 | **145 rows / 6 jobs** |
| Unit right but not written as UCUM | Mapping | 311 | 84 | 120 / 191 | 149 / 49 |
| OCR dropped the value | OCR | 57 | 4 | 57 / 0 | 1 / 1 |
| Test name misread by OCR, so no LOINC code | OCR, then mapping | 55 | 22 | 54 / 1 | 19 / 10 |
| Test name not mapped to LOINC (e.g. footnote mark attached) | Mapping | 53 | 8 | 7 / 46 | 3 / 3 |
| Unit wrong (different meaning, e.g. mcg/dL written as mg/dL) | LLM / mapping | 52 | 21 | 44 / 8 | 21 / 8 |
| Censored value ("> 90", "< 0.5") emitted with no number | LLM schema | 57 | 44 | 27 / 30 | 26 / 18 |
| Unit missing | LLM / mapping | 54 | 39 | 35 / 19 | 30 / 20 |
| LLM skipped a row that is present in the OCR | LLM | 67 | 7 | 53 / 14 | 2 / 2 |
| OCR misread the value, LLM copied it | OCR | 38 | 16 | 37 / 1 | 12 / 6 |
| Extra value taken from a header, footnote or range | LLM | 25 | 4 | 25 / 0 | 2 / 2 |
| OCR layout split the name from its value | OCR | 18 | 10 | 17 / 1 | 5 / 4 |
| LLM misread a value that the OCR had right | LLM | 8 | 7 | 4 / 4 | 2 / 2 |
| Value not in the OCR at all (invented) | LLM | 4 | 1 | 4 / 0 | 0 / 0 |
| Row emitted without a value | LLM | 3 | 3 | 1 / 2 | 1 / 1 |
| Critical value not flagged abnormal (a flag problem, not one of the 906) | LLM / mapping | 1 | 1 | 1 / 0 | 0 / 0 |

Summary:
- **The LLM stage, or the schema it is forced into, causes about 75% of the wrong, missing and extra values** (683 of 906): 519 + 67 + 57 + 25 + 8 + 4 + 3 from the rows marked LLM above. Of the rest, 169 start in the OCR, 53 in code mapping, and 1 has no clear cause. Unit rows are counted separately: they are unit problems on rows whose value may be right.
- **One error class, the date column, is 57% of all value errors on its own** (519 of 906).
- OCR problems are concentrated in a few photos (4 jobs account for all 57 dropped values).
- The LLM stage is also 86% of the time and cost per page (section 3.2).

---

## 3. Proposals for the LLM stage (highest impact)

### 3.1 Read the current-date column in cumulative reports

**Problem.** Many lab reports print several result dates side by side:

```
Test        26/09/24  15/07/25  26/03/26  Units     Reference range
Glucose     5.8 *     5.5       5.5       mmol/L    (3.9 - 5.5)
Creatinine  68        70        80        umol/L    (53 - 115)
```

The current result is the column under the collection date (26/03/26). The pipeline reported 5.8 and 68: the **oldest** column.

**Evidence.** 519 wrong values in 33 jobs (57% of all value errors). The gate held most of them, but **6 delivered jobs carried 145 wrong values between them**. Examples: `lrc-1-00277` (photo and scan: 17 and 9 wrong of 20, held); `lrc-1-03454` (scan and photo both **delivered** with 24 of 25 values from an older visit, e.g. WBC 10.7 delivered as 12.9 flagged High).

**Root cause (confirmed by reading the OCR).** PaddleOCR-VL keeps the columns intact in its HTML table output; the error is not the OCR's. Three things in the code then combine:

1. The prompt has no rule for several date columns. It also tells the model to leave the per-row date empty unless the row prints its own date (`gateway/structured_extractor.py:69`):
   ```
   "leave an observation's `effective_date` null unless that row prints its own date."
   ```
2. The schema has no field for which column or date a value came from (`gateway/intermediate_schema.py:92`). The model therefore has no way to say which column it read, and takes the first number after the test name.
3. The grounding check accepts a value only if it is **the first number after the test name** (`gateway/structured_pipeline.py:198`, `_row_match`, added in commit `acda5c7`):
   ```python
   # A numeric value must be the first number after the name, so a number from the
   # reference range or another column of the row does not count.
   d = _FIRST_NUMBER.search(text, n.end())
   ```
   In a cumulative table the first number is the oldest column. So the check **confirms the wrong answer and would flag the right one** as "not in its quote". It was written for single-result tables and is wrong for multi-column ones.

**Proposed fix.**
- Schema: add a column date (or column index) to each extracted value.
- Selection in code, not in the prompt: keep the value whose column header date equals the report's collection date. If there is no date header, keep the column headed "Result" or similar.
- Grounding: replace "first number after the name" with "the number in the selected column of this row". The OCR's HTML table cells give the column directly.
- Prompt: one short worked example of a cumulative table.

**Validate on dev with** recall on rows tagged `prior_date_column`, and the wrong-value count overall, which must not rise elsewhere.

**Effort / risk.** Medium (schema, selection logic, grounding rule). Low risk: the selection is deterministic and testable.

**Questions for reviewers.**
- Should we extract every date column as its own dated Observation? That would keep the history, which FHIR supports. Or only the current one?
- What should happen when header dates are missing or ambiguous: hold for review, or pick the rightmost column?

### 3.2 Shrink what the model writes: a compact output schema

**Problem.** The LLM stage is 86% of page time (43.7 of 50.6 s median). From the llama.cpp timings (603 calls):

| Call | Calls | Input tokens (median) | Output tokens (median / p90) | Writing time (median / p90) |
|---|---|---|---|---|
| Extraction | 192 | 1,304 | **2,302 / 3,988** | **38.5 s / 67.4 s** |
| Classification and summary (short answers) | 402 | | 83 / 98 | 1.3 s / 1.6 s |
| 200 to 600 output tokens | 9 | | 336 / 561 | 6.2 s / 10.0 s |

Joined to jobs by time (199 of 200 jobs made exactly 3 calls: classify, extract, summarise), the 603 calls are 400 classification and summary calls, 200 first extraction calls, and 3 more from one job (`lrc-1-02374:photo`) whose first answer hit the 6,144-token cap and was split. Grouped by length, 2 extraction answers fall under 200 tokens (counted with the short calls above) and 9 fall between 200 and 600: three short reports of 2 or 3 rows (each as scan and photo), two photos where few rows were extracted (6 of 41, 0 of 25), and the last part of the split job. Three jobs extracted no results at all although their OCR text was normal; all three were held.

98% of LLM time is spent **writing** output, at about 60 tokens/s (Gemma-4 E4B Q4_K_M on the L4). Reading input takes 198 s in total, against 9,013 s spent writing. The time per page grows linearly with the number of rows extracted. So speed depends on how much the model writes per row, not on prompt length.

**What the model writes** (share of the extraction output, 293 characters per observation):

| Field | Share | Needed from the LLM? |
|---|---|---|
| `evidence` (quote + character offsets + page + bounding box) | 33.8% | Only a short quote or a row number. Offsets and boxes can be computed in code from the quote, and the grounding step already looks the quote up in the OCR text. |
| `reference_range_high` + `reference_range_low` | 20.9% | One printed string ("3.9 - 5.5") is enough; parse it in code. |
| `effective_date` (per row) | 8.2% | Almost always null; replace with one column date (see 3.1). |
| `interpretation` | 7.8% | Yes, or recompute from value and range (3.4). |
| `name` | 7.5% | Yes. |
| `confidence` | 6.4% | **No.** It is 1.0 on 5,752 of 5,765 rows (section 3.5). |
| `unit` | 5.8% | Yes. |
| **`value`** | **5.3%** | **Yes: this is the result.** |

**Proposed fix.** For each observation, emit only: name, value, comparator, unit, flag, the printed range as one string, a column reference, and a short quote or row reference. Drop the offsets, bounding box, confidence and per-row date.

**Expected effect (estimate, not measured).** About 59% fewer output characters. If output tokens shrink in proportion, extraction writing time falls from about 38 s to about 16 s per page. That would bring a page from about 51 s to about 29 s and cut LLM cost per page by more than half. This must be measured on dev; tokenisation of the remaining fields may not scale linearly.

**Effort / risk.** Small. Low risk: the dropped fields are recomputable, or unused.

**Questions for reviewers.**
- Is a row reference (table row index in the OCR HTML) a safe enough provenance link, compared with a quoted span? We currently store the span and box in a FHIR extension on each Observation.

### 3.3 Make censored values representable

**Problem.** Results printed as "> 90" (eGFR) or "< 0.5" are lost: the Observation is written with no value. Recall on `censored_value` rows is **0.32** (96 rows). 57 rows in 44 jobs are affected, and **26 rows in 18 jobs were delivered**.

**Root cause.** The schema has no comparator and requires `value` to be "Raw numeric result as a string ... Do NOT include units or flags here" (`gateway/intermediate_schema.py:89`). "> 90" has nowhere to go. This is a schema limitation, not a model error. FHIR supports it directly with `valueQuantity.comparator`.

**Proposed fix.** Add `comparator` (`<`, `<=`, `>=`, `>`) to the schema and the mapper. As a fallback, parse it deterministically from the quote.

**Validate on dev with** `censored_value` recall and comparator accuracy. **Effort / risk:** small, low.

### 3.4 Deterministic checks and repairs around the LLM

Each of these replaces trust in the model with a check in code.

| ID | Check | Error class it targets (rows) | Notes |
|---|---|---|---|
| C2 | **Row coverage.** Count the result rows in the OCR table and compare with the extracted rows. Re-ask the LLM only for the missing rows, in a small second call. | LLM skipped rows (67); OCR layout splits (18) | Example `lrc-1-00949:photo`: 0 of 26 right. A targeted re-ask costs far less than a full re-run. |
| C3 | **Units.** A table maps the printed unit to UCUM, written to `valueQuantity.code` + `system = http://unitsofmeasure.org`, with the printed form kept in `unit`. Hold the job if the unit's dimension does not fit the test's LOINC property (mass, substance, count, ratio). | Unit not UCUM (311); unit wrong (52); unit missing (54) | Example `lrc-1-00453:photo`. "mcg/dL" written as "mg/dL" is a 1000x error. |
| C4 | **Value must be in the OCR text.** Hold any value that cannot be found in the OCR text. | Invented values (4) | Partly in place already through grounding. |
| C5 | **Flags.** Recompute H/L from the value and reference range, and add a critical level (HH/LL) from a per-test table. Today only H/L/N exist (`gateway/structured_extractor.py:74`, `gateway/intermediate_schema.py:91`). | Critical not flagged (1); critical values caught 12/16 overall, 4/8 on photos | The model's flags: N 4,890, H 591, L 265. |
| C6 | **Patient demographics.** Read labelled header fields (Name, DOB, Sex) from the OCR lines, with the LLM as fallback, and add demographics to the scorer. | DOB right in 74/200 jobs, sex in 29/200, exact name in 141/200 | The extraction prompt never asks for patient fields (`gateway/structured_extractor.py:64-82`), and the scorer does not check them, so F1 hides this. |

**Effort / risk.** Medium in total, low risk; each check is independent and unit-testable.

### 3.5 Replace the model's self-reported confidence with computed gate signals

**Problem.** The model gives confidence 1.0 on 5,752 of 5,765 rows (99.8%). The gate rule "low-confidence extraction" (`gateway/structured_pipeline.py:401`) fired 4 times, and all 4 were false alarms. The gate therefore relies on other checks.

**Evidence that computed signals work.** 16 of the 19 silent errors contain an Observation that has a value but no LOINC code, something the pipeline already knows at gate time. Measured on these test outputs, as an indication only:

| Candidate gate rule | Silent errors it would catch | Clean jobs it would newly hold |
|---|---|---|
| Hold if any Observation has a value but no LOINC code | 16 / 19 | 53 |
| Hold if any Observation has no value | 10 / 19 | 24 |
| Either of the two | 16 / 19 | 59 |

**Proposed fix.** The gate signals become: value found in the OCR (C4), column check passed (3.1), LOINC code found, unit fits the test (C3), row coverage complete (C2).

**Caveat.** The table above is computed on the test set. It is evidence that the signals carry information, not a tuned threshold. The rule set must be chosen on dev.

**Questions for reviewers.** Is "no LOINC code" too strict for rare tests that genuinely have no mapping in our table? Should those go to review, or be delivered with only `code.text`?

### 3.6 Read tables directly from the OCR output (larger change)

**Idea.** PaddleOCR-VL already returns lab result tables as HTML rows and cells. Parse them in code and ask the LLM only:
- which column holds the result, unit, range and date (one short answer per table);
- to normalise test names.

Row-by-row LLM extraction stays as the fallback for pages that are not tables.

**Expected effect.** This removes the date-column and skipped-row classes at the source, together 586 rows. LLM output per page drops from about 2,300 tokens to a few hundred.

**Risk.** Layout variety. Merged cells, tables split across layout blocks and free-text results need fallbacks. The test set has held-out layouts (`test_generalisation`) that should be used to check this.

**Effort / risk.** Medium / medium. Recommended after 3.1 to 3.5 have shown which errors remain.

**Questions for reviewers.**
- Is the OCR's HTML table output stable enough to build on, or should we treat it as a hint and keep the LLM in the loop?

### 3.7 Fine-tune the extraction model (later)

The corpus is synthetic, so the generator can produce unlimited labelled reports from the **train** split. The test and dev splits are never used for training. A LoRA fine-tune of Gemma-4 E4B on the compact schema should fix the remaining format and column habits without moving to a larger, slower model.

Do this only after the schema and checks are final, so the training targets do not change underneath it. Validate on dev, then on `test_generalisation`, to detect overfitting to the generator's layouts.

### 3.8 Take the summary call off the critical path

After extraction the pipeline asks the LLM for a one-line summary (`gateway/structured_pipeline.py:376`, short-answer calls of about 1.3 s). The summary is not scored and not needed for the FHIR Bundle's correctness. Generate it after delivery if the consumer can wait. This saves about 1 to 2 s per job. Small, low risk.

---

## 4. Proposals outside the LLM stage

### 4.1 Test names that do not map to LOINC

**Problem.** The number is right but the test is unidentifiable. 108 rows are affected, **22 of them delivered**.
- **Misread by OCR (55 rows), mostly on photos:** "MCV" became "hcv", "MCH" became "rch", "Platelets" became "total". Example: `lrc-1-00077:photo`.
- **Not mapped (53 rows), mostly on scans:** a footnote mark stuck to the name ("Creatinine 1"), or an unusual alias. Example: `lrc-1-00740:scan_clean`.

The mapper writes these Observations with `code.text` only, and today the gate does not look at that.

**Proposed fix.**
1. The gate rule in 3.5.
2. Strip footnote markers and trailing digits from names.
3. Fuzzy lookup (edit distance up to 2) restricted to tests in the same panel (CBC, renal, lipids), and accepted only when the unit also agrees.

**Risk.** A fuzzy match can map to the wrong test. Requiring unit agreement and panel context is the safeguard.

### 4.2 Units in FHIR

- `valueQuantity` carries the printed unit (e.g. "×10 ^9/L", "Thousand/µL") with no UCUM `code` and `system`. Unit accuracy against UCUM is 0.775.
- **0 of 5,580 reference ranges carry a unit**, so a consumer cannot compare ranges safely.

Fix: C3 in section 3.4, and copy the UCUM unit into `referenceRange.low` and `referenceRange.high`.

### 4.3 Photo OCR

Photo F1 is 0.783 against 0.926 for clean scans, and the photo CER is 0.258 against 0.223. Dropped values are concentrated in a few photos: 57 rows in 4 jobs, e.g. `lrc-1-01271:photo` and `lrc-1-01410:photo`. Misread values affect 38 rows in 16 jobs.

**But the OCR is not where most of the photo gap is.** The OCR text was missing at most 3.3% of current photo values (96 of 2,880; 3 of 2,880 on scans), and only 8.5% of the words in photo result rows (3.8% on scans). Most of what PaddleOCR-VL misses on any page is page furniture: footers, page numbers, laboratory names. The rest of the F1 gap arises in extraction, or in table structure a value-presence check cannot see.

**Proposed experiment:** page dewarping, deskew and contrast normalisation before OCR, and a higher input resolution for photos. Measure CER and recall per condition, against the Tesseract baseline on the same pages.

**Outcome uncertain, effort medium to high.** Recommended after the LLM-stage fixes, because the LLM-stage errors are larger and cheaper to fix, and because the OCR loses few photo values (above).

### 4.4 Review-gate false alarms

50 of 96 held jobs had no value error. Reasons logged for held jobs (a job can have several):

| Reason | Held jobs | Of which false alarms |
|---|---|---|
| Patient name not found in the document | 51 | 25 |
| Items not grounded in the OCR text | 46 | 15 |
| Ambiguous date (day/month order) | 25 | 19 |
| Low-confidence extraction | 4 | 4 |
| Other (unrecognised date format, nameless observation) | 10 | 3 |

**Root causes.**
- The name check requires the extracted patient name verbatim in the OCR text. The OCR often misspells names: "Frankel" for "Frankie", "WEKLOWAY" for "WEXLOWAY".
- The date check holds every date where day and month could be swapped, even when the lab's locale or another date on the page settles it.

**Proposed fix.** Fuzzy name grounding (edit distance up to 2 per token). Resolve the date order from the lab's locale or from other unambiguous dates on the page before holding.

**Risk.** These are safety checks; loosening them must be measured on both sides, the review rate and the silent-error rate.

---

## 5. Defects found while inspecting outputs (independent of the proposals)

| # | Defect | Evidence | Effect | Fix |
|---|---|---|---|---|
| D1 | **Every delivered job raises an exception after delivery.** `gateway/orchestrator.py:424` (and 406) reads `downstream_result.created_resources`. Only the HAPI FHIR adapter's result has that field; the Node.js adapter's `DownstreamResponse` (`gateway/adapters/downstream.py:26`) does not. | 104 of 104 delivered jobs log `AttributeError: 'DownstreamResponse' object has no attribute 'created_resources'` right after `Downstream delivery completed (200)`. The callback is then sent with `status=FAILED`. | The bundle **is** delivered, but the backend is told the job failed. The job's stage timings are never saved, because they are written after that line. Evaluation scores are unaffected. | `getattr(downstream_result, "created_resources", [])` at both sites, plus an integration test on the Node.js path. |
| D2 | **Binary `contentType` is wrong for image uploads.** | 148 of 148 image uploads (JPEG/PNG) are labelled `application/pdf` in the Bundle's Binary. The 52 multi-page reports uploaded as real PDFs are labelled correctly. | A FHIR client would open a photo as a PDF. | Set `contentType` from the upload's detected MIME type. |
| D3 | **Reference ranges have no unit.** | 0 of 5,580. | Ranges cannot be compared safely. | See 4.2. |
| D4 | **Gold data: `birthDate` disagrees with the printed date of birth.** | 122 of 200 items: the gold FHIR birth year differs from the year printed on the report. It appears to be derived from the printed age. | No current metric uses it. It would corrupt a demographics metric (C6). | Fix in the next gold-data version; keep the frozen set unchanged. |
| D5 | **The scorer's unit check is string-exact against UCUM.** | "×10 ^9/L" and "10*9/L" count as different. | "Unit accuracy" measures UCUM conformance, not whether the unit is semantically right. Both are worth reporting. | Report two numbers: semantic unit accuracy and UCUM conformance. |
| D6 | **Kaggle notebook's progress loop never ends.** | Cell 4's `alive()` checks `os.kill(pid, 0)` and `/proc/<pid>`, both true for the finished build, which the kernel never reaped (a zombie). | Cell 5 (the result) never runs on its own. | Use `build.poll()`, or treat process state `Z` as finished. |

---

## 6. Recommended order, and open questions

**Order.**
1. D1, D2 (bugs; small).
2. 3.1 date column + 3.3 comparator + 3.2 compact schema (one schema change, done together).
3. 3.4 deterministic checks + 3.5 computed gate signals + 4.1 name mapping.
4. Measure on dev. Freeze the code. One new test run.
5. Then 3.6 (table-native extraction), 4.3 (photo preprocessing), 4.4 (gate false alarms).
6. 3.7 (fine-tuning) last.

**Expected outcome of steps 1 to 3 (to be measured, not promised):**
- They address the date-column, censored-value, skipped-row, unit and name-mapping classes: the large majority of value errors.
- They address 16 of the 19 silent errors through the gate signals (counted on the test outputs; indicative only).
- They cut LLM writing time by roughly half (estimate in 3.2).

**Open questions for reviewers.**
1. Is a single shared L4 running both the OCR VLM and the LLM the right deployment, or should extraction move to a separate GPU or a hosted model once volume grows? (Only the open, synthetic or de-identified data path may use external APIs; patient data must stay on our infrastructure.)
2. Is a 4B-parameter model at 4-bit the right size here, given that most errors trace to schema and prompt design rather than model capacity? Is there a case for an 8B to 12B model at the cost of speed?
3. How strict should "deliver without review" be for a clinical integration? A silent-error rate near 10% (16% on photos) is too high for unattended delivery. What target would you set, and at what review rate?
4. Are FHIR R5 JSON-schema validity plus our own checks enough, or should the official HL7 validator (profiles, terminology) run in CI on sample bundles?
5. Any concerns with dropping evidence offsets and boxes (3.2) for audit or provenance requirements?

---

## 7. How to reproduce or inspect

- **Run artifacts** (on the evaluation machine): `~/cfi/runs/20261213T043903Z-doc2fhir_smoke_small_gpu-test_primary100/`. This contains per-job outputs for every stage (`gateway_runtime/{ocr,classification,extraction,normalized,fhir}_outputs/`), logs (`logs/gateway.log`, `logs/extractor.log`), the resolved profile (`manifest.json`) and GPU samples (`gpu.csv`).
- **Scoring:** `python ai/eval-data/score_doc2fhir.py --set test_primary --pred <run>/doc2fhir_dev.jsonl --only-predicted`.
- **Interactive debug console:** a static HTML page (overview, root causes, LLM stage, item explorer with every pipeline stage per item, engineering issues). It is built from the run folder by a read-only analysis script; both ship with this document in the `doc2fhir_debug/` folder (`index.html`, `data.js`, `img/`, `tools/`). Open `index.html` in a browser; individual items have links such as `index.html#item=lrc-1-00277:photo/score`.
- **Code:** tag `doc2fhir-eval-freeze-2026-12-13` (commit `e355141`) on branch `ai-eval-v1`.

All figures in this document come from the measured run, except where marked as an estimate. They cover all 200 items of the run.
