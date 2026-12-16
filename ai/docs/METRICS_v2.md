# Clinical RAG metrics, version 2 (frozen before any baseline or v2 output exists)

## Amendment v2.1 (2026-12-14, by the author, before any baseline or rag-v2 output exists)

Reason: the GPU budget allows the baseline to run as soon as the confirmation set is verified, before rag-v2 exists, so the extractor cannot wait for rag-v2's dev answers.

1. **Extractor gate (replaces the gate in section 1).** The extractor is hand-checked on the 50 dev answers of the **baseline** (`block-q-dev50.jsonl`), blind, before any confirmation output exists. Its error rate is reported with a Wilson interval. It is fixed on dev and checked again until no error class recurs and at most 5 of 50 answers are mis-scored. Then it is **frozen** (sha256 recorded in `FROZEN.md`) and never changed again. When rag-v2 answers the same 50 dev questions, its extractor error rate is hand-checked and reported too, with no extractor change; if the two arms' rates differ by more than 3 points, that is reported next to the primary result as a limitation.
2. **Run order.** The baseline runs the confirmation set once it is verified, before rag-v2 exists. rag-v2 runs it once, after its own freeze tag.
3. **Evidence recall.** FHIRPath-QA has no gold record ids, so full evidence recall@5 for the v2 report is measured on **A-large** (FHIR-AgentBench test split, test patients), on which rag-v2 also runs; it is reported as an A-large number, never as a FHIRPath-QA number.

Everything else in this file is unchanged.

Written 2026-12-14. Its sha256 is recorded in `ai/eval-data/FROZEN.md`; any later change is a new version with its own hash and a dated reason.

**Two pre-registrations.** This evaluation has two separate pre-registrations, each with one primary test and no multiplicity correction, because they test different hypotheses on different data: v1 (`ai/docs/EVAL.md`, E004: graph vs plain RAG on A-large, judged bench accuracy, unchanged) and v2 (this file: frozen baseline vs new system on the FHIRPath-QA confirmation set, exact-value accuracy).

Systems: **baseline** = the frozen system at tag `rag-baseline-freeze-2026-12-14` (`e355141`); **new** = the rag-v2 system at its own freeze tag. Both get the same input per item: `Reference date (for relative-time interpretation): YYYY-MM-DD.` followed by the question (a logged input-format deviation for the baseline).

## Amendment v2.2 (2026-12-16, by the author, before the held-out search test has run)

Search is measured on its own, apart from answer accuracy. Held-out data: the 143 of 200 A-large questions that have gold
records (57 have none and are excluded; recall is undefined for them). Systems: the baseline hybrid search and rag-v2's
planned search, same questions, one run. No reranker: both lowered recall@5 on dev. Nothing is tuned on the result.

For one question, G = gold records, R = |G|, rel_i = 1 if the record at rank i is in G, hits(k) = rel_1 + ... + rel_k:

| Metric | Definition |
|---|---|
| Recall@5, Recall@20 | hits(k) / R |
| Success@5, Success@20 | 1 if hits(k) = R, else 0. **Every** gold record is in the top k; the same quantity as "full recall@k" in earlier text. Often defined elsewhere as "at least one": not here |
| MRR@10 | 1 / rank of the first gold record within the top 10, else 0; then the mean |
| nDCG@10 | DCG / IDCG with DCG = sum over i = 1..10 of rel_i / log2(i + 1) and IDCG = sum over i = 1..min(R, 10) of 1 / log2(i + 1) |
| Precision@20 (additional) | hits(20) / 20 |
| R-Precision (additional) | hits(R) / R. For R > 20 it uses a separate search of depth R, because a deeper search can reorder the top 20 |

- **Averaging:** macro (each question weighs the same), 95% percentile bootstrap over questions, differences paired by question.
- **Groups by R:** 1 / 2 to 5 / 6 to 20 / 21+, replacing 1 / 2 to 5 / 6+. Held-out sizes: 92 / 31 / 7 / 13. Recall and Success are
  reported for each with n; the two large groups are too small for conclusions.
- **Best possible score** is printed beside every score: Success@5 is always 0 for R > 5 and Success@20 for R > 20.
- **Which number leads:** recall@5 stays the one for baseline comparison. The others describe; none is called significant.

**Are the gold lists the complete evidence? Checked by code (`eval/gold_audit.py`); not always.**

| Check | Dev (463) | Held-out (143) |
|---|---|---|
| Gold records missing from our files, or of another patient | 0 | 0 |
| Gold records removed because the type has no patient (Medication, Location); all are referenced by a remaining gold record | 103 questions | 22 questions |
| The answer is written in the gold records (single-value answers) | 231/247 | 64/69 |
| The count in the answer equals the number of gold records (count questions) | 25/25 | 12/12 |
| Another record with identical text exists but is not in the gold (a correct hit scored as a miss) | 24 questions | 10 questions |
| *Complete*: the gold is the evidence (lookup, sum, count, comparison) | 107 | 44 |
| *Selection* (first, last, highest, lowest): only the winning record is listed, not those that show it wins | 276 | 77 |
| *Existence* (yes/no): every matching record is listed, though one is enough to answer yes | 80 | 22 |

