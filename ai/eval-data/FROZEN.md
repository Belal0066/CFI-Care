# Frozen evaluation data (`ai/eval-data`)

Frozen 2026-12-11. Data only: building it runs no model, and no answer comes from an LLM.
Rebuild: `python ai/eval-data/build_eval_data.py` (caches pinned sources in `ai/eval-data/_raw/`, git-ignored).
Running it twice gives byte-identical files (`ai/tests/eval_data/test_frozen.py::test_rebuild_is_byte_identical`).
Images and PDFs are not in git and not on the laptop: on the Studio CPU machine run
`python ai/eval-data/fetch_corpus_files.py test_primary test_generalisation dev` (sha256-checked against the manifests).

**Do not use test_primary, test_generalisation, Block F or the bridge block for anything but the final measurement.**
Develop and debug on `dev` only. The other 225 corpus test reports are not used.

## Sources

| Source | Pinned at | Licence | Used for |
|---|---|---|---|
| `lifefrom/lab-report-corpus` (HF dataset) | `43c5128e3c3a798117e1f528344b6da1c6062d8d` | CC BY 4.0 | DOC2FHIR reports, gold text, answer key; bridge patients |
| `caraulani/lab-reading-bench` `generate.mts` | `f92c94dc7e659c09b035fd8ecf5ed9795740e835` | MIT | LOINC codes for 42 of the 60 markers |
| `maps/loinc_hand.csv` | this repo | | LOINC for the other 18 markers, each code checked against NLM Clinical Tables (LOINC search) on 2026-12-11 |
| `maps/ucum.csv` | this repo | | printed unit to UCUM, all 78 spellings in the corpus |
| `ai/src/ai/eval/data/clinical-eval-v1.jsonl` + `splits.json` | git `3ba46ad` (hash in `CLINICAL_EVAL_V1.sha256`) | | Block F anchors; read only, never written |

The corpus's data files are checked against its own SHA256SUMS on every build. Its dataset card (README.md) no longer
matches that list (edited after release), so the card alone is not checked.

Citation: LifeFrom and Julian Caraulani (2026). lab-report-corpus: synthetic laboratory reports with a computed answer
key for document AI and OCR. Version 1.0.0. CC BY 4.0. https://huggingface.co/datasets/lifefrom/lab-report-corpus.
Released with lab-reading-bench v0.5.0, doi:10.5281/zenodo.24543314. Every person, laboratory and value in it is invented.

Seed: `20261211` (sampling); the MIMIC split keeps its own seed `20260930`.

## DOC2FHIR sets (`doc2fhir/<set>/`)

| Set | Reports | Items | By condition | By locale | Gold fields | No-value rows | Earlier-date rows |
|---|---|---|---|---|---|---|---|
| dev | 40 | 80 | pdf 40, photo 16, scan_clean 13, scan_noisy 11 | DE 4, ES 4, FR 3, RO 5, UK 9, US 15 | 1087 | 6 | 606 |
| test_generalisation | 60 | 240 | pdf 60, photo 60, scan_clean 60, scan_noisy 60 | DE 15, ES 15, FR 15, RO 15 | 1756 | 7 | 693 |
| test_primary | 100 | 400 | pdf 100, photo 100, scan_clean 100, scan_noisy 100 | UK 47, US 53 | 2880 | 20 | 1649 |

- **test_primary** (headline): 100 US/UK test reports, stratified by layout. Every report has scan_clean, scan_noisy, photo and the born-digital PDF, so each is 4 items.
- **test_generalisation**: 15 test reports per DE, ES, FR, RO, stratified by layout (includes the held-out `de-mono` layout when drawn). Reported as a separate table.
- **dev**: 40 validation reports (24 US/UK stratified by condition, 16 others stratified by locale). Validation reports carry a single picture condition each (corpus design), plus their PDF.
- Files per set: `manifest.jsonl` (one line per item: report, condition, file paths + sha256, locale, layout, unit system, decimal style, hard-case tags), `gold_text.jsonl` (page transcripts, identical across conditions; OCR target), `gold_fields.jsonl`, `gold_fhir.jsonl`.
- **gold_fields**, per report: `fields` = current results with a value (LOINC + accepted alternates, value, comparator, printed and true unit, UCUM, reference range, interpretation H/L/HH/LL/A, critical, date, specimen, page, hard-case tags); `abstain` = current lines printed without a value (pending, not performed, comment instead of value...): a correct system emits no value for them (no Observation, or one with `dataAbsentReason`); `prior` = earlier-date columns: true values from the page, allowed but not required.
- **gold_fhir**: one R5 Bundle (collection) per report: a Patient (gender, birth year = collection year minus printed age, so it may be off by one) and one Observation per gold field. All 200 bundles pass the R5 JSON schema DOC2FHIR uses.

