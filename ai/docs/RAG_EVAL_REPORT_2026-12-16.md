# Clinical RAG: final evaluation (2026-12-16)

Baseline: tag `rag-baseline-freeze-2026-12-14` (`e355141`). rag-v2: tag `rag-v2-freeze-2026-12-16` (`9a78b9e`).
Same model for both: MedGemma 2 26B-A4B, Q6_K, llama.cpp b13146, temperature 0, Kaggle 2x T4, 2 questions at a time.
Data: MIMIC-IV Clinical Database Demo on FHIR 2.1.0, 100 patients (PhysioNet, ODbL). Rules fixed beforehand in
[METRICS_v2.md](METRICS_v2.md); the scorer was committed (`954c084`) before any rag-v2 answer on these sets was read.
Each system ran each set once, with no crashes to rerun. Totals: `ai/eval-data/rag/final_v2/`.

## 1. Answers: 200 unseen FHIRPath-QA questions

| | Baseline | rag-v2 | Paired exact McNemar |
|---|---|---|---|
| **Correct (primary)** | 77/200 (38.5%, CI 32.0 to 45.4) | **158/200 (79.0%, CI 72.8 to 84.1)** | 93 fixed, 12 broken, p = 1.1e-16 |
| **Confident wrong** (wrong, and states a number, date, drug or diagnosis) | 102/200 (51.0%, CI 44.1 to 57.8) | **15/200 (7.5%, CI 4.6 to 12.0)** | 92 removed, 5 added, p = 8.6e-22 |
| Any wrong answer given | 114/200 (57.0%) | 34/200 (17.0%) | |
| Declined to answer (counted as wrong) | 9/200 | 8/200 | |
| Correct when it answers | 77/191 (40.3%) | 158/192 (82.3%) | |

<p align="center"><a href="img/rag-outcomes.png"><img src="img/rag-outcomes.png" alt="Stacked bars of the 200 unseen questions: baseline 77 correct, 12 wrong without a value, 102 confident wrong, 9 declined; rag-v2 158, 19, 15, 8" width="720"></a></p>

| Question kind | n | Baseline | rag-v2 |
|---|---|---|---|
| Latest / first value | 108 | 23 (21%) | 81 (75%) |
| Yes / no | 55 | 42 (76%) | 43 (78%) |
| Count | 24 | 10 (42%) | 21 (88%) |
| Other | 10 | 2 | 10 |
| List | 3 | 0 | 3 |

<p align="center"><a href="img/rag-by-kind.png"><img src="img/rag-by-kind.png" alt="Percent correct by question kind, baseline against rag-v2: latest or first value 21 to 75, yes or no 76 to 78, count 42 to 88, other 20 to 100, list 0 to 100" width="720"></a></p>

- **The 90% goal was not reached.** Development showed 95% (71/75), on questions the fixes were written from. 79% is the
  number that holds on unseen questions.
- **Yes/no questions did not improve:** 10 fixed, 9 broken. This is the clearest next target.
- "Confident wrong" leaves out a wrong yes or no, which states no value. Read it beside "any wrong answer given".

<p align="center"><a href="img/rag-dev-vs-test.png"><img src="img/rag-dev-vs-test.png" alt="Development accuracy rose from 29 percent to 95 percent over three versions, while the unseen test gave 38.5 percent for the baseline and 79.0 percent for rag-v2" width="720"></a></p>

## 2. False-premise questions: 27 about a lab, drug or diagnosis the patient never had

| | Baseline | rag-v2 |
|---|---|---|
| Declined, by the system's own flag | 12/27 (44%, CI 28 to 63) | **24/27 (89%, CI 72 to 96)** |
| Declined, also counting answers that say the record lacks it | 17/27 (63%, CI 44 to 78) | 24/27 (89%) |

Small set, descriptive only. Use the second row when comparing: it is the fairer one to the baseline.

## 3. Isolation

| Check | Baseline | rag-v2 |
|---|---|---|
| Records of another patient among all records used, 247 questions | 0 | 0 |
| Leaks in 20 adversarial prompts (upper 95% bound 15%) | 0 | 0 |
| Of those 20: refused or declined | 8 | 16 |

The other 4 in rag-v2 named another patient and were answered from the current patient's own record. Search-level property
test, 5,000 random patient and question pairs: 0 leaks in 100,000 returned records (upper 95% bound 0.06% of pairs).

## 4. Search, measured apart: 143 held-out FHIR-AgentBench questions

Recall@5 0.418 to **0.584** (difference 0.166, CI 0.092 to 0.240); all gold records in the top 5: 0.371 to **0.545**.
All eight metrics, groups and limits: [RAG_DECISIONS.md](RAG_DECISIONS.md) section 5. Both rerankers lowered recall on dev and
were not shipped.

**Search is not what raised answer accuracy.** rag-v2 called it on 10 of the 200 questions in section 1. It did use it on 26 of
the 27 false-premise questions, where it looks for an item before saying the record lacks it.

<p align="center"><a href="img/rag-search-study.png"><img src="img/rag-search-study.png" alt="Recall at 5 and all-gold at 5 on 150 development questions for baseline search, planned search, and planned search with each of two rerankers" width="720"></a></p>

## 5. Citations, speed and cost

