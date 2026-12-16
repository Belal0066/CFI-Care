# RAG design decisions, with the measurement behind each

We keep or drop a component on a measured comparison, and report what did not work. Every number here is from
**development** patients, used to make choices. Held-out results are reported separately and are not in this file.

## 1. No cross-encoder reranker (2026-12-16)

Planned hybrid search (record type, date range, concept and first/last order taken from the question) against the same
search with a reranker added. Same 150 dev questions (FHIR-AgentBench, the first 150 in load order, fixed before any
result was read).

| | Recall@5 | All gold records in top 5 | Median s/question |
|---|---|---|---|
| Baseline hybrid search | 0.431 | 0.393 | about 0.5 |
| **Planned search, no reranker (shipped)** | **0.559** | **0.540** | not measured in this run |
| Planned search + MiniLM | 0.454 | 0.433 | 15.5 |
| Planned search + bge | 0.460 | 0.433 | 49.2 |

- Recall@5 lost by adding a reranker: MiniLM 0.105 (95% bootstrap CI 0.056 to 0.159), bge 0.099 (0.048 to 0.153).
- All gold records in the top 5: 17 questions better without the reranker and 1 worse, for each model (exact McNemar p = 0.00014).
- Likely reason (hypothesis, not tested): the questions turn on date, record type and order. A cross-encoder scores
  wording, and near-identical records look the same to it.
- Limits: two rerankers, one dataset, dev questions. Times come from a busy 4-core CPU and are not production latency.

## 2. The model references evidence, code writes the answer (2026-12-15)

The model returns a typed reference (tool call, rows, field). Code checks it and renders the value. On 50 dev questions,
against the previous version (which also lacked computed time windows and the route filter, changed in the same step):

| | Correct | Answered but wrong | Abstained |
|---|---|---|---|
| Free-text answer (87e2c28) | 18/50 | 27 | 5 |
| Typed answer (57ba397) | 24/50 | 16 | 10 |

Rerunning identical code changes about 1 to 3 answers in 50, so smaller differences are noise.

## 3. Dev questions filtered by re-running the gold query (2026-12-16)

FHIRPath-QA's published answers come from a different export of the MIMIC-IV FHIR demo. We re-ran the gold query of 100
dev questions on our files (same checksums as PhysioNet 2.1.0) with the benchmark's engine. **75 of 100 reproduce the
published answer.** Of the other 25, 23 give a different or empty result and 2 fail in the engine.

The rule uses only the gold query, never our system's answer. It drops 18 questions we got wrong and 7 we got right.
The 200-question confirmation set was drawn with the same rule before any system ran on it.

| Frozen bd151e4 on dev | All 100 | The 75 that reproduce |
|---|---|---|
| rag-v2 | 68 | 61 (81%) |
| Baseline | 25 | 22 (29%) |

These questions were used for development, so neither column is a generalization claim.

## 4. How accuracy moved, and what moved it (2026-12-14 to 2026-12-16)

Development questions whose published answer reproduces on our data (75; rule in section 3). Same model throughout
(MedGemma 2 26B-A4B, Q6_K, temperature 0): the gains come from the system around the model, not a bigger model.

| Version | Correct | 95% CI | What changed |
|---|---|---|---|
| Baseline (`e355141`) | 22/75 (29%) | 20 to 40 | Hybrid search, then the model writes the answer |
| rag-v2 (`bd151e4`) | 61/75 (81%) | 71 to 89 | Agent with typed tools over an event table, computed time windows, typed answer, checks in code |
| First fixes (`2ff5f7d`) | 65/75 (87%) | 77 to 93 | Exact product codes, "found under another kind" hints, all organisms of a test, lists scoped to the named item |
| **Second fixes (`9a78b9e`, frozen)** | **71/75 (95%)** | 87 to 98 | Record kinds given as concepts, partial specimen names, name and specimen questions need their own field |

How to read it:

- **29% to 81% is the solid step.** It also held on 50 dev questions opened only after `bd151e4` was frozen:
  16/50 to 33/50 (exact McNemar 19:2, p = 0.0002). On the 37 of those 50 that reproduce: 13/37 (35%) to 30/37 (81%).
  The filter was applied after that run, but it looks only at the gold query.
- **The first fixes alone were not proven** (8 fixed, 4 broken, p = 0.39; reruns alone move 1 to 3 answers in 50). The second
  round fixed 6 and broke none. Both rounds together: 11 fixed, 1 broken, p = 0.006, on questions we were tuning on.
- On all 100 dev questions, including the 25 whose published answer does not reproduce: 25, 68, 72, 78.
- The fixes were written by reading failures on these same questions, so the last two rows are optimistic by design.
  Expect the confirmation score to be lower than 95%.
- **The number to quote: 158/200 (79.0%) against 77/200 (38.5%)** on the 200-question confirmation set, run once after the final
  freeze ([report](RAG_EVAL_REPORT_2026-12-16.md)). This is the frozen automatic score. Reading all 400 answers afterwards (not blind)
  showed it was too hard on the baseline: about 44% to 79.5% is the fairer pair (report, section 8). The drop from 95% on dev to 79% on unseen questions is the cost of tuning on
  the same 100 questions, and the reason a sealed set was kept.