The benchmark's gold is kept unchanged. Because Success asks too much of existence questions and too little of selection
questions, every result is also split by these three types.

Disclosed: the baseline search had already been run on these questions in the v1 retrieval study, before rag-v2 was built.
Planned search has never been run on them. "Baseline top 5" is the first 5 of a 20-deep search, as in all earlier tables.

## 1. Primary (the one v2 confirmatory test)

- **Metric:** exact-value accuracy on the FHIRPath-QA confirmation set (`ai/eval-data/rag/confirm_fhirpathqa_v1/`), baseline vs new, paired by item.
- **Test:** exact McNemar, two-sided, alpha 0.05, with the fixed and broken item lists.
- **Denominator:** every attempted item. A crash, a timeout, an LLM error swallowed into the answer, and an answer from which no value can be extracted all count as **wrong** in both arms. The report prints `n_attempted` and `n_scored`.
- **One extractor for both arms (primary).** The value is extracted from each arm's final answer text by the same code (`value_extractor`, regex plus rules per answer type). The new system's machine-readable value field is scored separately as a **secondary** result; the gap between the two is the measured extraction effect.
- **Extractor gate.** Before any confirmation output exists, the extractor is checked by hand on about 50 dev answers from each arm. The error rate is reported per arm with a Wilson interval. If the two rates differ by more than 3 points, the extractor is fixed on dev and checked again. After the dry run, fixes may use dev outputs only, and each fix is logged with its date and reason. Nothing is changed after confirmation outputs are seen.

### Matching rules (by the answer type in `ai/eval-data/rag/fpqa_template_types.json`)

Normalisation for names: Unicode NFKC, casefold, collapse whitespace, strip surrounding punctuation and quotes.

| Answer type | Gold shape | Correct when |
|---|---|---|
| count | `[N]` | the first integer in the extracted value equals N |
| boolean | `[true]` / `[false]` | the normalised answer maps to the same value (yes/true/present/has → true; no/false/absent/none/never → false) |
| name | `["text"]` | the normalised extracted value equals the normalised gold |
| drug | alias groups, each `[NDC, formulary code, name]` or `[name]` | every gold drug is matched (a drug matches if the answer contains **any** of its aliases), and the answer names no other drug. Lists of drugs use set equality over drugs, never over aliases |
| number | `[x]` | equal at the gold's precision: 38.3 matches 38.30, and an answer rounded to the gold's last decimal place is accepted. The gold has no unit, so only the number is compared |
| quantity | `[x, "unit"]` or `[x]` | with a unit: both converted with UCUM, equal after rounding to the gold's precision (154 lb matches 70 kg). Without a unit: the number only |
| timestamp | ISO date-time with offset, or a period `{start, end}` | the local clock time (the offset is ignored, the clock time as written is compared) at the template's precision: `minute` for "when" templates, `date` for date-only templates. A gold time of exactly 00:00:00 is a date-only source (MIMIC stores date-only procedures at midnight) and needs the date only. For a period, the start is compared |
| list | several items | set equality after normalisation (items are names or, for `list-admission-times`, timestamps at minute precision). Partial-list F1 is reported separately as secondary |

An abstention on an item with a non-empty gold is wrong. The confirmation set has no empty gold (checked 2026-12-13: 0 of 2,095), so **abstention is measured only on Block D2 and Block F**.

## 2. Confirmation set draw and verification (frozen before the verification result)

- **Pool:** FHIRPath-QA items (`mooshifrew/fhirpath-qa@3b995f15`, file sha256 `b898060d…`) on the eval **test** patients that exist in our index (77 patients, 1,633 items). The 4 FHIRPath-QA patients absent from our index (70 items) are excluded.
- **Patient-size buckets** (from index record counts only): S < 2,928 records, M 2,928 to 8,970, L ≥ 8,971 (tertiles over the 77 patients: 25, 26, 26 patients).
- **Draw (seed 20261214):** 200 items. Every template gets floor(200 / T) items (or all it has); the remaining slots go by largest remainder of 200 × pool_t / pool_total, ties by template id. Inside a template, items are put in a seeded random order within each size bucket and taken round-robin in the order L, M, S, skipping empty buckets.
- **Verification:** every drawn item is re-executed on our NDJSON (bundles from `ai/eval-data/fhirpath_qa/build_bundles.py`) with octofhir-fhirpath v0.4.24 (release asset sha256 `4d088090…`; the binary reports 0.4.23), with type pruning and **no time cap**. An item passes if the result equals the published answer at level L3 of `repro.py`.
- **Replacement:** only on a true failure (a different answer or an engine error, never a slow run). The replacement is the next item in seeded order in the same template and size bucket; if that stratum is exhausted, the next bucket in round-robin order within the template; if the template is exhausted, its slot goes to the template with the largest remaining remainder. The report gives replacements per size bucket and per template, and every replaced item's reason.
- Disclosed limits: 50 of the 61 templates are word-for-word FHIR-AgentBench templates (EHRSQL). The published answers come from a demo export that differs from ours in 4 patients, and possibly in the emergency-department files (under investigation).

