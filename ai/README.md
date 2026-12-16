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


## Problem Statement

This part of the repository solves two related but separately-deployable problems:

1. **Turning a scanned paper medical document into a structured, machine-readable clinical record.** The input is a document image or PDF; the output is a structured record (currently FHIR) that a downstream system can consume. The system tries to guarantee that an extraction it isn't confident about, or one that fails structural validation, is held for a human to review rather than silently delivered. Basically turing unstructured medical information from different vendors to the standard for medical data exchange.

2. **Answering a clinician's question about a patient's history, or about general drug/medical information, with an answer that's traceable to real evidence, not ai hallucination.** The input is a natural-language query, optionally scoped to a specific patient; the output is a generated answer plus the evidence it was built from. The system tries to guarantee that every claim in a generated answer references evidence that was actually retrieved, and that when it cannot find or verify that evidence within its retry budget, it declines to answer rather than fabricating one, an AI that say I don't know. we used the Openwieght model MedGemma.

The models that do the core patient-data work (DOC2FHIR's OCR and Mapper, and the Clinical AI System's reasoning and answer generation) run on infrastructure the deployment controls by default, see [ADR-006](docs/adr/006-local-model-serving-mapper.md) and [ADR-008](docs/adr/008-local-model-serving-clinical-ai.md). Three auxiliary Clinical AI calls can use Groq, a third-party API, but only when an explicit flag is set. PubMed, openFDA and RxNav always receive drug and condition search terms. See [Data Residency](#data-residency).

## System Context

The two subsystems above aren't wired together in code, they work as indepened services, but the working hypothesis (see [Architecture & Port Map](docs/ARCHITECTURE.md)) is that they're sequential stages of one pipeline: DOC2FHIR turns scanned documents into FHIR data, and the Clinical AI System reasons over FHIR data, including DOC2FHIR ones, or from other resources if any.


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
| Navigate its code as a developer,  module map, known bugs, test status | [`src/ai/context.md`](src/ai/context.md) |
| Use the dashboard UI | [`src/ai/docs/ui-usage-guide.md`](src/ai/docs/ui-usage-guide.md) |
| Understand the input data format and internal model attributes | [`src/ai/docs/data-reference.md`](src/ai/docs/data-reference.md) |
| See the deployment/connection diagram | [`src/ai/docs/component_diagram.md`](src/ai/docs/component_diagram.md) |
| Use the image/vision capability | [`src/ai/docs/vision-support.md`](src/ai/docs/vision-support.md) |
| **DOC2FHIR** | |
| Run it, see its endpoints/port map/architecture | [`src/DOC2FHIR/README.md`](src/DOC2FHIR/README.md) |
| Integrate with its API,  request shapes, error codes, code snippets | [`src/DOC2FHIR/DOC2FHIR_AI_Context.md`](src/DOC2FHIR/DOC2FHIR_AI_Context.md) |
| See the OpenAPI export | [`src/DOC2FHIR/DocOnFHIR_API_Spec.md`](src/DOC2FHIR/DocOnFHIR_API_Spec.md) |
| Run/configure the Mapper (FHIR-generation LLM) | [`src/DOC2FHIR/Mapper/README.md`](src/DOC2FHIR/Mapper/README.md) |

<!-- Hidden until these are moved out of the repo before public release:
Not indexed above,  present but not engineering documentation: `src/ai/docs/thesis/` (thesis write-up materials), `src/ai/docs/myCV.latex` (a contributor's CV).
-->

## Measured Results

Both subsystems were tested once on held-out data after the code was frozen. The reports give intervals, limits and what was not measured.

**Clinical AI System**, 200 unseen FHIRPath-QA questions over 100 de-identified patients (MIMIC-IV demo), the same model (MedGemma 2 26B-A4B) for both systems:

| | Baseline (search, then the model writes) | rag-v2 (typed lookups, answer checked by code) |
|---|---|---|
| Correct, frozen automatic score | 38.5% | **79.0%** (95% CI 73 to 84) |
| Correct, after reading all 400 answers (not blind) | 44.0% | 79.5% |
| Confident wrong answers, frozen automatic score | 51.0% | **7.5%** |
| False-premise questions declined | 17 of 27 | **24 of 27** |

rag-v2 is **opt-in** (`AGENT_V2=1`, plus `AGENT_V2_DB`, an event table built by `src/ai/src/fhirdb/tables.py`). Without it the service runs the baseline path drawn below. rag-v2 was measured through the evaluation runner, not through the FastAPI service.

**DOC2FHIR**, 200 synthetic lab-report images (100 clean scans, 100 phone photos): field F1 0.855 (scans 0.926, photos 0.783), all 200 bundles valid FHIR R5, and 19 of 200 delivered with a wrong value and no warning.

Neither result is evidence of clinical safety.

## System Invariants

Properties that hold across both subsystems, more load-bearing than any single technology choice below. Each is a real, code-verified behavior,  not an aspiration.

1. **Every generated clinical claim must reference retrieved evidence that actually exists**, checked before the claim is returned,  `audit_claims`, always on (`src/ai/src/agent/graph/nodes.py:420`).
2. **On evidence-verification failure, the system abstains rather than returning an unsupported answer** (fail-closed),  reached when the audit retry budget (`MAX_AUDIT_RETRIES = 2`) is exhausted, routing to `abstain` instead of `compute_confidence` directly.
3. **A DOC2FHIR job with a low-confidence extraction or a failed FHIR validation is held for manual review, never auto-delivered**,  `JobStatus.NEEDS_REVIEW`, resumed only via `POST /v1/document/{job_id}/approve-and-deliver` ([ADR-014](docs/adr/014-fail-closed-review-gate-doc2fhir.md)).
4. **The two GPU-resident DOC2FHIR stages (OCR, Mapper) never run concurrently beyond 1, host-wide**,  a single `asyncio.Semaphore(1)` shared across both stages ([ADR-007](docs/adr/007-gpu-concurrency-one.md)).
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

The minimum execution path for a successful request, per subsystem,  everything else is an optional branch.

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
                     └→ abstain   (retries exhausted,  fail-closed exit)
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

The edges that matter most, with their actual protocol, contract, and resilience policy,  not just "calls." Full connection tables live in [`src/ai/API.md`](src/ai/API.md) and [`src/ai/docs/component_diagram.md`](src/ai/docs/component_diagram.md) (Clinical AI System) and [`src/DOC2FHIR/DOC2FHIR_AI_Context.md`](src/DOC2FHIR/DOC2FHIR_AI_Context.md) (DOC2FHIR).

| Caller | Callee | Protocol | Contract | Timeout | Retry |
|---|---|---|---|---|---|
| Agent Graph | Qdrant (`HybridRetriever`) | gRPC/HTTP | dense+sparse query → scored chunks |,  | none |
| Agent Graph | MedMCP (`get_medical_data`) | MCP protocol (SSE), default; REST fallback via `MCP_TRANSPORT=rest` | `RetrievalDataSchema` | 60s (REST fallback) | 2, exponential backoff (default); 0 (REST fallback),  [ADR-012](docs/adr/012-mcp-protocol-adoption.md) |
| Agent Graph | VizMCP (`render_clinical_viz`) | MCP protocol (SSE), default; REST fallback | chart dict |,  | REST fallback only, 0 |
| Agent Graph | Local/Remote LLM | HTTP `/v1/chat/completions` | OpenAI-compatible chat |,  | none,  inconsistent across call sites, see [`docs/FAILURE_MODES.md`](docs/FAILURE_MODES.md) |
| MedMCP | PubMed / OpenFDA / MedlinePlus | HTTPS | source-specific JSON |,  | circuit breaker (3-failure threshold, 60s reset),  [ADR-013](docs/adr/013-per-source-circuit-breakers-medmcp.md); RxNorm calls have none |
| Gateway | OCR service | HTTP multipart | `raw_markdown`/`raw_json` | 300s | 3x, exponential backoff |
| Gateway | Mapper LLM | HTTP (OpenAI-compatible) | intermediate schema (default), or a FHIR bundle on the legacy path | 600s | 2 |
| Gateway | Downstream (Node.js) | HTTP | delivery payload | 60s | 3x, retryable for 5xx/network only |
| Gateway | HAPI FHIR (opt-in) | HTTP | FHIR bundle |,  | manual trigger only, no automatic retry |

## DOC2FHIR,  Document to FHIR Pipeline

Scanned medical reports (PDF) → OCR → structured extraction → FHIR mapping → delivery. (The default path extracts with the LLM and maps to FHIR in code,  see [`docs/adr/004-fhir-mapping-strategy.md`](docs/adr/004-fhir-mapping-strategy.md).)

The pipeline has two mutually exclusive Mapper paths, selected by `DOC2FHIR_STRUCTURED_PIPELINE_ENABLED` (default on: the structured path),  shown below. Both GPU-bound stages (OCR, Mapper) share a single concurrency-1 lock. On the structured path, a low-confidence extraction or a failed FHIR validation now holds the job for manual review instead of delivering it ([ADR-014](docs/adr/014-fail-closed-review-gate-doc2fhir.md)), and each extracted field's evidence is grounded to a real page location instead of an unpopulated bbox ([ADR-015](docs/adr/015-evidence-page-grounding-doc2fhir.md)).

```mermaid
flowchart TB
    subgraph HOST["DOC2FHIR Host"]
        style HOST fill:#1a1a2e,color:#fff,stroke:#16213e

        CLIENT["Client"]

        subgraph APILayer["API Layer"]
            style APILayer fill:#16213e,color:#fff
            GW["Gateway (FastAPI orchestrator)<br/>port 8001"]
        end

        subgraph GPU["GPU-bound Stages,  serialized"]
            style GPU fill:#1a1a4e,color:#fff
            LOCK{{"asyncio.Semaphore(1)<br/>gpu_max_concurrency=1<br/>5s acquire timeout"}}
            OCR["OCR Wrapper<br/>port 7862"]
            VLLM[("vLLM: PaddleOCR-VL-1.5-0.9B<br/>port 8118")]

            subgraph MapperChoice["Mapper,  path selected by<br/>DOC2FHIR_STRUCTURED_PIPELINE_ENABLED"]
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
- **Mapper component** (llama.cpp + Gemma-4 GGUF),  on the **default** path it only extracts fields into an intermediate schema (explicitly told not to produce FHIR), and a separate, deterministic Python step builds the FHIR resources; on the **legacy** path it writes the entire FHIR bundle directly. See [src/DOC2FHIR/Mapper/README.md](src/DOC2FHIR/Mapper/README.md)

## Clinical AI System,  Agentic RAG Copilot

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

        subgraph Agent["LangGraph Agent,  workflow.py"]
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

        subgraph MCPServer["Medical MCP Server,  mcps/main.py, port 8002"]
            style MCPServer fill:#16213e,color:#fff
            MEDMCP["get_medical_data (MedMCP)<br/>PubMed / OpenFDA / MedlinePlus / RxNav<br/>circuit breaker per source"]
            VIZMCP["render_clinical_viz (VizMCP)<br/>rule-based normalize + matplotlib/seaborn"]
        end

        subgraph LocalLLM["Local LLM Backend"]
            style LocalLLM fill:#2d1a3e,color:#fff,stroke:#4a1a6e
            LOC["llama.cpp / MedGemma 4B (Q6_K)<br/>port 8000<br/>default,  see ADR-008"]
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
        LLM["SGLang / MedGemma 27B<br/>128k context,  opt-in, see ADR-008"]
    end

    GEN -.->|"WAN, when llm_backend=lightning"| LLM
```

`patient_id` threads from `/chat` through to retrieval, and a request without one is refused (see [System Invariants](#system-invariants)). MCP calls go through a real protocol client with retry+backoff by default ([ADR-012](docs/adr/012-mcp-protocol-adoption.md)); the direct-HTTP path is kept only as an explicit, flagged fallback. The semantic (NLI) evidence-verification tier ships off by default; the graded retrieval evaluator is on, with one retry at most ([ADR-009](docs/adr/009-two-tier-evidence-verification.md), [ADR-010](docs/adr/010-graded-retrieval-evaluator.md)). See [`src/ai/context.md`](src/ai/context.md) for further detail.

- **Start here:** [src/ai/README.md](src/ai/README.md)
- **Launch guide:** [src/ai/LAUNCH.md](src/ai/LAUNCH.md)
- **API reference:** [src/ai/API.md](src/ai/API.md)
- **Codebase context index** (module map, known bugs, file:line references,  written for devs/LLMs navigating the code): [src/ai/context.md](src/ai/context.md)
- **Further docs:** [src/ai/docs/](src/ai/docs/),  UI usage, data format reference, deployment diagram, vision support (see the Documentation Map above for which is which)