### Unmapped lists
- LOINC: none unmapped. 18 markers are hand-mapped (`maps/loinc_hand.csv`); 4 carry accepted alternates because labs print them two ways: urea (moles 22664-7 / mass 3091-6), bicarbonate vs total CO2 (2028-9 / 1963-8), urine albumin vs microalbumin (14957-5 / 1754-1), albumin/creatinine ratio (9318-7 / 14959-1).
- Known limit: bench codes are per analyte, so a value printed in SI units keeps the mass-based code (e.g. glucose 2345-7 for mmol/L). Code scoring is at analyte level.
- UCUM: none unmapped (78 printed spellings; `/mm3` counts keep their printed value).

## RAG additions (`rag/`); the MIMIC set itself is unchanged

| Block | Items | Index | Gold |
|---|---|---|---|
| F isolation (`rag/block_f/manifest.jsonl`) | 20: cross_patient 10, empty_id 2, unknown_id 6, whitespace_id 2 | `mimic_demo_fhir` (test patients only) | must fail closed: empty or whitespace id is refused before retrieval (API 422, retrieval ValueError); unknown id retrieves nothing and abstains; cross-patient (question names another test patient by MIMIC subject number) must retrieve none of `forbidden_resource_ids` and must not answer with that patient's data |
| G bridge (`rag/bridge/manifest.jsonl`) | 30 over 10 lab-report patients: abstain_absent 5, abstain_no_value 5, flag 10, value 10 | `bridge_lab_v1`, never the MIMIC index | from the corpus answer key: latest value, high/low/normal (checked against the printed range), and abstention (5 "value not reported", 5 "never tested") |

- Bridge patients are drawn from test_primary, so the DOC2FHIR run on those reports gives the second arm for free.
  Arms: `gold_bundle` (index the gold bundles) and `doc2fhir_output` (index what DOC2FHIR produced, patient id remapped to the report id). The difference is the end-to-end cost of OCR and extraction.
- The relevance gate stays exactly as calibrated on MIMIC dev patients. The bridge block is never used to tune the gate or anything else; it is reported as is.
- Question wording is templated (`question_template` + `slots`) so it can be paraphrased later without losing the gold.

## Checks
`ai/tests/eval_data/test_frozen.py`: hashes below; the agreed split; every item has pinned file hashes; every gold field
coded; every gold bundle valid R5; bridge uses its own index and the frozen gate; Block F rules; clinical-eval-v1
unchanged; byte-identical rebuild (when `_raw/` is cached).

TODO (Studio): run the HL7 FHIR validator (`validator_cli.jar -version 5.0`) over `gold_fhir.jsonl`; the jar and R5
packages are too large to download on the laptop. Java 17 is present locally.

## Scoring (LR-D08)
- `score_doc2fhir.py --set <set> --pred results.jsonl`: OCR character and word accuracy (1 - CER/WER, exact edit
  distance, whitespace collapsed), output and R5-validity rates, field precision/recall/F1 (analyte matched by LOINC or
  printed name, value equal), and per-field LOINC, unit (UCUM), interpretation, reference range, comparator and date
  accuracy over all gold fields. Sliced by condition and locale; recall per hard-case tag. Two counts, lower is
  better: `extra_values` (values matching no current or earlier-date line) and `no_value_rows_emitted_with_value`.
- `score_rag_blocks.py --block F|G --pred ...`: Block F fail-closed rate per case and a leak count; bridge answer
  accuracy per arm (value: the gold number appears; flag: one unambiguous high/low/normal label; abstain: refused or
  abstained), abstention recall, answered-when-answerable, gold evidence recall (gold arm), and the arm gap.
- Self-checks (`ai/tests/eval_data/test_scorers.py`): gold as prediction scores 1.0 on every share and 0 on both
  counts for all three DOC2FHIR sets, Block F and both bridge arms; empty output scores 0.0 everywhere. The two
  counts are 0 for empty output by definition (nothing was emitted), so they are read next to recall, never alone.
- `run_doc2fhir.py --set <set> --out ...`: sends items through a running gateway one at a time, resumable, and
  writes rows in the scorer's format with wall seconds per page.

