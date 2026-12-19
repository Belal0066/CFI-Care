# CFI-Care AI
<p align="left">
  <img src="https://img.shields.io/badge/MedGemma-4285F4?style=for-the-badge&logo=google&logoColor=white" alt="MedGemma" />
  <img src="https://img.shields.io/badge/Gemma-8E75B2?style=for-the-badge&logo=google&logoColor=white" alt="Gemma" />
  <img src="https://img.shields.io/badge/llama.cpp-000000?style=for-the-badge&logo=github&logoColor=white" alt="llama.cpp" />
  <img src="https://img.shields.io/badge/vLLM-7C3AED?style=for-the-badge&logoColor=white" alt="vLLM" />
  <img src="https://img.shields.io/badge/Qdrant-DC244C?style=for-the-badge&logo=qdrant&logoColor=white" alt="Qdrant" />
  <img src="https://img.shields.io/badge/FastMCP-000000?style=for-the-badge&logo=python&logoColor=white" alt="FastMCP" />
  <img src="https://img.shields.io/badge/LangChain-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white" alt="LangChain" />
  <img src="https://img.shields.io/badge/LangGraph-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white" alt="LangGraph" />
</p>

Two systems for medical records, built on open models and **measured on held-out data**:

- **Clinical AI System**: an agent that answers questions about one patient's history from their FHIR record, with every answer traceable to rows it actually looked up.
- **DOC2FHIR**: a pipeline that turns a scanned or photographed lab report into a validated FHIR R5 bundle, and holds anything it is unsure about for a person instead of delivering it.

Most of this repository's value is in the evidence, not the architecture. Each system was frozen at a tagged commit and then tested on data it had never seen, the scorers were written down before the answers were read, and the results below include the parts that did not work. If you read one thing next, read the two evaluation reports linked under [Measured results](#measured-results).

## Measured results

**Clinical AI System**: 200 unseen FHIRPath-QA questions over 100 de-identified patients (MIMIC-IV demo on FHIR). Same model for both systems (MedGemma 2 26B-A4B, Q6_K, temperature 0), run once on 2026-12-16.

| | Baseline (search, then the model writes the answer) | rag-v2 (typed lookups, code checks and writes the answer) |
|---|---|---|
| Correct, frozen automatic score | 77/200, **38.5%** | 158/200, **79.0%** (95% CI 72.8 to 84.1) |
| Correct, after reading all 400 answers (not blind) | 88/200, 44.0% | 159/200, 79.5% |
| Questions fixed / broken by rag-v2 | | 93 / 12 (exact McNemar p = 1.1e-16) |
| Confident wrong answers | 102 (51.0%) | **15 (7.5%)** |
| False-premise questions declined (27) | 17 | **24** |
| Median / P95 seconds per question | 12.5 / 23.2 | 5.3 / 18.4 (the P95 intervals overlap) |

No record of another patient appeared in any of the 247 evaluated answers, and 5,000 random patient and search pairs returned no leak.

**DOC2FHIR**: 200 images (100 clean scans, 100 phone photos) of 100 synthetic lab reports, run once on 2026-12-13 on one NVIDIA L4.

| | All | Clean scan | Photo |
|---|---|---|---|
| Field F1 | **0.855** | 0.926 | 0.783 |
| Valid FHIR R5 | 200/200 | 100% | 100% |
| Delivered with a wrong value and no warning | **19 (9.5%)** | 3% | 16% |
| Sent to review | 48% (96 documents: 46 had a real error, 50 were false alarms) | 44% | 52% |
| Critical values caught | 12 of 16 (counts, not rates) | 8/8 | 4/8 |

Median 46.4 s per page, about $0.013 per page at list price.

