# CFI-Care AI layer: evaluation report, 2026-12-13

**Scope:** DOC2FHIR held-out test (lab report images to FHIR R5) and the Clinical RAG index build.
**Status:** final for this session. Every number below was measured in the runs named here. Anything not measured is marked UNMEASURED.
**Code under test:** branch `ai-eval-v1`, commit `e355141`, tag `doc2fhir-eval-freeze-2026-12-13`.
**Companion documents:** `doc2fhir-engineering-upgrades.md` (root causes and proposed fixes, for review), the debug console (`doc2fhir_debug/index.html`, built from the same run).

---

## 1. Summary

- **DOC2FHIR turned 200 of 200 held-out lab report images into valid FHIR R5 bundles** (100 reports, each as a clean scan and a phone photo; 0 failed jobs).
- **Field F1 0.855** overall: 0.926 on clean scans, 0.783 on phone photos.
- **19 of 200 documents (9.5%) were delivered with a wrong value and no warning** ("silent errors"): 3% of scans, 16% of photos. The review gate held 48% of documents for a human.
- **Critical values caught: 12 of 16** (8/8 on scans, 4/8 on photos).
- **Three quarters of all value errors start in the LLM step**, and one cause alone (reading an earlier visit's column in cumulative reports) is 57% of them. Section 5.
- **Speed and cost:** median 46.4 s per page on one NVIDIA L4; the LLM is 86% of that. The whole L4 session cost about $4.64 at list price, under the $7 cap.
- **OCR baseline:** on the same 200 pages, PaddleOCR-VL's text was missing 3 of 2,880 current result values on clean scans and 96 (3.3%) on photos, against 35 (1.2%) and 1,813 (63%) for Tesseract 5.3.4 at default settings. On whole-page character error rate Tesseract looks better on clean scans (0.092 vs 0.223) because PaddleOCR-VL's layout step leaves out footers and page furniture. Section 4.3.
- **Clinical RAG index:** built from the MIMIC-IV FHIR demo, complete and verified: 927,665 points from 927,109 resources, 0 failed, 20 shards with matching checksums. **The RAG system itself was not evaluated in this session;** it was on 2026-12-16 ([report](RAG_EVAL_REPORT_2026-12-16.md)).

## 2. What was run, and how

### 2.1 Protocol (written before the results)

The protocol was recorded at 04:20 UTC, before any test item ran (work log decision M-36):

1. **Speed and gate fixes** were set from an exploratory run and code reading, then confirmed on one **dev pass**: 20 dev items: 10 clean scans and 10 photos from 20 different reports (`20261213T041305Z`). They are the first 20, by report ID, of the 29 dev reports that come as a clean scan or a photo (`run_doc2fhir.py --limit 20`; each dev report has one picture condition). The other 9 and the dev PDFs and noisy scans were not run, F1 0.877, R5 valid 100%, review 60%, silent 1/20, critical 3/3, median 43.7 s/page, cost $0.28.
2. **Ungrounded-item policy** chosen on the dev pass by a fixed rule (lower silent-error rate, then lower review rate, then the safe default). Replayed on the saved dev outputs: "review" gave silent 1/20, "drop" gave 4/20, so **"review"** (the existing default; no code change).
3. **Which conditions to test** was decided by dev speed: median ≤ ~45 s/page means clean scans plus photos (200 items); 45-90 s means photos only; above 90 s, stop. Dev median was 43.7 s, so **`test_primary` scan_clean + photo**.
4. **Freeze** at `e355141`, then run the test set **once**, with no changes afterwards. Budget $7 for the whole L4 session.

### 2.2 Data

- `lifefrom/lab-report-corpus` (CC BY 4.0, pinned at `43c5128e`), synthetic reports: every person, laboratory and value is invented.
- `test_primary`: 100 US/UK reports, stratified by layout. Each report exists as clean scan, noisy scan, photo and born-digital PDF; **this run used the clean scan and photo of each (200 items)**. Gold: page transcripts, 2,880 coded result fields, one gold R5 bundle per report. Details: `ai/eval-data/FROZEN.md`.

### 2.3 System under test

| Part | What | Pinned |
|---|---|---|
| OCR | PaddleOCR-VL-1.5 (0.9B) with PP-DocLayoutV3, served by vLLM | HF revision `c58f4eb0` |
| LLM | Gemma-4 E4B instruct, Q4_K_M GGUF, on llama.cpp, thinking off, temperature 0, JSON-schema output | HF revision `bfc15c38` (`unsloth/gemma-4-E4B-it-GGUF`) |
| Pipeline | classify, extract, ground (quote check), review gate, FHIR R5 mapping and JSON-schema validation, delivery to a Node.js stub | commit `e355141` |
| Hardware | Lightning AI Studio, 1 × NVIDIA L4 (23 GB), $0.80/h | |

The exact engine versions, model files and settings are in the run's `manifest.json`.

### 2.4 Scoring

`ai/eval-data/score_doc2fhir.py --set test_primary --pred <run>/doc2fhir_dev.jsonl --only-predicted`. Precision = correct values / values emitted; recall = correct values / gold fields; F1 per slice. OCR character error rate (CER) = pooled edit distance against the printed text, after flattening OCR HTML tables to text (decision M-38). A **silent error** is a document delivered without review that contains a wrong, extra or invented value. A **critical value is caught** when its value is right and it is flagged abnormal.

## 3. Disclosures that affect how to read the numbers

1. **Part of the test set was seen before the freeze.** Two earlier exploratory runs (`20261213T004956Z` on a T4 and `20261213T021037Z` on the L4) used 34 `test_primary` reports. Their findings (every document held for review; some invented values) motivated the gate and speed changes. None of their numbers is reported, but the changes were not designed blind to those 34 reports. A clean confirmation would rerun on `test_generalisation` or a fresh draw.
2. **Only two of four conditions were tested.** Noisy scans and born-digital PDFs were not run (by the speed rule in 2.1). No claim covers them.
3. **The locale-generalisation set (DE, ES, FR, RO) was not run.**
4. **Thresholds were not tuned on test.** The gate counterfactuals in section 6 are computed on the test outputs and are indicative only.
5. **Gold patient data has a known defect:** the gold `birthDate` differs from the printed date of birth in 122 of 200 items (it is derived from the printed age). No reported metric uses it; patient checks in section 5.3 compare against the printed page instead.

## 4. DOC2FHIR results

### 4.1 Main table

| | All (200) | Clean scan (100) | Photo (100) |
|---|---|---|---|
| Field F1 | **0.855** | **0.926** | **0.783** |
| Precision / recall | 0.862 / 0.848 | 0.930 / 0.922 | 0.794 / 0.773 |
| Valid FHIR R5 (JSON schema) | 100% | 100% | 100% |
| Sent to human review | 48% | 44% | 52% |
| **Silent errors** | **19 (9.5%)** | 3 (3%) | 16 (16%) |
| Critical values caught | 12/16 | 8/8 | 4/8 |
| Unit accuracy (UCUM) | 0.775 | 0.847 | 0.704 |
| LOINC accuracy | 0.757 | 0.773 | 0.742 |
| OCR CER (PaddleOCR-VL) | 0.241 | 0.223 | 0.258 |
| Time per page, median / p90 | 46.4 / 62.6 s | 46.5 / 62.6 s | 46.4 / 62.6 s |

The critical-value counts are small (8 per condition): read them as counts, not rates.

### 4.2 Review gate

| | Had a value error | No value error |
|---|---|---|
| Held for review | 46 (caught) | 50 (false alarm) |
| Delivered | **19 (silent error)** | 85 (clean) |

<p align="center"><a href="img/doc2fhir-gate.png"><img src="img/doc2fhir-gate.png" alt="Review gate on 200 documents: 85 delivered correct, 19 delivered with a silent error, 46 held with a real error, 50 held as false alarms" width="720"></a></p>

Why documents were held (a document can have several reasons): patient name not found in the document 51 (25 false alarms), ungrounded items 46 (15), ambiguous date 25 (19), other 10 (3), low-confidence extraction 4 (4).

### 4.3 OCR baseline: Tesseract 5.3.4, default settings, same pages

**Whole page**, as the scorer measures it (pooled over the 100 pages per condition):

| | PaddleOCR-VL CER | Tesseract CER | PaddleOCR-VL WER | Tesseract WER |
|---|---|---|---|---|
| All | 0.241 | 0.285 | 0.273 | 0.390 |
| Clean scan | 0.223 | **0.092** | 0.245 | **0.174** |
| Photo | **0.258** | 0.478 | **0.300** | 0.605 |

**Where the missing words are.** Printed words missing from the OCR text (multiset difference against the gold transcript), split by region of the page:

| Region of the printed page | Words | PaddleOCR-VL scan | Tesseract scan | PaddleOCR-VL photo | Tesseract photo |
|---|---|---|---|---|---|
| Header (before the first result row) | 5,741 | 12.6% | 2.5% | 23.2% | 40.8% |
| **Result rows** | 19,118 | **3.8%** | **11.2%** | **8.5%** | **56.9%** |
| Other lines inside the table (section titles, column headers) | 2,426 | 35.4% | 4.2% | 38.3% | 42.7% |
| Footer and notes | 2,809 | 74.6% | 4.6% | 75.5% | 50.4% |
| **Current result values absent from the OCR text** | 2,880 | **3 (0.1%)** | **35 (1.2%)** | **96 (3.3%)** | **1,813 (63%)** |

- **What PaddleOCR-VL loses is mostly page furniture**, not results. Its most-missed words are the corpus's "SYNTHETIC TEST DOCUMENT, not a real patient" footer, "Page 1 of 1" and laboratory names. Its layout step leaves those regions out. On the result rows it misses fewer words than Tesseract on both conditions. The whole-page CER therefore ranks the engines the wrong way round for this task on clean scans.
- **Region rule, defined after the run, on the test set:** a printed line is a *result row* if it contains the printed name of any gold field of that report (current, earlier-date or no-value) and a digit. Lines before the first result row are the header, lines after the last are footer and notes, and the rest are other lines inside the table. It was written to explain the numbers above, not to tune anything, and no system setting depends on it.
- **"Absent from the OCR text" is a ceiling, not an accuracy.** A value whose printed text appears in the OCR output can still be attached to the wrong row or read in the wrong column. The claim this supports is "the OCR lost at most X% of current result values".
- **Text normalisation does not change the picture.** With Unicode NFKC and dash folding applied to both sides (so the micro sign, Greek mu and the dash variants compare equal), whole-page CER moves from 0.223 to 0.221 (PaddleOCR-VL, scan), 0.258 to 0.257 (photo), 0.092 to 0.091 (Tesseract, scan) and 0.478 to 0.477 (photo); result-row words missing move from 3.8% to 3.1%, 8.5% to 7.7%, 11.2% to 10.2% and 56.9% to 56.3%; absent values do not change. The tables above are before normalisation, matching the scorer.
- Same 200 pages, same gold, Tesseract `eng` with default settings and no preprocessing. A tuned Tesseract (page segmentation mode, upscaling, deskew) would likely do better, especially on scans; that was not tried.
- PaddleOCR-VL also returns tables as tables, which keeps each test, value, unit and range on one row; the extraction step relies on that.
- Tesseract ran on the Studio's 4-core CPU. It was restarted partway with a different thread setting, so **its speed is not reported**.
- Reproduce: `ai/eval-data/analysis/ocr_regions.py` (output `~/cfi/runs/ocr_norm_comparison.json`).

<p align="center"><a href="img/doc2fhir-ocr-regions.png"><img src="img/doc2fhir-ocr-regions.png" alt="Share of printed words missing from OCR text by page region, PaddleOCR-VL against Tesseract, for clean scans and phone photos" width="720"></a></p>

### 4.4 Recall by hard case (lowest first)

`censored_value` 0.32 (96 rows), `unit_change_between_dates` 0.43 (28), `footnote_method_change` 0.64 (22), `ambiguous_name` 0.68 (68), `calculated` 0.76 (412), `critical_value` 0.81 (16), `missing_unit` 0.82 (40), rows with no hard case 0.86 (4,572), `pct_abs_differential` 0.88 (580), `comment_in_value` 0.90 (10), `split_table` 0.93 (92).

## 5. Failure analysis

### 5.1 Where the 906 wrong, missing and extra values come from

Each error row was given one cause by `analyze.py` (read-only; mirrors the scorer's matching and inspects the saved OCR and LLM outputs).

| Cause | Stage | Rows | Documents | Delivered rows / documents |
|---|---|---|---|---|
| Earlier-date column read instead of the current one | LLM | **519** | 33 | **145 / 6** |
| Unit right but not written as UCUM | Mapping | 311 | 84 | 149 / 49 |
| LLM skipped a row present in the OCR | LLM | 67 | 7 | 2 / 2 |
| Censored value ("< 0.5") emitted without a number | LLM schema | 57 | 44 | 26 / 18 |
| OCR dropped the value | OCR | 57 | 4 | 1 / 1 |
| Test name misread by OCR, so no LOINC | OCR, mapping | 55 | 22 | 19 / 10 |
| Unit missing | LLM, mapping | 54 | 39 | 30 / 20 |
| Test name not mapped to LOINC | Mapping | 53 | 8 | 3 / 3 |
| Unit wrong (different meaning) | LLM, mapping | 52 | 21 | 21 / 8 |
| OCR misread the value, LLM copied it | OCR | 38 | 16 | 12 / 6 |
| Smaller causes (value elsewhere in the OCR text, layout splits, LLM misreads, invented values, unclear) | mixed | 61 | | |

(Unit rows overlap with value rows; the table counts error rows per cause.)

- **About 75% of the value errors start in the LLM step or the schema it fills** (683 of 906): earlier-date column 519, skipped rows 67, censored values 57, a number taken from a header, footnote or range 25, misread values 8, invented values 4, and rows emitted without a value 3. Of the rest, 169 start in the OCR, 53 in code mapping, and 1 has no clear cause.
<p align="center"><a href="img/doc2fhir-error-causes.png"><img src="img/doc2fhir-error-causes.png" alt="The 906 wrong, missing or extra DOC2FHIR values by cause, led by 519 where an earlier-date column was read" width="720"></a></p>

- **The earlier-date column alone is 57%.** Many labs print today's results next to the previous visits'. The extractor takes the first number after the test name, which is the oldest column. The grounding check (added in `acda5c7`) accepts "the first number after the name" too, so it confirms the wrong value. Example: `lrc-1-03454`, both scan and photo delivered with 24 of 25 values from an older visit, 6 of them changing between normal and abnormal (WBC 10.7 delivered as 12.9, flagged High).
- **Photos fail differently:** OCR-side causes (dropped values, misread names and values) are almost all on photos.
- **But most of the photo gap is not values the OCR lost.** The OCR lost at most 3.3% of current photo values (section 4.3), while photo F1 is 0.783 against 0.926 for scans; the earlier-date column alone has 394 photo rows against 125 scan rows. The rest of the gap arises in extraction, or in table structure the value-presence check cannot see (a value present but on the wrong row or column). Either way it argues for the LLM-stage fixes before photo preprocessing.

### 5.2 The LLM stage

- 86% of page time (median 43.7 of 50.6 s per job).
- Extraction writes a median 2,302 output tokens per page (p90 3,988) at about 60 tokens/s; writing is 98% of LLM time (9,013 s writing vs 198 s reading input over 603 calls).
- **The 603 calls**, joined to jobs by time (199 jobs made exactly 3 calls: classify, extract, summarise): 400 classification and summary calls; 200 first extraction calls; and 3 more extraction calls from one job (`lrc-1-02374:photo`), whose first answer hit the 6,144-token cap and was split. Grouped by answer length, 192 extraction answers are over 600 tokens, 9 are 200 to 600 tokens (three short reports of 2 or 3 rows, each as scan and photo; two photos where few rows were extracted, 6 of 41 and 0 of 25; and the last part of the split job) and 2 are under 200 tokens.
- **Three jobs extracted no results at all** although their OCR text was normal (CER 0.24 to 0.31): `lrc-1-00949:photo`, `lrc-1-03329:scan_clean`, `lrc-1-03936:photo`. All three were held for review.
- **Only 5.3% of what it writes is the result value.** Evidence quotes and offsets are 33.8%, reference ranges 20.9%, per-row dates 8.2%, confidence 6.4%.
- **Confidence carries no signal:** 1.0 on 5,752 of 5,765 rows. The low-confidence gate rule fired 4 times, all false alarms.

### 5.3 Patient and FHIR details

- Against the printed page: patient name exact in 141/200, date of birth in 74/200, sex in 29/200.
- 0 of 5,580 reference ranges carry a unit.
- Every uploaded image (148 of 148) is stored in the bundle's Binary as `application/pdf`; the 52 real PDFs are labelled correctly.
- Every delivered job (104 of 104) logs an `AttributeError` after delivery (`gateway/orchestrator.py:406/424` reads `downstream_result.created_resources`, which the Node path's response object does not have). Delivery itself succeeded; the job's stage timings are lost, so latency comes from log timestamps.

## 6. Gate counterfactuals (indicative only, computed on test)

| Extra rule | Silent errors it would catch | Extra correct documents held |
|---|---|---|
| Hold if any result has a value but no LOINC code | 16 / 19 | 53 |
| Hold if any result has no value | 10 / 19 | 24 |
| Either | 16 / 19 | 59 |

These would need choosing on dev data and confirming on a fresh test set before any claim.

## 7. Speed, GPU and cost

| Stage (from gateway log timestamps) | Median | p90 | Max |
|---|---|---|---|
| OCR (PaddleOCR-VL + layout) | 6.7 s | 10.5 s | 43.5 s |
| LLM stages (classify, extract, ground, map, validate) | 43.7 s | 76.3 s | 168.6 s |
| Delivery | 0.02 s | 0.03 s | 0.03 s |
| Whole job | 50.6 s | 86.6 s | 177.1 s |

- Per page (the scorer's measure): median 46.4 s, p90 62.6 s, max 178.2 s. One job at a time; throughput under concurrency is UNMEASURED.
- **GPU** (23,229 samples, every 0.5 s, 04:39 to 07:52 UTC): memory a constant 7,647 of 23,034 MiB; utilisation median 91% (mean 80%); power median 72 W, max 78 W.
- **Startup:** OCR server 64 s, extractor 6 s, gateway 2 s.
- **Cost:** test run $2.58; dev pass $0.28. The whole L4 session (02:05 to 07:53 UTC, 5.8 h, including setup, both exploratory runs, the dev pass and the test run) is about **$4.64 at $0.80/h list price**, computed from machine times, not from an invoice. Per page: **$0.013 by wall clock** ($2.58 for the test run / 200 pages, including startup and idle time); $0.011 counting processing time only.

## 8. Clinical RAG index

| Item | Value |
|---|---|
| Source | MIMIC-IV FHIR demo v2.1.0 (open access, ODbL), 32 of 32 files matching PhysioNet's SHA256SUMS |
| Embeddings | dense `BAAI/bge-base-en-v1.5` (768-d) + sparse `prithivida/Splade_PP_en_v1` |
| Collection | `mimic_demo_fhir`, 30 resource files in 2 build streams (chartevents alone; everything else) |
| Built on | Kaggle, 2 × T4, 2 processes, shard mode; finished 08:56 UTC 2026-12-13 |
| Result | **927,109 resources indexed, 927,665 points, 0 failed**; 1,826 resources of shared types skipped by design; 927,109 + 1,826 = 928,935, the line count of the source |
| Integrity | 20 shards copied to the Studio; every shard's sha256 and point count match the build log; 927,665 unique point IDs; `index_manifest.json`, `plan.json`, `index-p0.jsonl`, `index-p1.jsonl` match the checksums Kaggle printed |

- Build speed on CPU was measured at 0.45 resources/s (about 24 days for this index), which is why it ran on Kaggle GPUs. A pooled-SPLADE change raised sparse encoding from 8 to 33 texts/s on one T4 with the same output (max difference 2.4e-07 on 50 texts).
- **Not done when this was written (done since, see the [RAG report](RAG_EVAL_REPORT_2026-12-16.md)):** loading the shards into Qdrant on the Studio (`scripts/load_shards.py`), recording the loaded collection's hash, and the Clinical RAG evaluation (`docs/EVAL.md`). Retrieval quality, answer quality and RAG latency are UNMEASURED.
- **Licence:** the index is derived from ODbL data, so it may only be published under ODbL with attribution to PhysioNet and the MIMIC-IV demo.

## 9. Defects found during the evaluation

Numbered as in `doc2fhir-engineering-upgrades.md`, section 5. The earlier-date column is a failure cause, not a code defect: it is cause 3.1 in that document.

| ID | Defect | Seen as |
|---|---|---|
| D1 | Post-delivery `AttributeError` on the Node path | 104 of 104 delivered jobs |
| D2 | Images labelled `application/pdf` in the Binary | 148 of 148 images; the 52 real PDFs are labelled correctly |
| D3 | Reference ranges carry no unit | 0 of 5,580 |
| D4 | Gold `birthDate` derived from age, disagrees with printed DOB | 122 of 200 items |
| D5 | The scorer's unit check is string-exact against UCUM | "×10 ^9/L" and "10*9/L" count as different |
| D6 | Kaggle notebook's progress loop never ends: `alive()` counts the finished build (an unreaped zombie) as running | cell 4 kept looping after the build ended; cell 5 had to be run by hand |

None of these is fixed; the code stays frozen at `e355141` for this report.

## 10. Remaining issues, in priority order

1. Failure cause 3.1, the earlier-date column: the largest single cause and the main source of silent errors on clean scans.
2. Silent errors on photos (16%) and critical values on photos (4/8).
3. Censored values ("< 0.5", "> 90") have no place in the schema: recall 0.32.
4. Units not written as UCUM, and no units on reference ranges (D3).
5. Patient date of birth and sex extraction.
6. The review gate: 50 false alarms out of 96 holds, and a confidence signal that is always 1.0.
7. The post-delivery exception (D1) and the Binary content type (D2).
8. Not yet measured: noisy scans, PDFs, the locale set, and concurrency. The Clinical RAG evaluation followed on 2026-12-16.

Proposed fixes and their reasoning: `doc2fhir-engineering-upgrades.md`.

## 11. What the evidence supports

Supported, with the conditions attached:
- 200 held-out synthetic lab report images (clean scans and phone photos) were converted to FHIR R5 with 100% schema validity and field F1 0.855 (0.926 on clean scans), on one L4 GPU at a median 46 s and $0.013 per page (wall clock).
- 19 of 200 documents (9.5%) were delivered with a wrong value and no warning. One LLM failure mode, reading an earlier-date column, accounts for 57% of the value errors.
- On the same 200 pages, PaddleOCR-VL's text was missing 3 of 2,880 current result values on clean scans and 96 (3.3%) on photos, against 35 (1.2%) and 1,813 (63%) for Tesseract 5.3.4 at default settings. This is a ceiling on values lost, not a read-accuracy figure.
- The Clinical RAG index holds 927,665 points (dense and sparse vectors) from the MIMIC-IV FHIR demo, with checksum-verified shards.

Not supported:
- That PaddleOCR-VL has a lower whole-page error rate than Tesseract (on clean scans it does not), or anything against a tuned Tesseract.
- Any claim about noisy scans, PDFs, non-English locales, or Clinical RAG answer quality.
- Accuracy on real patient documents: the corpus is synthetic.

## 12. Artifacts and reproduction

On the Lightning Studio (`/teamspace/studios/this_studio`):

| What | Where |
|---|---|
| Test run (predictions, gateway logs, runtime outputs, `manifest.json`, `gpu.csv`, `engine_metrics/`) | `~/cfi/runs/20261213T043903Z-doc2fhir_smoke_small_gpu-test_primary100/` |
| Final scores | same folder, `scores_final_only_predicted.json` |
| Dev pass | `~/cfi/runs/20261213T041305Z-doc2fhir_smoke_small_gpu-dev20/` |
| OCR region and normalisation comparison | `~/cfi/runs/ocr_norm_comparison.json` (script `ai/eval-data/analysis/ocr_regions.py`) |
| Tesseract outputs and scores | `~/cfi/runs/tesseract_test_primary100.jsonl`, `.scores.json` (per condition: `tess_scan_clean.jsonl`, `tess_photo.jsonl`) |
| RAG index shards and manifests | `~/cfi/kaggle_shards/` (3.8 GB) |

The run's manifest marks the checkout "dirty". The only differences from `e355141` are missing `node_modules` links, a modified OCR `history.db` and one Keycloak file; no code under test.

Re-score:
```
cd ~/CFI-Care/ai
R=~/cfi/runs/20261213T043903Z-doc2fhir_smoke_small_gpu-test_primary100
python eval-data/score_doc2fhir.py --set test_primary --pred $R/doc2fhir_dev.jsonl --only-predicted --out scores.json
python eval-data/score_doc2fhir.py --set test_primary --pred ~/cfi/runs/tesseract_test_primary100.jsonl --only-predicted --out tess_scores.json
```
Use `--only-predicted`: without it, the "all" slice counts the two conditions that were not run as missing.