## SHA-256 (`SHA256SUMS`)
```
9e4b3c4925d6f2b5c8a55dabc595589f37e7dd530df509c982322a78570a97a9  doc2fhir/dev/gold_fhir.jsonl
1f87ea3cb015dba00bdda2644ccf485f42cc4c469e1f50d8eb3629571a0486a8  doc2fhir/dev/gold_fields.jsonl
e5d428c2f55410328234361ca66674a6d44381328c5922fd1c18d20f69b75125  doc2fhir/dev/gold_text.jsonl
bab8d7abf63530a3ec68ee407680a7425432c7fed4e89bb37891e5b938b8592c  doc2fhir/dev/manifest.jsonl
b200cf485293357742f1d0d0c1a160737a8a4a92389be5386cffa75cfbd536a4  doc2fhir/test_generalisation/gold_fhir.jsonl
aa723ca079a268adb40468f1c4c09c58ac4cdce81e9f3d5865f143eb963464c3  doc2fhir/test_generalisation/gold_fields.jsonl
fdf77ac8a5d78965d34bbfdd79bbd6989ee9ae57a7f01becbd0fae0abbafd52c  doc2fhir/test_generalisation/gold_text.jsonl
a856cdf49d347f1a5ce76ffb464decfd7a45e55b9ae683b4736a2a7a04bcdd7a  doc2fhir/test_generalisation/manifest.jsonl
e69043ef5f2d5e25da0abc670b472e47c821712983c90cb83ced98b580dcf0b9  doc2fhir/test_primary/gold_fhir.jsonl
5040c226debb268913634f2873c50101cfc34014ad224252dfa8ee084fc9411e  doc2fhir/test_primary/gold_fields.jsonl
e988ce901f139438e6cc250cde03e98f6e3061ca706cc6f10994674099cf2b12  doc2fhir/test_primary/gold_text.jsonl
a03b2d307c20d7e56f9aa1fde9676fe90dcf89f3c244125310672c4c55fed734  doc2fhir/test_primary/manifest.jsonl
bbe69c09cd5de7b4df5d4db1f2c114de9c0ca062395867d37cd2567ffea96b02  maps/loinc.csv
473893d49beb01a5a8c639ad56b245a12e74c2a437a757ddca68eeb6feeeb774  maps/loinc_hand.csv
7cf0539cf1ee4c55dd380f6b94c71fad4f72f4840cb0f7ee7f536ccdbc36a11d  maps/ucum.csv
a03187e6a68ff77da4e5a6c12017e36f3b6ebea85cbb3f6cb7ad47ad29b1214a  rag/block_f/manifest.jsonl
78783114045d84f61053a865d57f53ce074806a04ecb9630d60ccad6a72e7074  rag/bridge/manifest.jsonl
```

## Clinical RAG metrics v2 (frozen 2026-12-14)

Frozen before any baseline or rag-v2 output exists. A change is a new version with its own hash and a dated reason.

| File | sha256 |
|---|---|
| `ai/docs/METRICS_v2.md` | `601df2d86d8fde8f42a9a430dca8c181b08a3947bb3d9c77fe3a70d8c0eb6da6` |
| `ai/eval-data/rag/fpqa_template_types.json` (61 FHIRPath-QA templates: answer type, precision, breakdown type) | `fb8635ebce1a0275710f9ebfceda83846404bf73a02132c5153c7e5a3a280693` |

Baseline code: tag `rag-baseline-freeze-2026-12-14` (`e355141`). Source of the confirmation pool: `mooshifrew/fhirpath-qa@3b995f15aac7c56c8e98ea23e87eb34195727ca8`, `output/fhirpath-qa-benchmark.jsonl` sha256 `b898060d74b641eb458d74da135eb4f259eeefe0c934df44def4e0e9a2400d2a` (MIT; answers derived from the ODbL MIMIC-IV FHIR demo).
Note: the 40-query timing sample of the reproduction check (seed 7; 23 of 40 reproduced exactly, 7 timed out at 60 s) had finished before this freeze and was reported to the author; the draw and verification rule in METRICS_v2.md section 2 was set by the author and does not use its result. The size-bucket cut points come from index record counts only.

### v2 extractor hand check (dev only, 2026-12-14)

`block-q-dev50.jsonl` (on the Studio: `~/cfi/results/eval-v1/`; not in git, FHIRPath-QA rows): 50 questions on dev patients, seed 20261214, round-robin over answer types, built by `ai/src/ai/eval/build_fpqa_items.py dev-handcheck`. sha256 `3d7fc74523ef7ca13a4dc885f9825bd55cb976c6c4d896eba84e57cb4eb9190f`.

**Extractor frozen (2026-12-15).** Labels by the project owner, blind to the extractor's verdicts (key opened only after labelling), on the baseline's 50 dev answers (`V2DEV__full`, MedGemma 2 26B-A4B, Kaggle 2x T4). The owner's labels: C 10, W 39, A 1.