**How to read these numbers.** The headline is the automatic score fixed before the test; the reread is reported beside it, never instead of it. The questions are those whose published answer reproduces on our copy of the data, so accuracy on unfiltered questions would be lower. **Neither result is evidence of clinical safety.** The full limits are under [What is not done](#what-is-not-done).

Reports: [`docs/RAG_EVAL_REPORT_2026-12-16.md`](docs/RAG_EVAL_REPORT_2026-12-16.md) · [`docs/EVAL_REPORT_2026-12-13.md`](docs/EVAL_REPORT_2026-12-13.md) · decisions with the measurement behind each: [`docs/RAG_DECISIONS.md`](docs/RAG_DECISIONS.md).

## What the evaluation found

1. **The accuracy gain did not come from better retrieval.** rag-v2 called hybrid search on only 10 of the 200 questions. The gain came from changing what the model may produce: it asks typed questions of a per-patient event table, points to the rows that answer, and code checks the pointer and copies the value. Search was improved and measured separately (recall@5 0.418 to 0.584 on 143 held-out questions), but that is not why the answers got right.
2. **Two cross-encoder rerankers lowered recall and were dropped.** On 150 development questions, recall@5 fell from 0.559 to 0.454 (MiniLM) and 0.460 (bge); 17 questions were better without a reranker and 1 worse (exact McNemar p = 0.00014).
3. **The development score was optimistic and we report it that way.** 95% on development questions (used to write the fixes) fell to 79% on unseen ones.
4. **Our own answer check refused right answers.** 10 of the 42 remaining misses were a correct reference rejected by the check, an upper bound of 5 points on the frozen score, not a measured gain. It was not loosened afterwards, because the 200 test questions are spent.
5. **In DOC2FHIR, the grounding check confirmed the wrong value.** 519 of 906 wrong, missing or extra values were the earlier-visit column read instead of the current one. The check passed them because the number was on the page. It tests presence, not position.
6. **Whole-page OCR error ranked the engines the wrong way round.** On clean scans Tesseract's character error rate is 0.092 against 0.223 for PaddleOCR-VL, yet on the result rows PaddleOCR-VL misses 3.8% of words and Tesseract 11.2%. The metric was mostly measuring footers.

## What is not done

- **Data.** Real clinical documents and real clinicians were not involved. The records are a de-identified demo database and the lab reports are synthetic.
- **The 90% accuracy goal was not reached** (79.0%). The largest cause that is ours to fix is the answer check above; a fix needs a new unseen question set.
- **rag-v2 is opt-in** (`AGENT_V2=1`, plus `AGENT_V2_DB`) and was measured through the evaluation runner, not through the FastAPI service. The default service path is the baseline.
- **No API authentication.** `patient_id` is caller-asserted. In 4 of 20 adversarial prompts rag-v2 answered a question naming another patient from the open patient's own record without saying so; no other patient's data was shown.
- **Model.** The measured runs used MedGemma 2 26B-A4B on 2x T4. The default launch script serves a 4B model, which was not measured.
- **DOC2FHIR.** 34 of the 100 test reports were seen in two exploratory runs before the freeze, so the changes were not designed blind to them. Noisy scans, PDFs and the DE/ES/FR/RO locales were not run. The earlier-date column error is not fixed.
- **MCP.** One server with two tools is implemented but was used by 0 of 247 evaluated questions, so its effect is unmeasured.
- **CI** does not yet run the AI tests.

## Check the claims

| What | Where |
|---|---|
| Frozen commits | `rag-baseline-freeze-2026-12-14` and `doc2fhir-eval-freeze-2026-12-13` (both `e355141`), `rag-v2-freeze-2026-12-16` (`9a78b9e`). The scorer was committed at `954c084`, before any rag-v2 answer was read. |
| Every test question, step by step | Open [`docs/clinical-rag-console/index.html`](docs/clinical-rag-console/index.html) in a browser: all 247 cases with the lookups, rows, checks and the answer. |
| Rules fixed before the test | [`docs/METRICS_v2.md`](docs/METRICS_v2.md), [`eval-data/FROZEN.md`](eval-data/FROZEN.md) (pinned sources, licences, seeds) |
| Rebuild the frozen data | `python ai/eval-data/build_eval_data.py` (the rebuild is byte-identical, tested in `ai/tests/eval_data/test_frozen.py`) |
| Re-score a DOC2FHIR run | `ai/eval-data/score_doc2fhir.py`, command in the report's section 12 |
| Totals for the RAG test | `ai/eval-data/rag/final_v2/` |

Raw run outputs and the 3.8 GB search index live on the Studio and Kaggle, not in git. The per-question traces are in the console above.

## What this solves

1. **Turning a scanned or photographed medical document into a structured, machine-readable record.** The input is an image or PDF; the output is a FHIR bundle that a downstream system can consume. An extraction the system is unsure about, or one that fails validation, is held for a person to review rather than delivered silently.
2. **Answering a clinician's question about a patient's history with an answer traceable to evidence.** The input is a question scoped to one patient; the output is an answer plus the records it was built from. When the system cannot find or verify the evidence within its retry budget, it declines instead of guessing.

The models that do the core patient-data work (DOC2FHIR's OCR and mapper, and the Clinical AI System's reasoning and answer generation) are open-weight models, MedGemma and Gemma, and run on infrastructure the deployment controls by default. See [ADR-006](docs/adr/006-local-model-serving-mapper.md) and [ADR-008](docs/adr/008-local-model-serving-clinical-ai.md). Three auxiliary Clinical AI calls can use Groq, a third-party API, but only when an explicit flag is set. PubMed, openFDA and RxNav always receive drug and condition search terms. See [Data Residency](#data-residency).

## System Context

The two subsystems are not wired together in code. They run as independent services. The working hypothesis (see [Architecture & Port Map](docs/ARCHITECTURE.md)) is that they are sequential stages of one pipeline: DOC2FHIR turns scanned documents into FHIR data, and the Clinical AI System reasons over FHIR data, whether it came from DOC2FHIR or elsewhere.

## Documentation Map

| I want to... | Read |
|---|---|
| Understand what this does, at all | This file |
| See the whole system's architecture, data flow, and what's actually guaranteed (both subsystems) | [`docs/SYSTEM_OVERVIEW.md`](docs/SYSTEM_OVERVIEW.md) |
| Know what can fail and what actually happens when it does (both subsystems) | [`docs/FAILURE_MODES.md`](docs/FAILURE_MODES.md) |
| Understand why a specific technical decision was made, and what alternatives were rejected | [`docs/adr/`](docs/adr/) |
| See the cross-subsystem port map and how DOC2FHIR/Clinical AI relate | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| See how this system measures up against Chip Huyen's *Designing ML Systems* framework, what applies, what's missing, what's priority | [`docs/ML_SYSTEMS_REVIEW.md`](docs/ML_SYSTEMS_REVIEW.md) |
| **Measured results** | |
| See how accurate the Clinical AI System is, and how that was tested (2026-12-16) | [`docs/RAG_EVAL_REPORT_2026-12-16.md`](docs/RAG_EVAL_REPORT_2026-12-16.md) |
| Read why each part of rag-v2 was kept or dropped, with the measurement behind it | [`docs/RAG_DECISIONS.md`](docs/RAG_DECISIONS.md) |
| Inspect every test question step by step | [`docs/clinical-rag-console/index.html`](docs/clinical-rag-console/index.html) (open in a browser) |
| See how accurate DOC2FHIR is (2026-12-13) | [`docs/EVAL_REPORT_2026-12-13.md`](docs/EVAL_REPORT_2026-12-13.md) |
| Check which data, code and scorers were frozen before the tests | [`eval-data/FROZEN.md`](eval-data/FROZEN.md), [`docs/METRICS_v2.md`](docs/METRICS_v2.md) |
| **Clinical AI System** | |
| Run it, see its architecture/status/results | [`src/ai/README.md`](src/ai/README.md) |
| Step-by-step launch instructions | [`src/ai/LAUNCH.md`](src/ai/LAUNCH.md) |
| Full API reference | [`src/ai/API.md`](src/ai/API.md) |
| Navigate its code as a developer, module map, known bugs, test status | [`src/ai/context.md`](src/ai/context.md) |
| Use the dashboard UI | [`src/ai/docs/ui-usage-guide.md`](src/ai/docs/ui-usage-guide.md) |
| Understand the input data format and internal model attributes | [`src/ai/docs/data-reference.md`](src/ai/docs/data-reference.md) |
| See the deployment/connection diagram | [`src/ai/docs/component_diagram.md`](src/ai/docs/component_diagram.md) |
| Use the image/vision capability | [`src/ai/docs/vision-support.md`](src/ai/docs/vision-support.md) |
| **DOC2FHIR** | |
| Run it, see its endpoints/port map/architecture | [`src/DOC2FHIR/README.md`](src/DOC2FHIR/README.md) |
| Integrate with its API, request shapes, error codes, code snippets | [`src/DOC2FHIR/DOC2FHIR_AI_Context.md`](src/DOC2FHIR/DOC2FHIR_AI_Context.md) |
| See the OpenAPI export | [`src/DOC2FHIR/DocOnFHIR_API_Spec.md`](src/DOC2FHIR/DocOnFHIR_API_Spec.md) |
| Run/configure the Mapper (FHIR-generation LLM) | [`src/DOC2FHIR/Mapper/README.md`](src/DOC2FHIR/Mapper/README.md) |

<!-- Hidden until these are moved out of the repo before public release:
Not indexed above, present but not engineering documentation: `src/ai/docs/thesis/` (thesis write-up materials), `src/ai/docs/myCV.latex` (a contributor's CV).
-->

## System Invariants

Properties that hold across both subsystems, more load-bearing than any single technology choice below. Each is a real, code-verified behavior, not an aspiration.

1. **Every generated clinical claim must reference retrieved evidence that actually exists**, checked before the claim is returned, `audit_claims`, always on (`src/ai/src/agent/graph/nodes.py:420`).
2. **On evidence-verification failure, the system abstains rather than returning an unsupported answer** (fail-closed), reached when the audit retry budget (`MAX_AUDIT_RETRIES = 2`) is exhausted, routing to `abstain` instead of `compute_confidence` directly.
3. **A DOC2FHIR job with a low-confidence extraction or a failed FHIR validation is held for manual review, never auto-delivered**: `JobStatus.NEEDS_REVIEW`, resumed only via `POST /v1/document/{job_id}/approve-and-deliver` ([ADR-014](docs/adr/014-fail-closed-review-gate-doc2fhir.md)).
4. **The two GPU-resident DOC2FHIR stages (OCR, Mapper) never run concurrently beyond 1, host-wide**: a single `asyncio.Semaphore(1)` shared across both stages ([ADR-007](docs/adr/007-gpu-concurrency-one.md)).
5. **MCP tool calls default to a retry+backoff protocol client; the unretried direct-REST path only runs as an explicit, environment-flagged rollback** (`MCP_TRANSPORT=rest`), never as the default ([ADR-012](docs/adr/012-mcp-protocol-adoption.md)).
6. **The models that do core patient-data processing (DOC2FHIR OCR/Mapper, Clinical AI reasoning/generation) run on infrastructure the deployment controls by default**, local or a dedicated cloud GPU instance, for patient-data confidentiality ([ADR-006](docs/adr/006-local-model-serving-mapper.md), [ADR-008](docs/adr/008-local-model-serving-clinical-ai.md)). The optional Groq calls are listed under [Data Residency](#data-residency); each is off unless its flag is set.

7. **Patient retrieval always needs a patient.** `/chat` in `auto` mode and chart requests return 422 without a `patient_id`, and the retriever refuses to search on an empty id (`src/ai/src/retrieval/service.py:149`).

**Not guaranteed, stated plainly:** there is no authentication on the API, so nothing checks that the caller is allowed to see the `patient_id` they send. If a question names a different patient, rag-v2 can answer it from the open patient's record without saying so (4 of 20 isolation questions; no other patient's data was shown).

## Data Residency

Where patient-related data can leave the deployment's own infrastructure. Everything not listed here stays on-host (DOC2FHIR OCR via local vLLM, Mapper via local llama.cpp, Clinical AI retrieval/reasoning in-process, Qdrant local).

| Component | What is sent | To whom | Condition | Code |
|---|---|---|---|---|
| Clinical AI answer generation | Prompt with retrieved patient evidence | Lightning AI (dedicated cloud GPU) | Only if `llm_backend=lightning`; default is local llama.cpp | [ADR-008](docs/adr/008-local-model-serving-clinical-ai.md) |
| Query rewriter | The clinician's query and the last turns of chat history | Local inference endpoint by default; Groq if opted in | **Opt-in only:** `QUERY_REWRITER_USE_GROQ=true` **and** `GROQ_API_KEY` set | `src/ai/src/agent/query_rewriter.py` |
| VizMCP chart normalizer | The patient observations to be plotted, plus the query | Groq | **Opt-in only:** `VIZ_USE_GROQ_NORMALIZER=true` **and** `GROQ_API_KEY` set. Default is deterministic rule-based normalization; nothing leaves the host. Enforced by `TestGroqNormalizerResidency` | `src/ai/mcps/adapters/clinical_viz.py`, `src/ai/mcps/test_clinical_viz.py` |
| MedMCP query classifier/summarizer | The search query text and retrieved public-source snippets | Local inference endpoint by default; Groq if opted in | **Opt-in only:** `MEDMCP_USE_GROQ=true`, `GROQ_API_KEY` set **and** `LLAMACPP_API_BASE` unset | `src/ai/mcps/router.py` |

**What is guaranteed:** no patient data or question text goes to Groq by default. Having `GROQ_API_KEY` set is not enough: each path also needs its own flag, and tests fail if one is called without it. PubMed, openFDA and RxNav receive drug and condition search terms whenever MedMCP is used.

## Critical Path

The minimum execution path for a successful request, per subsystem, everything else is an optional branch.

**Clinical AI System:**
```
/chat request
  → classify → route_intent → rag_retrieve → reason → generate → audit_claims (pass) → compute_confidence → response
```
Optional branches off that path:
```
                    ┌→ retry_retrieval / reformulate_query / handle_insufficient_evidence  (retrieval loop, at most one retry)
route_intent ───────┼→ mcp_search  (external evidence, optional bounded ReAct sub-loop)
  / rag_retrieve     └→ visualize  (chart generation)

audit_claims ───────┬→ generate  (corrective retry, ≤2)
                     └→ abstain   (retries exhausted, fail-closed exit)
```

**DOC2FHIR (default path):**
```
Gateway → OCR → classify → extract (LLM, intermediate schema only) → deterministic FHIR mapping → validate ─┬→ downstream delivery
                                                                                                          └→ NEEDS_REVIEW (held) → manual approve-and-deliver
```
Legacy branch (`DOC2FHIR_STRUCTURED_PIPELINE_ENABLED=false`), kept for comparison. It has no review gate:
```
POST document → Gateway → OCR (GPU lock) → Mapper, LLM-direct FHIR generation (GPU lock) → downstream delivery (Node.js) → COMPLETED
```

## Container Contracts

The edges that matter most, with their actual protocol, contract, and resilience policy, not just "calls." Full connection tables live in [`src/ai/API.md`](src/ai/API.md) and [`src/ai/docs/component_diagram.md`](src/ai/docs/component_diagram.md) (Clinical AI System) and [`src/DOC2FHIR/DOC2FHIR_AI_Context.md`](src/DOC2FHIR/DOC2FHIR_AI_Context.md) (DOC2FHIR).

| Caller | Callee | Protocol | Contract | Timeout | Retry |
|---|---|---|---|---|---|
| Agent Graph | Qdrant (`HybridRetriever`) | gRPC/HTTP | dense+sparse query → scored chunks | n/a | none |
| Agent Graph | MedMCP (`get_medical_data`) | MCP protocol (SSE), default; REST fallback via `MCP_TRANSPORT=rest` | `RetrievalDataSchema` | 60s (REST fallback) | 2, exponential backoff (default); 0 (REST fallback), [ADR-012](docs/adr/012-mcp-protocol-adoption.md) |
| Agent Graph | VizMCP (`render_clinical_viz`) | MCP protocol (SSE), default; REST fallback | chart dict | n/a | REST fallback only, 0 |
| Agent Graph | Local/Remote LLM | HTTP `/v1/chat/completions` | OpenAI-compatible chat | n/a | none, inconsistent across call sites, see [`docs/FAILURE_MODES.md`](docs/FAILURE_MODES.md) |
| MedMCP | PubMed / OpenFDA / MedlinePlus | HTTPS | source-specific JSON | n/a | circuit breaker (3-failure threshold, 60s reset), [ADR-013](docs/adr/013-per-source-circuit-breakers-medmcp.md); RxNorm calls have none |
| Gateway | OCR service | HTTP multipart | `raw_markdown`/`raw_json` | 300s | 3x, exponential backoff |
| Gateway | Mapper LLM | HTTP (OpenAI-compatible) | intermediate schema (default), or a FHIR bundle on the legacy path | 600s | 2 |
| Gateway | Downstream (Node.js) | HTTP | delivery payload | 60s | 3x, retryable for 5xx/network only |
| Gateway | HAPI FHIR (opt-in) | HTTP | FHIR bundle | n/a | manual trigger only, no automatic retry |

## DOC2FHIR: Document to FHIR Pipeline

Scanned medical reports (PDF) → OCR → structured extraction → FHIR mapping → delivery. (The default path extracts with the LLM and maps to FHIR in code, see [`docs/adr/004-fhir-mapping-strategy.md`](docs/adr/004-fhir-mapping-strategy.md).)

The pipeline has two mutually exclusive Mapper paths, selected by `DOC2FHIR_STRUCTURED_PIPELINE_ENABLED` (default on: the structured path), shown below. Both GPU-bound stages (OCR, Mapper) share a single concurrency-1 lock. On the structured path, a low-confidence extraction or a failed FHIR validation now holds the job for manual review instead of delivering it ([ADR-014](docs/adr/014-fail-closed-review-gate-doc2fhir.md)), and each extracted field's evidence is grounded to a real page location instead of an unpopulated bbox ([ADR-015](docs/adr/015-evidence-page-grounding-doc2fhir.md)).

```mermaid
flowchart TB
    subgraph HOST["DOC2FHIR Host"]
        style HOST fill:#1a1a2e,color:#fff,stroke:#16213e

        CLIENT["Client"]

        subgraph APILayer["API Layer"]
            style APILayer fill:#16213e,color:#fff
            GW["Gateway (FastAPI orchestrator)<br/>port 8001"]
        end

        subgraph GPU["GPU-bound Stages, serialized"]
            style GPU fill:#1a1a4e,color:#fff
            LOCK{{"asyncio.Semaphore(1)<br/>gpu_max_concurrency=1<br/>5s acquire timeout"}}
            OCR["OCR Wrapper<br/>port 7862"]
            VLLM[("vLLM: PaddleOCR-VL-1.5-0.9B<br/>port 8118")]

            subgraph MapperChoice["Mapper, path selected by<br/>DOC2FHIR_STRUCTURED_PIPELINE_ENABLED"]
                style MapperChoice fill:#2d1a3e,color:#fff,stroke:#4a1a6e
                DEFAULT["Legacy (flag=false):<br/>LLM direct FHIR generation<br/>llama.cpp Gemma-4 GGUF, port 8070<br/>+ regex/structural repair"]
                CLS["DocumentTypeClassifier<br/>(default path)"]
                STRUCTEX["StructuredExtractor (LLM)<br/>intermediate schema, not FHIR"]
                MAP["fhir_mapper.map_to_fhir<br/>deterministic, hardcoded LOINC table<br/>evidence grounded to real OCR bbox"]
                VAL{{"FhirValidator +<br/>low-confidence check<br/>fail-closed gate"}}
                CLS --> STRUCTEX --> MAP --> VAL
            end
        end

        subgraph Delivery["Delivery"]
            style Delivery fill:#0d1b3e,color:#fff
            NODEJS[("Node.js downstream<br/>default, downstream_type=nodejs")]
            HAPIOPT[("HAPI FHIR<br/>opt-in, manual push-to-hapi")]
            REVIEW[("NEEDS_REVIEW<br/>bundle held, not delivered<br/>manual approve-and-deliver")]
        end
    end

    CLIENT -->|"POST document"| GW
    GW -->|"multipart, 300s, 3 retries"| OCR
    OCR --> VLLM
    OCR -. holds .-> LOCK
    GW -->|"default"| CLS
    GW -.->|"legacy flag, 600s, 2 retries"| DEFAULT
    DEFAULT -. holds .-> LOCK
    DEFAULT -.-> NODEJS
    VAL -->|"pass"| NODEJS
    VAL -.->|"low confidence or<br/>failed validation"| REVIEW
    GW -.->|"fallback only, manual call"| HAPIOPT
    CLIENT -->|"poll GET /status, /result"| GW
```

- **Start here:** [src/DOC2FHIR/README.md](src/DOC2FHIR/README.md)
- **API contract:** [src/DOC2FHIR/DocOnFHIR_API_Spec.md](src/DOC2FHIR/DocOnFHIR_API_Spec.md)
- **Developer/AI reference:** [src/DOC2FHIR/DOC2FHIR_AI_Context.md](src/DOC2FHIR/DOC2FHIR_AI_Context.md)
- **Mapper component** (llama.cpp + Gemma-4 GGUF), on the **default** path it only extracts fields into an intermediate schema (explicitly told not to produce FHIR), and a separate, deterministic Python step builds the FHIR resources; on the **legacy** path it writes the entire FHIR bundle directly. See [src/DOC2FHIR/Mapper/README.md](src/DOC2FHIR/Mapper/README.md)

## Clinical AI System: Agentic RAG Copilot

Deterministic, citation-backed clinical reasoning over longitudinal patient data, built on hybrid (dense + sparse) vector search over Qdrant, routed by a self-correcting LangGraph agent.

This diagram shows the baseline path, which is what runs unless `AGENT_V2=1` is set. With it, `route_intent` sends record questions to a single `record_agent` node that replaces retrieve, reason, generate and audit: the model calls typed lookups on one patient's event table, points to the rows that answer the question, and code checks those rows and writes the answer. See [`docs/RAG_DECISIONS.md`](docs/RAG_DECISIONS.md).

See [`src/ai/docs/component_diagram.md`](src/ai/docs/component_diagram.md) for the full deployment/config reference, and [`docs/adr/`](docs/adr/) (008–015) for the design rationale behind each mechanism below.

```mermaid
graph TB
    subgraph BWS["BWS Cloud GPU (System Host)"]
        style BWS fill:#1a1a2e,color:#fff,stroke:#16213e

        subgraph UI["Frontend Layer"]
            style UI fill:#0f3460,color:#fff
            DASH["Streamlit dashboard.py<br/>port 8511"]
        end

        subgraph API["API Layer"]
            style API fill:#16213e,color:#fff
            FB["FastAPI Backend<br/>port 8001<br/>/chat (patient_id-scoped) /health /ingest"]
        end

        subgraph Agent["LangGraph Agent, workflow.py"]
            style Agent fill:#1a1a4e,color:#fff
            CLASSIFY["classify<br/>regex IntentClassifier"]
            ROUTE{{"route_intent<br/>chart request → visualize<br/>needs only outside evidence → mcp_search<br/>everything else → the record"}}
            RAG["rag_retrieve<br/>HybridRetriever (Qdrant)"]
            RETRY["retry_retrieval<br/>relaxed threshold, bounded x1<br/>(when the graded evaluator is off)"]
            REFORM["reformulate_query<br/>model-controlled rewrite<br/>[graded_retrieval_evaluator_enabled, on by default]"]
            INSUFF["handle_insufficient_evidence<br/>→ mcp_search or abstain"]
            REASON["reason<br/>ClinicalReasoner<br/>deterministic, cited claims"]
            MCPCALL["mcp_search<br/>single call by default;<br/>bounded ReAct loop (max 3) if<br/>mcp_react_loop_enabled"]
            VIZ["visualize"]
            GEN["generate<br/>LLM phrasing only"]
            AUDIT{{"audit_claims<br/>tier 1: source_node_ids exist (always on)<br/>tier 2: NLI entailment [off by default]<br/>max 2 retries"}}
            ABSTAIN["abstain<br/>fail-closed: exhausted retries or<br/>no relevant patient data"]
            CONF["compute_confidence → END"]

            CLASSIFY --> ROUTE
            ROUTE --> RAG
            RAG -->|"sufficient"| REASON
            RAG -.->|"insufficient, evaluator off"| RETRY --> RAG
            RAG -.->|"ambiguous"| REFORM --> RAG
            RAG -.->|"insufficient"| INSUFF -.-> MCPCALL
            INSUFF -.-> ABSTAIN
            REASON --> GEN
            ROUTE --> MCPCALL --> GEN
            ROUTE --> VIZ --> GEN
            REASON -.->|"needs_drug_check"| MCPCALL
            GEN --> AUDIT
            AUDIT -.->|"claim fails, retry ≤2"| GEN
            AUDIT -.->|"retries exhausted"| ABSTAIN --> CONF
            AUDIT --> CONF
        end

        subgraph Storage["Storage Layer"]
            style Storage fill:#0d1b3e,color:#fff
            QD[("Qdrant<br/>port 6333<br/>dense bge-base + sparse SPLADE, RRF")]
        end

        subgraph MCPServer["Medical MCP Server, mcps/main.py, port 8002"]
            style MCPServer fill:#16213e,color:#fff
            MEDMCP["get_medical_data (MedMCP)<br/>PubMed / OpenFDA / MedlinePlus / RxNav<br/>circuit breaker per source"]
            VIZMCP["render_clinical_viz (VizMCP)<br/>rule-based normalize + matplotlib/seaborn"]
        end

        subgraph LocalLLM["Local LLM Backend"]
            style LocalLLM fill:#2d1a3e,color:#fff,stroke:#4a1a6e
            LOC["llama.cpp / MedGemma 4B (Q6_K)<br/>port 8000<br/>default, see ADR-008"]
        end

        DASH -->|"in-process invoke"| CLASSIFY
        FB -->|"/chat request"| CLASSIFY
        RAG --> QD
        MCPCALL -->|"MCP protocol (SSE), retry+backoff<br/>REST fallback: MCP_TRANSPORT=rest"| MEDMCP
        VIZ -->|"MCP protocol (SSE)<br/>REST fallback"| VIZMCP
        GEN -->|"HTTP POST /v1/chat/completions"| LOC
    end

    subgraph LAI["Lightning AI (GPU Cloud)"]
        style LAI fill:#1a3a1a,color:#fff,stroke:#2d5a2d
        LLM["SGLang / MedGemma 27B<br/>128k context, opt-in, see ADR-008"]
    end

    GEN -.->|"WAN, when llm_backend=lightning"| LLM
```

`patient_id` threads from `/chat` through to retrieval, and a request without one is refused (see [System Invariants](#system-invariants)). MCP calls go through a real protocol client with retry+backoff by default ([ADR-012](docs/adr/012-mcp-protocol-adoption.md)); the direct-HTTP path is kept only as an explicit, flagged fallback. The semantic (NLI) evidence-verification tier ships off by default; the graded retrieval evaluator is on, with one retry at most ([ADR-009](docs/adr/009-two-tier-evidence-verification.md), [ADR-010](docs/adr/010-graded-retrieval-evaluator.md)). See [`src/ai/context.md`](src/ai/context.md) for further detail.

- **Start here:** [src/ai/README.md](src/ai/README.md)
- **Launch guide:** [src/ai/LAUNCH.md](src/ai/LAUNCH.md)
- **API reference:** [src/ai/API.md](src/ai/API.md)
- **Codebase context index** (module map, known bugs, file:line references, written for devs/LLMs navigating the code): [src/ai/context.md](src/ai/context.md)
- **Further docs:** [src/ai/docs/](src/ai/docs/), UI usage, data format reference, deployment diagram, vision support (see the Documentation Map above for which is which)