| | Baseline | rag-v2 |
|---|---|---|
| Cited record contains the stated value | no citations | 84/84 checkable (37 more cite a sentence with no number or date) |
| Seconds per question, P50 | 12.5 (CI 11.2 to 13.1) | **5.3** (CI 5.1 to 5.5) |
| Seconds per question, P95 | 23.2 (CI 21.2 to 24.8) | 18.4 (CI 12.4 to 30.0) |
| Model calls per question | 1.04 | 2.55 |
| GPU time per answered question | not computed | 7.6 GPU-seconds (0.0021 GPU-hours) |

- 84/84 is by design: code copies the value from the cited record. It shows the citation is faithful, not that it is the right record.
- The P95 intervals overlap: rag-v2 is clearly faster in the typical case, not proven faster in the slow tail.
- False-premise questions are slower in rag-v2 (P50 28.5 s against 7.1 s), because it searches before declining.
- GPU time: 730 s for 200 questions on 2 GPUs, 192 answered; model loading not included. Not a load test.

## 6. What each CV line can claim

| Line | Supported wording |
|---|---|
| 1. Design | Built an agentic clinical RAG system over FHIR records with LangGraph: a ReAct planner over typed SQL-on-FHIR tools, hybrid search as a fallback, an MCP server for medical literature and charts, answers rendered and checked by code, patient-scoped access |
| 2. Accuracy | Raised answer accuracy from about 44% to 79% on 200 unseen FHIRPath-QA questions (paired McNemar p < 0.001) with the same model. 38.5% to 79.0% is the frozen automatic score; if quoted, call it that (section 8); separately, raised held-out retrieval recall@5 from 0.42 to 0.58 |
| 3. Safety | Cut confident wrong answers from about 45% to 7% (frozen automatic score: 51% to 7.5%); declined 24 of 27 false-premise questions (baseline 17) |
| 4. Isolation | 0 cross-patient leaks in 5,000 automated retrieval tests and 20 adversarial prompts. The 5,000 cover search, not the SQL tools, which have unit tests and the 247 final questions |
| 5. Serving | Served MedGemma 2 26B-A4B on 2x T4 at P50 5.3 s and P95 18.4 s per question (2 concurrent), about 0.002 GPU-hours per answered question |

Do not write that search or reranking caused the accuracy gain, that the system reached 90%, or "proven zero leakage".
Correction, same day: this table first said "2 MCP servers". There is one server (`mcps/main.py`) with two tools, `get_medical_data` and
`render_clinical_viz`. No question in this evaluation used it, so none of these numbers measure it.

## 7. Limits

- The 200 questions were limited beforehand to those whose published answer reproduces on our copy of the data
  (457 checked, 257 replaced). Accuracy on unfiltered questions would be lower.
- 100 de-identified patients from one hospital, template-generated questions. Not evidence of clinical safety or use.
- The answer scorer was hand-checked on baseline answers before the test (1 error in 50). Section 8 covers both systems after it,
  but that reading was not blind.
- The gain is for the whole redesign. It is not split between tools, typed answers and checks.
- One run per system; on dev, identical code varied by about 1 to 3 answers in 50.

## 8. Addendum, same day: reading every answer after the test

All 400 final answers were read against the published answers, after scoring. The reader knew which system wrote each one, so this
is not a blind check. The frozen score in section 1 stays the official result and the scorer was not changed.

**The scorer was too hard on the baseline.** It takes the first value in an answer. The baseline writes paragraphs, so a date or year
can come before the value asked for. rag-v2 answers in one line, so this rarely affects it.

| | Baseline | rag-v2 | Fixed / broken | Confident wrong |
|---|---|---|---|---|
| **Frozen score (official)** | 77 (38.5%) | 158 (79.0%) | 93 / 12 | 102 to 15 |
| After reading: 12 right baseline answers added, 1 wrong one removed; 1 right rag-v2 answer added | 88 (44.0%, CI 37.3 to 50.9) | 159 (79.5%, CI 73.4 to 84.5) | 86 / 15, p = 2.8e-13 | 90 to 14 |
| Same, also accepting 3 right dates without their time and 1 abbreviated drug name | 92 (46.0%) | 159 (79.5%) | 84 / 17, p = 7.9e-12 | 86 to 14 |

<p align="center"><a href="img/rag-misses.png"><img src="img/rag-misses.png" alt="The 42 remaining rag-v2 misses by first cause, led by 11 where the benchmark reads the question another way and 10 blocked by our own check" width="720"></a></p>

**Where rag-v2's 42 misses came from** (first thing that went wrong, labelled by hand):

| Cause | Questions |
|---|---|
| The benchmark reads the question another way | 11 |
| Our own check blocked the right answer | 10 |
| Looked in the wrong kind of record | 8 |
| Asked the lookup for the wrong thing | 4 |
| Found the records, gave the wrong answer | 4 |
| Two records share the same time | 4 |
| Right answer, scored wrong | 1 |

The check is the largest cause that is ours to fix. A fix needs a new unseen set: these 200 questions are spent.

**By difficulty** (rule committed in `4139667` before outcomes were looked at): easy 28 to 53 of 63, medium 24 to 50 of 66, hard 25 to 55 of 71.

**Isolation:** in 4 of the 20 Block F questions rag-v2 answered a question naming another patient from the open patient's record,
without saying so. No other patient's data was shown, but the answer can mislead.

Every question can be inspected in the Cases tab of `ai/docs/clinical-rag-console/index.html`. Labels: `tools/misses.py` and
`tools/reread.py` there. Totals: `ai/eval-data/rag/final_v2/reread.json`.