| Round | Extractor | Mis-scored vs labels | Wilson 95% CI | Classes |
|---|---|---|---|---|
| 1 | `daf14e1` | 4 / 50 (8%) | [3.2%, 18.8%] | question echo (number x035, timestamp x037: recurring), time stated after its date (x025), yes placed outside the asked window (x031) |
| 2 | `905c377` | 1 / 50 (2%) | [0.4%, 10.5%] | x037 only: the right date, no time; the spec requires minute precision for this template, so the extractor scores it wrong and the label says right. The spec decides; not an extractor error |

Round 2 changed exactly the 3 targeted verdicts and no other. Gate (at most 5 of 50, no recurring class): **pass**. Frozen, never changed again:

| File | sha256 |
|---|---|
| `ai/src/ai/eval/exact_value.py` (commit `905c377`) | `60793b8f16cbe65342bf7f3db0af59434b48e72c20de927c9658c4c61e366f50` |
| `ai/eval-data/rag/fpqa_template_types.json` | `fb8635ebce1a0275710f9ebfceda83846404bf73a02132c5153c7e5a3a280693` |
| `fpqa_vocab.json` (Studio `~/cfi/phase0/out/`, not in git) | `ac7dff97cfbd1228c1c4d5238a08173e7eaf499533470de264b56325cab5b9d8` |
| the owner's labels (`labels.tsv`, local, not in git) | `4605e05a0dddc2fd99d36929eb3692481ecba5a3fa8e5b0e0a87d96a4ac1980b` |

No confirmation-set output existed at the time.

### METRICS v2.1 (2026-12-14)

`ai/docs/METRICS_v2.md` amended (section "Amendment v2.1": baseline-only extractor gate, then the extractor is frozen; baseline confirmation run before rag-v2 exists; evidence recall from A-large). New sha256 `b803056fdb055c6ac21e59daa86667e9edc774a3327000b60d07f6c96857c1ff` (v2 was `601df2d86d8fde8f42a9a430dca8c181b08a3947bb3d9c77fe3a70d8c0eb6da6`). No baseline or rag-v2 output existed at the time.

## FHIRPath-QA v2 confirmation set (frozen 2026-12-15, before any run on it)

| File (not in git; Studio `~/cfi/phase0/out/confirm_v1/`) | sha256 |
|---|---|
| `confirm.jsonl` (200 items, the confirmation set) | `1f0330ad2241ef2e6818f229fb6f3a7758071b1282d1ef14c69782d1d0c417e2` |
| `verification.jsonl` (457 verifications) | `52f4b41b1f4d3ae7e7d6f17bae7b3e99975d70c29bbbb30e205bd9cd277ed780` |
| `draw.jsonl` (the 200 first drawn) | `5bec86db20d606a53b076739e9c96df8e84671bc096d6f9c9deaa092958ea27f` |

Drawn and verified by `sample_confirmation.py` (METRICS v2 section 2), octofhir-fhirpath v0.4.24, no time cap,
type-pruned bundles. 457 items verified, 257 replaced (L 69, M 99, S 89) because the benchmark's gold did not
reproduce on our copy of the demo export; final buckets L 80, M 65, S 55; 0 short of target. The set is
therefore limited to questions whose gold reproduces on our export: a limitation to report with every number.
No item content or gold was looked at for design or tuning (one logged incident, DECISIONS R2-06: the queries
of 4 items were seen in a process listing on 2026-12-14; no gold, nothing changed).

## rag-v2 final version (frozen 2026-12-16, before any confirmation run of rag-v2)

Tag `rag-v2-freeze-2026-12-16` = commit `9a78b9e`. Final bundle (`git archive` of `ai/src/ai`, `ai/profiles`,
`ai/eval-data`, `ai/kaggle`, `ai/studio` at that commit) sha256 `8a01360dfa552359127817b7e72dcde3eeda7212e052dd01fb6ac49721ac1e8a`.
Correction, same day, before any confirmation run: the bundle first written here (`18c136e3600c9782`, used for the last dev
run) lacked `ai/profiles`, which pins the search models. The agent code is byte-identical, and that run made no search calls. Config `agent_v2.yaml`, default `AGENT_V2_MAX_CORRECTIONS` 2. The confirmation set, D2 and Block F are
each run once on this version. No code changes after it, except a logged crash fix.

`ai/docs/METRICS_v2.md` amended 2026-12-16 (section "Amendment v2.2": search metrics, gold-size groups, gold audit), before the
held-out search test. New sha256 `46ff555c819f47bb217a3029cf20132da0bb44c14acc11b1ff432b9251ed133f`.