How each gain was found: take every wrong answer, trace it to the tool call that went wrong, fix the cause for all
questions of that kind, add a test that fails without the fix, rerun all 100, and report what broke as well as what was fixed.

### The 10 misses left after the first fixes, and what the second round did

| Cause | Questions | Status |
|---|---|---|
| The model passed a record kind as if it were a clinical concept ("med_admin"), so the search found nothing | 3 | 2 recovered; 1 still abstains |
| Specimen named in part ("swab"), or a specimen or organism question answered from the wrong field or record kind | 4 | all 4 recovered |
| The question and its published answer use a different convention from ours (26 prescriptions counted as 19; ordered dose or given dose; what counts as a microbiology "result") | 3 | left alone: matching them would fit the benchmark, not improve the system |

## 5. Search is measured apart from answers (2026-12-16)

They measure different things. In both 100-question dev runs after the first fixes, the agent made 0 calls to hybrid search:
every answer came from typed lookups on the event table. So the answer scores in section 4 say nothing about search quality,
and the search scores below explain none of the accuracy gain. Hybrid search is there for questions a lookup cannot serve.
In the final test it was called on 10 of 200 questions, and on 26 of 27 false-premise ones, to look for an item before saying
the record lacks it. Its separate effect on answers is UNMEASURED.

The 150 dev questions of section 1, same saved rankings, more metrics (definitions: METRICS_v2.md, amendment v2.2):

| Metric | Baseline | **Planned** | + MiniLM | + bge | Best possible |
|---|---|---|---|---|---|
| Recall@5 | 0.431 | **0.559** | 0.454 | 0.460 | 0.848 |
| Recall@20 | 0.564 | **0.692** | 0.609 | 0.630 | 0.904 |
| MRR@10 | 0.383 | **0.597** | 0.507 | 0.516 | 1.000 |
| nDCG@10 | 0.405 | **0.602** | 0.518 | 0.525 | 1.000 |
| Success@5 (all gold records) | 0.393 | **0.540** | 0.433 | 0.433 | 0.807 |
| Success@20 (all gold records) | 0.520 | **0.640** | 0.567 | 0.567 | 0.853 |
| R-Precision (128 questions with up to 20 gold records) | 0.243 | **0.507** | 0.434 | 0.413 | 1.000 |
| Precision@20 | 0.095 | 0.134 | 0.131 | **0.143** | 0.224 |

- The reranker decision holds on seven of eight metrics: the 95% interval of the loss excludes 0 for both models. On
  Precision@20 neither differs from planned search (bge +0.009, interval -0.007 to 0.025).
- Success by number of gold records (baseline to planned): 1 record (n = 92) @5 0.587 to 0.750, @20 0.717 to 0.848;
  2 to 5 (n = 29) @5 0.172 to 0.414, @20 0.379 to 0.552; 6 to 20 (n = 7) @20 0.143 to 0.286; 21+ (n = 22) 0, as it must be.
- Planned search does not help yes/no existence questions (n = 30): recall@5 0.362 to 0.313.

**Held-out: 143 questions from test patients, run once on 2026-12-16 after the freeze** (search code identical to the tag)

| Metric | Baseline | Planned | Difference (95% CI) | Best possible |
|---|---|---|---|---|
| Recall@5 | 0.418 | **0.584** | +0.166 (0.092 to 0.240) | 0.890 |
| Recall@20 | 0.581 | **0.729** | +0.148 (0.077 to 0.218) | 0.932 |
| MRR@10 | 0.342 | **0.525** | +0.183 (0.114 to 0.252) | 1.000 |
| nDCG@10 | 0.390 | **0.562** | +0.172 (0.107 to 0.236) | 1.000 |
| Success@5 (all gold records) | 0.371 | **0.545** | +0.175 (0.098 to 0.252) | 0.860 |
| Success@20 (all gold records) | 0.510 | **0.685** | +0.175 (0.098 to 0.252) | 0.909 |
| R-Precision | 0.240 | **0.398** | +0.158 (0.082 to 0.236) | 1.000 |
| Precision@20 | 0.097 | **0.119** | +0.022 (0.010 to 0.039) | 0.174 |

| Gold records | n | Recall@5 | Recall@20 | Success@5 | Success@20 |
|---|---|---|---|---|---|
| 1 | 92 | 0.522 to 0.674 | 0.652 to 0.804 | 0.522 to 0.674 | 0.652 to 0.804 |
| 2 to 5 | 31 | 0.320 to 0.637 | 0.578 to 0.759 | 0.161 to 0.516 | 0.387 to 0.677 |
| 6 to 20 | 7 | 0.192 to 0.165 | 0.444 to 0.617 | 0 (cannot be higher) | 0.143 to 0.429 |
| 21+ | 13 | 0.034 to 0.043 | 0.154 to 0.179 | 0 (cannot be higher) | 0 (cannot be higher) |

- By question type, recall@5: first/last/highest/lowest (n = 77) 0.394 to 0.630; complete evidence (n = 44) 0.479 to 0.596;
  yes/no existence (n = 22) 0.377 to 0.397, so planning does little there.
- Still weak in absolute terms: for almost a third of the questions some gold record is missing from the top 20.
- The baseline had been run on these questions once before, in the v1 study; planned search had not.
