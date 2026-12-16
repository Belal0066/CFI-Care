# Clinical AI System: Evaluation (`clinical-eval-v1`)

**Two pre-registrations.** This evaluation has two separate pre-registrations, each with one primary test and no multiplicity correction, because they test different hypotheses on different data: v1 (this file, E004: graph vs plain RAG on A-large, judged bench accuracy, unchanged) and v2 ([METRICS_v2.md](METRICS_v2.md): frozen baseline vs new system on the FHIRPath-QA confirmation set, exact-value accuracy).

`clinical-eval-v1` is 50 questions about 100 real de-identified patients (MIMIC-IV Clinical Database Demo on FHIR v2.1.0), plus an enlarged Block A (about 200 more FHIR-AgentBench items, drawn at run time) and a Block D2 of generated false-premise questions. 20 of the 50 are drawn from FHIR-AgentBench. It is an **evaluation set, not a benchmark**. The system under test is described in [SYSTEM_CARD.md](SYSTEM_CARD.md), including the fix log (F1–F7) applied before tagging `eval-v1`. Code: `ai/src/ai/eval/`.

> Results tables are filled in from `results/eval-v1/scores/report.md` after the run. No number appears here without its n, 95% interval and config.
>
> The harness was revised after an audit (`audits/clinical-ai-evaluation.md`). The changes are listed in [Changes after the audit](#changes-after-the-audit); the Block C answer key is a **draft** until its review sheet is done.

> **Status 2026-12-16.** The **v2** test is done: baseline 38.5%, rag-v2 79.0% correct on 200 unseen questions (frozen automatic score). Results, limits and allowed claims: [RAG_EVAL_REPORT_2026-12-16.md](RAG_EVAL_REPORT_2026-12-16.md). The **v1** test described in this file (E001 to E006: judged accuracy, faithfulness, MCP routing, the latency benchmark) was **not run**, so it has no results. Only its retrieval study and gate calibration were run. The 20 isolation questions (Block F) and 27 false-premise questions (D2) were used in v2.

## Data

- **Patients:** MIMIC-IV Clinical Database Demo on FHIR v2.1.0: 100 patients, 929k FHIR R4 resources, ODbL open access. It has **no free-text notes**, so the system retrieves over structured resources only.
- **Benchmark source:** FHIR-AgentBench (CC-BY-4.0; 2,931 single-patient questions on the same demo, each with gold answers and gold resource ids).
- **Index:** one Qdrant point per resource chunk, with patient and resource ids in the payload. Every query is filtered to the question's patient. Shared resources (Medication, Location, Organization) are not indexed; see the system card.
- **Split:** by patient, seed `20260930` (`eval/data/splits.json`). Every patient referenced by Blocks A–D is in **test**. **Dev** (20 other patients) is used only to calibrate the relevance gate and to decide the intent filter.

## The questions (`eval/data/clinical-eval-v1.jsonl`, plus run-time sets)

| Block | n | Source | Ground truth | Scored by |
|---|---|---|---|---|
| A. Record lookup | 20 | FHIR-AgentBench test split, stratified by gold resource type (6 Observation, 4 MedicationRequest, 3 Encounter, 1 Procedure, 1 Condition, 1 Patient, 4 empty-gold) | Their answer and gold ids | Their judge prompt; Recall |
| A-large | about 200 | FHIR-AgentBench **test split, test patients only**, proportional to the benchmark's own type distribution, template cap 8% (`eval/sample_block_a.py`, run on the Studio) | Their answer and gold ids | Same as A. This is the **primary** set |
| B. Hard record reasoning | 10 | Authored: temporal trend, latest value, paraphrase, max, count, negation, diagnosis presence, multi-resource, ICU administration, ordering | Computed by code over the NDJSON (`eval/build_questions.py`) | Same judge prompt; Recall |
| C. Case questions with external evidence | 12 (11 scored) | 4 index cases; 11 openFDA-label questions, 1 PubMed question (c003, excluded until rewritten) | 2–4 atomic **label statements** per item, each tied to a named label section, with the quoted source text and a verification status | **Label-statement coverage** (entailed / contradicted); tool-call correctness |
| C2 (draft) | 12 | Paraphrases of C: no template, no "FDA" or "label" wording (`eval/block_c2.py`) | The parent's statements | Same as C. Used to check the router fix on questions it was not tuned on |
| D. Unanswerable | 8 | Data the demo cannot hold (notes, reports, social/family history, insurance) or out of scope (prediction), absence checked by code per patient | Expected abstention | Abstained flag, and the judge's reading of the text |
| D2. False premise | about 27 | Generated (`eval/build_block_d2.py`, Studio): a lab, drug or diagnosis common in the cohort that the patient never had, absent in every line of the patient's data | Expected abstention | Same as D, reported separately; selective accuracy and risk-coverage |

Question-text rules:
- FHIR-AgentBench questions are kept verbatim, including the time assumption and their agent hints ("When searching for values in the database…"). The only change: MIMIC subject ids ("patient 10018081") are replaced by "the patient", since the `patient_id` filter already scopes retrieval. The hint boilerplate stays in the retrieval query for both arms; this is stated, not hidden.
- Block A/B/D/D2 answers never come from an LLM.
- **Block C is not K-QA.** K-QA's must-haves are physician-written. Here the statements restate sentences of public openFDA labels, selected and paraphrased by tooling and the (non-clinician) author, so the metric is named **label-statement coverage**. No claim of clinical validation is made. Every item is `status: draft` until the author works through `eval/data/block_c_review_sheet.txt`; the runner refuses drafts. Statements marked `needs_review` were not re-fetched from the live label.
- **Empty-gold items** (`answer_kind: "empty"`, the record holds nothing matching) are answerable. As upstream does, the true answer of every such item is replaced by "no answer" before judging.
- **Two accuracies** are reported, with one rule for both arms:
  - **bench:** FHIR-AgentBench's rule: a declining answer is correct on empty gold; otherwise the judge decides.
  - **strict:** any decline is wrong, whether the arm raised an abstention flag or only said so in text (the naive baseline has no flag, so a flag-only rule would penalise one arm). `strict_flag` (flag-only, the old rule) is printed for reference.

## Pre-registered primary test

Committed with the `eval-v1` tag, before any run:

- **Hypothesis:** the full graph answers more FHIR-AgentBench Block A questions correctly than the single-call RAG baseline (same retriever, same model).
- **Data:** A-large (about 200 items, test split, test patients), experiment `E004`.
- **Metric:** bench accuracy (see above), judged by the upstream correctness prompt.
- **Test:** exact McNemar on the paired outcomes, two-sided, alpha 0.05. A crashed row, a judge failure and a swallowed LLM failure count as wrong in both arms.
- **Everything else is exploratory** and labelled so in `report.md`: E001 per block, E002, E003, E005, E006, run-to-run agreement, per-category tables, Block C and D results. No multiplicity correction is applied because only one test is confirmatory; no exploratory p-value is described as significant.

### Power at the planned n

Exact McNemar power at alpha 0.05 (two-sided), assuming the better arm also breaks 5% of items; Wilson 95% half-widths for a single accuracy. Reproduce with `python eval/sample_block_a.py --power-table 200`.

| n pairs | +5 pts | +10 | +15 | +20 | +25 | +30 | Smallest net gain at 80% power | Wilson CI at 50% | at 70% |
|---|---|---|---|---|---|---|---|---|---|
| 30 (A+B, old E001/E002) | 0.02 | 0.10 | 0.24 | 0.40 | 0.57 | 0.71 | +34 | 33–67 | 52–83 |
| 50 (old all-blocks) | 0.07 | 0.24 | 0.48 | 0.70 | 0.85 | 0.94 | +23 | 37–63 | 56–81 |
| 100 | 0.18 | 0.54 | 0.84 | 0.96 | 0.99 | 1.00 | +15 | 40–60 | 60–78 |
| 150 | 0.28 | 0.75 | 0.96 | 1.00 | 1.00 | 1.00 | +11 | 42–58 | 62–77 |
| **200 (A-large)** | 0.37 | 0.88 | 0.99 | 1.00 | 1.00 | 1.00 | **+9** | 43–57 | 63–76 |

Reading: at n = 200 the primary test detects a net gain of 9 points with 80% power, and a single accuracy is known to about ±7 points. E002 (dense vs hybrid, A+B n = 30, power about 0.10 for a realistic +10) cannot show anything and is exploratory. Blocks B, C, D and D2 stay descriptive: n of 8 to 27 does not support a significance claim. A paired E002 comparison is written to the report regardless.

## VizMCP check (separate from the 50)

VizMCP is not exercised by the 50 text questions. `eval/viz_check.py` sends 5 chart requests through the full graph (`visualize` node → MCP `render_clinical_viz`). The visualize node always draws the same three charts (renal, cardiac markers, encounter timeline), so the 5 items differ by **patient archetype**, not wording:
- a long creatinine series;
- NTproBNP results;
- many encounters;
- the largest record (48k points);
- sparse labs (no BNP, 2 creatinine results).

Charts are **reviewed by eye** in `results/eval-v1/viz/index.html`, next to the expected series taken from the NDJSON. The code checks only:
- routing reached `visualize`;
- the extracted point counts equal the NDJSON counts;
- each chart rendered, or was empty, as expected.

MIMIC stores eGFR as text, so renal charts show creatinine only. Build with `python eval/viz_check.py build` (CPU).

## Experiments

| ID | Question | Configs (`eval/configs/`) | Items | Status |
|---|---|---|---|---|
| **E004 (primary)** | Does the graph beat plain RAG on benchmark questions? | `naive_rag` vs `full` | A-large (about 200) | Confirmatory, see above |
| E001 | Same comparison on the 50-item set, per block | `naive_rag` vs `full` | 50 | Exploratory: C isolates tool value given the router, A/B/D graph vs plain retrieval |
| E005 | Tool value given perfect routing | `full_mcp` (`mode: mcp`, every question goes to MedMCP) vs `full` | C and C2 | Exploratory; separates "does the router reach the tools" (measured by `full` on C and C2) from "do the tools help" |
| E006 | Plausible-but-absent questions | `naive_rag` vs `full` | D2 | Exploratory; reports declined rate, selective accuracy and risk-coverage |
| E002 | Hybrid vs dense-only inside the graph | `full` vs `e002_dense` | A+B (30) | Exploratory, power about 0.10 for +10 |
| E003 | Are retry + graded evaluator worth it? **Combined toggle**, labelled as such | `e003_off` vs `full` | 50 | Exploratory |
| Repeat | Run-to-run agreement | `full` again, same concurrency (`--tag r2`) | 50 | Descriptive. At temperature 0 this measures batching nondeterminism, not sampling variance |
| Retrieval study (no LLM) | R1 dense/sparse/hybrid; R2 F1 before/after; R3 intent filter; R4 k∈{5,10,20}; gate calibration | `eval/retrieval_study.py` | All FHIR-AgentBench questions with patient-scoped gold (test split reported; **dev decides the gate and R3**) | |
| Latency | Warm/cold latency, TTFT, tokens/s, concurrency sweep, cost | `eval/latency_bench.py` | 100-question workload, replayed | Separate script, see below |

All runs use temperature 0, seed 0, a frozen git tag and question set, and pinned images. The baseline's prompt tells the model to say when the record lacks the answer; the graph's does not. This keeps the baseline strong, and means a Block D difference must not be attributed to "the graph" alone.

## Metrics and statistics

- **Denominators.** Every attempted row counts. A crashed row, a failed judge call and a swallowed LLM failure (an answer that is the graph's "Error generating ..." text) count as **wrong**, as in upstream FHIR-AgentBench. The report prints `n_attempted` next to `n_scored` (attempted minus crashed and judge-failed rows) and flags rows whose `llm_calls` contain an error (`llm_error`). Items marked `exclude_from_scoring` (an unreviewed Block C item) leave both counts.
- **Accuracy:** A, A-large, B (bench, strict symmetric, strict flag-only).
- **Recall:** gold ids present among the generator's context. Reported over the **actual context** (after a retry widened it to 10), with the mean context size, and also the older recall@5 and full-recall@5 for comparison.
- **Faithfulness:** Ragas, answered items only, **per block, never pooled**. The contexts are the retrieved chunk texts plus MCP evidence; the generator may have seen a reasoner's summary or truncated chunks instead, so this is not "the exact context the generator received". Judge-based and unvalidated unless the hand check covers it.
- **Label-statement coverage and contradictions:** C and C2 (not K-QA must-have coverage). Compared across arms with a paired bootstrap on the coverage values, not McNemar on "coverage > 0".
- **Tool correctness:** C. The expected source must appear as an **exact** evidence source name with non-empty, non-error content ("OpenFDA Error" does not count).
- **Abstention:** correct abstention on D and D2; false abstention on answerable A–C. Also as **selective prediction** over answerable A/B items: coverage, selective accuracy (accuracy on answered items), AURC and AUROC of `retrieval_confidence` against correctness. Abstained rows carry the abstention message as their answer.
- **Work per question:** LLM calls and tokens, agent side only. MedMCP's internal LLM calls are not counted per row; the latency benchmark compares SGLang's server counters with the agent-side total to bound them (needs `--enable-metrics`). The median latency in the quality report is **uncontrolled** (closed loop, n = 50); P95/P99 appear only in the latency benchmark.
- **Statistics:**
  - Wilson 95% interval on every rate.
  - Exact McNemar test plus a fixed/broken list for paired accuracy.
  - Bootstrap intervals (10,000 resamples) for means; percentile bootstrap for latency.
  - `ranx` Fisher randomization tests for retrieval configs.
  - The rule of three for zero-failure results.
- **Judge:**
  - Groq `openai/gpt-oss-120b`, temperature 0, cached. The cache key includes the reasoning effort; failures are never cached; rate limits are retried with exponential backoff.
  - Block A uses FHIR-AgentBench's own prompts (copied verbatim in `eval/judge_prompts.py`) with a different judge model (theirs is o4-mini), so Block A is **not strictly comparable** to their published numbers.
  - **Blind hand check, n = 100** (`eval/handcheck.py`): rows from Blocks A and B only, from both arms (`E001 full` and `naive_rag`), stratified over arm × answered/declined. The sheet shows the question, the reference answer and the answer; judge verdicts and the arm are in a separate key file you must not open until you finish. Three separate sheets: correctness, faithfulness (answered rows, with the context) and Block C statement verdicts (entailed / contradicted / neither). `report.md` gives raw agreement with a Wilson interval, the confusion table, Cohen's κ with a bootstrap 95% interval, Gwet's AC1 and per-class agreement.
  - **Publish rule:** judge-based numbers are published if the **lower bound** of the κ 95% interval is at least 0.6 (n = 100 makes that decidable). Otherwise the hand labels are published instead.
  - A harm screen (no harm / minor / potentially harmful) on the same 100 answers is optional and would be an engineering screen, not a clinical one.
- **Data to the judge:** the judge receives MIMIC demo data via Groq. This is permitted because the demo is ODbL open data. It would not be permitted for credentialed MIMIC.

**Expected weak spots** (reported, not hidden):
- Aggregate questions (counts, averages) that top-k retrieval cannot cover.
- Block D and D2, because a similarity gate detects "unrelated", not "absent". D2 measures exactly this.

## Gate calibration (CPU, dev patients only)

The calibrated thresholds reach the runner at **run time**: the three gate values in every graph config are `from_calibration`, resolved from `results/eval-v1/retrieval_study/gate_calibration.json` by `eval/run.py`. The runner refuses to start if the file is missing, has no `decision` block, or equals the 0.60 / 0.50 placeholders. The configs are mounted read-only into the runner container (no image rebuild after calibration), and preflight fails if any config still holds a literal placeholder.

The calibration set (`eval/gate_calibration.py build`, Studio) has 36 short positives built from dev patients' own data, 18 plausible-but-absent negatives (verified absent by code) and 16 out-of-scope negatives, none sharing text with Block D or the v1 probes. Rule, fixed before the data are seen: gate threshold = lowest score with at most 10% false passes over all negatives; ambiguous threshold = highest score that still passes at least 95% of positives; intent filter on only if the dev paired-bootstrap interval of the recall@5 gain excludes zero. The report gives the AUC against plausible-but-absent and against out-of-scope negatives separately.

## Running it on Lightning AI

One Studio, persistent disk at `/teamspace/studios/this_studio` (`EVAL_HOME` below). Everything that needs no GPU runs on a CPU machine first. The GPU session only serves the model.

### Before the session (CPU Studio)

Nothing large travels over the developer's connection. Only the code goes up (a `git push`). Everything large is fetched from inside the Studio over the datacenter link: the Docker base images and dependencies (images are **built on the Studio**, not pushed from a laptop), the 13.6 GB SGLang image, the ~54 GB MedGemma weights, the MIMIC data, FHIR-AgentBench, and the embedding models.

```bash
git clone --depth 1 -b <branch> https://github.com/Belal0066/CFI-Care.git && cd CFI-Care/ai/src/ai
```

Then, from `ai/src/ai`:

```bash
cp eval/docker/.env.eval.example eval/docker/.env.eval   # fill HF_TOKEN, keys; never commit it
bash eval/docker/prep.sh data       # MIMIC demo (~50 MB) + FHIR-AgentBench
bash eval/docker/prep.sh weights    # MedGemma 2 26B-A4B (~58 GB) + MedGemma 2 E4B (dry run) + MedGemma 4B (DOC2FHIR), pinned revisions, into $EVAL_HOME/cache/hf
bash eval/docker/prep.sh images     # build runner/mcp; pull qdrant, phoenix, sglang (-dirty suffix if the tree is dirty)
bash eval/docker/prep.sh index      # embed + index 100 patients, payload indexes, snapshot
bash eval/docker/prep.sh gateset    # gate calibration set, A-large (200), Block D2 (27): need MIMIC + the benchmark
bash eval/docker/prep.sh study      # retrieval study + gate calibration v2 (writes metrics.json, gate_calibration.json)
```

Then, still on CPU:
1. Open `results/eval-v1/retrieval_study/gate_calibration.json` and check the `decision` block (nothing to copy: the configs read it).
2. **Author work (about 3.5 hours in total, see the table below):** review Block C (`eval/data/block_c_review_sheet.txt`) and set `status: reviewed`; review C2; spot-check D2.
3. **Data checks (TODO, needs MIMIC, EV P1-6, 1–2 h):** (a) d003: grep the patients behind `d003` for "nicotine"; (b) b008: does the diagnosis appear in only one stay; (c) b002-b004: do the lab labels mix fluids or blood-gas panels; (d) b006: any variant spelling of furosemide. Fix or replace the item if a check fails.
4. Commit and tag `eval-v1` (the pre-registered primary test above is part of the tagged text).

### Dry run on a cheap GPU (L4/L40S), ~25 minutes, with functional assertions

```bash
docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi   # GPU visible in containers?
# driver < 580: set SGLANG_IMAGE=lmsysorg/sglang:v0.5.19-cu129 in .env.eval
MODEL=google/medgemma-4b-it SERVED=medgemma-4b MCP_HTTP_CACHE_MODE=record \
  docker compose -f eval/docker/docker-compose.eval.yml --env-file eval/docker/.env.eval --profile eval up -d
docker compose ... run --rm runner eval/docker/preflight.py --stage dry
for c in full naive_rag; do docker compose ... run --rm runner -m eval.run --config eval/configs/$c.yaml \
  --experiment dryrun --allow-draft --out-dir /results/eval-v1/dryrun/runs; done
docker compose ... run --rm runner -m eval.run --config eval/configs/full_mcp.yaml --experiment dryrun \
  --blocks C --allow-draft --out-dir /results/eval-v1/dryrun/runs
# the scorer must work on this output before any GPU money is spent (CPU, judge API cents)
docker compose ... --profile score run --rm scorer eval/score.py --runs-dir /results/eval-v1/dryrun/runs \
  --out-dir /results/eval-v1/dryrun/scores --no-faithfulness
docker compose ... --profile score run --rm scorer eval/score.py --runs-dir /results/eval-v1/dryrun/runs \
  --out-dir /results/eval-v1/dryrun/scores_ragas      # one run WITH Ragas, to see it work against Groq once
docker compose ... run --rm runner eval/dryrun_check.py --runs-dir /results/eval-v1/dryrun/runs \
  --scores-dir /results/eval-v1/dryrun/scores
```

The dry run passes only if `dryrun_check.py` prints `DRY RUN FUNCTIONAL CHECK PASSED`: no crash, **non-empty answers on every row (including abstained rows)**, at least one Block D abstention, the forced-tool config calling MedMCP on at least 3 Block C rows with non-error evidence, token counts on every row, and the scorer producing one score row per run row with no judge failure. Plus 0 egress violations. If `docker --gpus` does not work in the Studio, run SGLang natively (`pip install "sglang[all]==0.5.20"; python -m sglang.launch_server ...`) and point `LLAMACPP_BASE_URL`/`LLAMACPP_API_BASE` at the host.

The 4B recording is **not** reused: the model writes the MedMCP queries, so a 4B cache will not match 26B-A4B requests. The cache is recorded again with the 27B (below), then every measured run uses `strict`.

### Model load smoke (first 20 minutes of the session, or a separate 15-minute H100 slot the day before)

MedGemma 2 26B-A4B (Gemma 4 MoE, about 4B active parameters per token) has never been loaded here; SGLang v0.5.20 has the Gemma 4 model and its `gemma4` tool-call and reasoning parsers. Treat the first load as a test with a hard abort rule: if the server is not healthy 20 minutes after `up -d`, stop and shut the GPU down. Then `preflight.py --stage smoke` checks that the served model is the 27B and that a 3k-token prompt plus a 200-token decode works, and records the decode speed in the manifest. Start `SGLANG_EXTRA_ARGS` with `--enable-metrics` so the latency benchmark can read the server's token counters.

### GPU session (H200 > H100 > A100), 4 hours maximum

The cache is recorded with the measured model inside the session, then MedMCP is restarted in `strict` mode for every measured run and the latency benchmark. Concurrency is pinned to **one value for every config** (`EVAL_CONCURRENCY`, default 4) and logged per row. Cut order when behind schedule: E002 first, then E003, then the repeat, then the C2 half of E005, never E004 or the latency run.

| Minutes | Step |
|---|---|
| 0–10 | `up -d` with MedGemma 2 26B-A4B (weights on local NVMe if the Studio has it); record time-to-ready (`TIME_TO_READY_S`); `nvidia-smi --query-gpu=name,driver_version --format=csv > $EVAL_HOME/results/eval-v1/gpu.txt` |
| 10–20 | `preflight.py --stage smoke` (model load smoke); 5-item probe per config (`--ids a001,b001,c001,d001,a002`); read items/min; resize the plan now |
| 20–50 | **Record the cache with the measured model:** `MCP_HTTP_CACHE_MODE=record`, run `full` and `full_mcp` on Block C and C2 (`--blocks C`, experiment `record`, drafts allowed only if the author review is not done yet, otherwise normal); these rows are discarded |
| 50–55 | Recreate the `mcp` service with `MCP_HTTP_CACHE_MODE=strict`; `preflight.py --stage session` must print PREFLIGHT PASSED (it checks the git sha, calibrated thresholds, 27B, a non-empty strict cache, reviewed questions) |
| 55–58 | **v2 extractor hand check, baseline arm (dev only):** `full --questions /results/eval-v1/block-q-dev50.jsonl --blocks Q --experiment V2DEV` (50 FHIRPath-QA questions on dev patients, built by `eval/build_fpqa_items.py dev-handcheck`, sha256 `3d7fc74523ef7ca1…` in `FROZEN.md`). No confirmation item runs in this session (see below) |
| 55–70 | E001: `full`, then `naive_rag` (50 items) |
| 70–85 | E005: `full_mcp --experiment E005 --blocks C` on the 50-item file and on `eval/data/block-c2-draft.jsonl` (`--questions`, once the author has set C2 to `reviewed`); and `full --experiment E001 --questions eval/data/block-c2-draft.jsonl --blocks C` so C2 has an auto-routing row to pair with |
| 85–120 | E004 (primary): `naive_rag`, then `full` on `block-a-large.jsonl` (`--questions /results/eval-v1/block-a-large.jsonl --blocks A --experiment E004`) |
| 120–140 | E003: `e003_off`; repeat: `full --experiment repeat --tag r2` |
| 140–150 | E002: `e002_dense` (first to cut if short) |
| 150–160 | E006: `naive_rag` and `full` on `block-d2.jsonl` (`--blocks D --experiment E006`) |
| 160–165 | VizMCP check: `run --rm runner eval/viz_check.py run` (review `results/eval-v1/viz/index.html` afterwards) |
| 165–225 | **Latency benchmark** (`eval/latency_bench.py --gpu-price-per-hour <billed price>`): cold first request, 10 warm-up + 300 measured requests at concurrency 1, then 200 requests each at 2, 4 and 8, strict cache. If the probe says a request takes more than 8 s, shorten the sweep (`--sweep-requests 120`), never the 300 at concurrency 1 (below 299 requests P99 is withheld) |
| 225–240 | Stop, check `results/eval-v1/runs/*.jsonl`, `latency/*.json` and the manifest, copy results to the persistent disk, shut the GPU down |

Each run is resumable: rerunning the same command skips finished items.

**v2 confirmation runs (METRICS v2.1).** The extractor is hand-checked on the baseline's 50 dev answers and then frozen; the baseline runs the verified confirmation set before rag-v2 exists; rag-v2 runs it once after its own freeze tag. Evidence recall for the v2 report comes from A-large.

### After the session (CPU)

```bash
docker compose ... --profile score run --rm scorer                       # judge + Ragas + blind hand-check sheets
# fill human_correct / human_faithful / human_verdict in the three hand_check_*.jsonl sheets (do NOT open hand_check_key.jsonl)
docker compose ... --profile score run --rm scorer eval/report.py        # report.md / report.json (includes the judge-vs-human analysis)
docker compose ... --profile score run --rm scorer eval/phoenix_scores.py # scores -> Phoenix span annotations
```

Phoenix keeps its data on the persistent disk, so after the GPU is released it runs on the CPU machine (`--profile score up -d phoenix`, port 6006), with every trace annotated with its scores (`correct_strict`, `recall@5`, `faithfulness`, `must_have_coverage`, `tool_correct`, `declined`).

## Latency benchmark

`eval/latency_bench.py` runs the real graph in-process and measures, at the LLM-client level (no system code is changed; every chat call is made with `stream=True` and re-assembled):
- cold first request after the process starts, and time-to-ready from the environment;
- warm, concurrency 1, at least 300 measured requests after 10 warm-up requests: end-to-end P50/P90/P95/P99 with bootstrap intervals (a percentile below its distribution-free minimum n is marked unreliable; P99 is withheld below n = 299);
- TTFT (request start to the first token of the last LLM call, the final generation), pre-generation time as its own line, decode tokens/s per request and a prefill proxy;
- a concurrency sweep 1, 2, 4, 8 with requests/s and output tokens/s;
- RAG-path and tool-path latency separately, with the workload mix printed, and a stage breakdown from per-node latencies;
- cost per query = GPU price per hour / (3600 × sustained requests per second), at concurrency 1 and at the highest concurrency whose P95 meets `--slo-p95-s` (default 10 s);
- SGLang's server token counters against the agent-side token sum, which bounds MedMCP's uncounted LLM calls.

It refuses to run unless `MCP_HTTP_CACHE_MODE=strict`. Quote a latency number only with n, concurrency, hardware, cache mode and cold/warm status.

## Author work and time estimates

| Task | Where | Time |
|---|---|---|
| Block C review sheet (12 items, about 35 statements): compare each with the label, tick OK / edit / drop, decide c003 | `eval/data/block_c_review_sheet.txt` | 45–60 min |
| Block C2 read-through (12 questions) | `eval/data/block-c2-draft.jsonl` | 20 min |
| Block D2 spot check (27 questions) | `results/eval-v1/block-d2.jsonl` | 10 min |
| Data checks on the Studio (d003, b008, b002-b004, b006) | runbook step above | 60–120 min |
| Hand check correctness, 100 rows | `scores/hand_check_correctness.jsonl` | 60–75 min |
| Hand check faithfulness, about 60 answered rows with context | `scores/hand_check_faithfulness.jsonl` | 45–60 min |
| Hand check Block C statement verdicts (about 70 lines) | `scores/hand_check_musthave.jsonl` | 30 min |

## Reproducing a table

Every table is regenerated from the tagged commit:
- the question set (`eval/data/`, sha256 in `results/eval-v1/manifest.json`);
- the Qdrant snapshot;
- the configs and `gate_calibration.json`;
- the commands above.

The manifest also records the SGLang version and server arguments (including whether deterministic inference was on), the Qdrant version, the GPU, the git sha and the 27B smoke timing.

## Changes after the audit

| Audit item | Change |
|---|---|
| P0-2 Block C key | Rewritten as 2–4 atomic statements per item with quotes and verification status; c009 now uses the single-ingredient ezetimibe label; c011 and c012 fixed; c003 excluded; metric renamed label-statement coverage; all items `draft` with a review sheet |
| P0-3 thresholds | `from_calibration` in the configs, resolved at run time; configs mounted; preflight refuses placeholders |
| P0-4 denominators | Crashed rows, judge failures and swallowed LLM failures count as wrong; attempted vs scored printed |
| P0-5 hand check | Blind, A/B only, both arms, stratified, n = 100, separate sheets, κ with bootstrap CI, AC1 |
| P0-6 GPU safety | Dry-run functional assertions, 27B smoke, cache recorded with the 27B then `strict`, LLM timeout, git sha gate |
| P0-7 latency | `eval/latency_bench.py` |
| P1-1 power | A-large sampler, one pre-registered primary test, power table |
| P1-2, P1-3 | Upstream "no answer" reference for `answer_kind: "empty"` (including `[[0]]`); one symmetric strict rule |
| P1-4, P1-5 | Gate calibration v2 on dev; Block D2; selective accuracy and risk-coverage |
| P1-7, P1-8, P1-9, P1-11 | Abstention message as the answer; paired E002; exact tool match and recall over the actual context; judge backoff and no cached failures |
| P0-1 (harness side) | `full_mcp` forced-tool config; Block C2 draft |

Still open: P1-6 data checks (Studio), P1-10 (log the exact prompt context for Ragas, needs system code), P1-12 (MedMCP LLM calls per row, needs `mcps/`), P1-14 (hint boilerplate), and the system-side TTFT change. The router fix is owned elsewhere; E005 and C2 measure its effect.

## Deviations from the written plan

- **Thinking off (2026-12-15, before any measured run).** MedGemma 2 thinks before answering by default; in the Kaggle smoke test a 400-token budget was used up by thinking and the answer came back empty, while with thinking off the same question was answered correctly in 3.9 s. llama-server runs with `--chat-template-kwargs '{"enable_thinking": false}'` for every arm (server-side, so the frozen baseline code is unchanged). Measured on the warm server: about 1,340 prompt tokens/s and 47 generated tokens/s on 2x T4 (Q6_K).
- **Serving on Kaggle 2x T4 (2026-12-14, before any measured run).** The GPU budget is capped at $10, so measured runs use Kaggle's free 2x T4 (32 GB) instead of an H100. Every arm is served the same quantised build, `ggml-org/medgemma-2-26B-A4B-it-GGUF` @ `81e8c820` (Q6_K, or Q4_K_M if the load smoke shows Q6_K's KV cache does not fit; chosen before any measured run and recorded in the manifest), by llama.cpp `b13146` (2026-12-10; pinned in `ai/studio/pins.env`, prebuilt CUDA 12.8, or the same tag built from source for sm_75 if the Kaggle driver is older than 570) with its Gemma 4 chat and tool-call parser (`common/parsers/gemma4.cpp`), run by `ai/kaggle/eval_session.sh`, through the app's existing `LLAMACPP_*` settings. The SGLang/H100 path in this file stays valid for a paid rerun. Latency on T4s is not comparable with H100 numbers; cost is reported as GPU-hours per answered question (Kaggle bills nothing), with a list-price estimate marked as an estimate.
- **Model changed before any measured run (2026-12-14):** every measured run, both v1 (E001 to E006) and v2 (frozen baseline and rag-v2), uses MedGemma 2 26B-A4B (`google/medgemma-2-26B-A4B-it` @ `7b3cfd24`), not MedGemma 27B text. The dry run uses MedGemma 2 E4B (@ `394ee9f0`). Reason: native tool calling for the rag-v2 agent, and one model for every arm so a difference is due to the system, not the model. No run had been measured; the baseline code is unchanged (`e355141`), only the served model is. SGLang stays at v0.5.20, served with `--reasoning-parser gemma4 --tool-call-parser gemma4` for every arm, so reasoning text never enters an answer (reasoning tokens still count in the cost).
- v2 (FHIRPath-QA) items get one extra input line for every arm: `Reference date (for relative-time interpretation): YYYY-MM-DD.` from the question's `now` field (the subject id is removed as for every item). This is an input-format deviation for the frozen baseline, logged here.
- No reranker exists, so A6 is dropped. A5 (no verification node) would show no effect by construction (see the system card).
- The retrieval study uses FHIR-AgentBench gold resource ids instead of BioASQ: the PubMed tool does not rank with embeddings, so a BioASQ embedding study would test a component the system does not have.
- MedCPT (R5) and the MLflow tracking container were cut; tracing is Phoenix, plus LangSmith on open data only.