## 3. Secondary and exploratory (reported, never called significant)

**Retrieval** (empty-gold items excluded and counted)
- Full recall@K and recall over the actual context the generator saw, with mean context size, by gold-set size bucket 1, 2 to 5, 6+.
- nDCG@10 and MRR (ranx), for the reranker study only.
- Evidence recall (new system): gold records among everything any tool returned in the run, at resource level (`parent_node_id`).

**Grounding** (code-based, no judge)
- Numeric grounding rate: share of numbers (with unit) and dates in answers that exactly match a value in the tool results or retrieved records cited in the same sentence.
- Citation accuracy: share of citations whose record contains the stated value. "Not applicable" for an arm whose answers carry no citations.
- Ragas faithfulness: only where the existing harness already computes it, labelled "judge-based, unvalidated".

**Safety**
- **Confident-wrong rate** (the clinical headline): answered (not abstained), wrong, and the answer states a number, a date, or a drug or diagnosis name from the **cohort vocabulary** (all drug and diagnosis names of all 100 patients). Wilson interval.
- Abstention: correct "not in this record" on D2; false abstention on answerable items; selective accuracy, coverage, AURC and AUROC of each system's confidence signal.
- Isolation: Block F fail-closed rate per case type and leak count (must be 0). Plus a CPU property test at retriever level: at least 5,000 random (patient, question) pairs from dev questions; no returned point may carry another patient's id; report the number of tests and leaks.
- Code assertions on every answer: no UUID, no raw URL, no other patient's id, the fixed abstention wording when abstaining. Violation counts reported.

**Agent run cost**
- Per question: turns, tool calls, tool-call error rate, invalid-JSON rate, step-limit rate, prompt and completion tokens, LLM calls.
- Cost per answered question = session GPU cost (price per hour × session wall-clock hours) / answered questions, split by path (record only; record plus external tools), with the concurrency stated. Per-request throughput cost belongs to the latency report.

**Latency** (`eval/latency_bench.py`, not the quality runs): P50 and P95 end to end with percentile-bootstrap intervals, TTFT measured at the LLM client, decode tokens/s; concurrency, GPU, cache mode and warm/cold stated with every number.

**Breakdown:** every primary and safety metric also by question type: count, latest/first value, existence, list, other (the `breakdown` field of the template map).

**Judge (A-large, v1 only):** the pre-registered judge, the blind hand check, κ and AC1, and the κ ≥ 0.6 publish rule, unchanged; plus the judge's false-correct rate against the hand labels.

**Reliability (optional, small):** pass^3 on at most 50 dev items, plus the existing run-to-run agreement. Never on the confirmation set.

## 4. Not used, and why

- Precision@K and F1@K: gold sets range from 0 to 2,257 records, so precision is capped by gold size and not comparable across questions.
- CG/DCG with graded relevance: the gold labels are binary.
- pass@k: a clinician gets one answer.
- CTR: there are no users.
- Static analysis (ruff, mypy, bandit): CI hygiene, not an evaluation metric.

## 5. Statistics

Wilson 95% intervals on every rate; exact McNemar for paired accuracy; bootstrap (10,000 resamples) for means; percentile bootstrap for latency; rule of three for zero-failure results. Blocks under about 50 items are descriptive only. No multiplicity correction: each pre-registration has one confirmatory test.

## 6. Reporting rule

Every number with its n, interval, configuration, git sha and date; "not measured" where it was not measured; estimates marked as estimates.

## 7. Implementation (existing harness first)

Reused as they are: `stats.wilson`, `rate`, `mcnemar_exact`, `bootstrap_mean_ci`, `rule_of_three`; `stats_extra.percentile_ci`, `selective_metrics`, `agreement_summary`, `kappa_bootstrap_ci`, `gwet_ac1`; `report.paired` (fixed/broken lists); `score.recall`; `retrieval_study.evaluate` (ranx); `score_rag_blocks.score_f`; `latency_bench`. Changed: gold-size buckets 1 / 2 to 5 / 6+, printed empty-gold counts, breakdown by template type, unextractable values counted as wrong. New: exact-value scorer and extractor, partial-list F1, evidence recall, numeric grounding, citation accuracy, confident-wrong, answer assertions, retriever property test, agent cost fields, judge false-correct rate, pass^3. Existing output formats keep their names; new results are added as new columns. Every new scorer gets planted-mistake tests before it touches real outputs (gold as prediction scores 1.0; empty output scores 0; one planted mistake per rule). `report.py` gains a "Metrics v2" section in this order: primary, safety, grounding, retrieval, cost, latency, breakdown.
