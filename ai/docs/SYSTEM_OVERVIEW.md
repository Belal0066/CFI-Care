# AI Section: System Overview

Scope: both subsystems under `ai/`, **DOC2FHIR** (document → FHIR pipeline) and the **Clinical AI System** (agentic RAG copilot). This is the document a reviewer should read first: it establishes what each subsystem guarantees, how requests actually flow through the real code, and where the two connect (and where they currently don't).

This doc complements, and doesn't repeat, [`ARCHITECTURE.md`](ARCHITECTURE.md) (port map, the DOC2FHIR↔Clinical-AI relationship hypothesis) and each subsystem's own README/`context.md`. Every claim below was checked against source, not copied from existing docs, file:line citations are given so you can re-verify.

**Updated 2026-12-16** for routing, patient scoping, DOC2FHIR's default path and the record agent. Line numbers may have moved. Measured results: [RAG](RAG_EVAL_REPORT_2026-12-16.md), [DOC2FHIR](EVAL_REPORT_2026-12-13.md).

**Written before a later round of architecture work** (semantic evidence verification, a graded/corrective retrieval evaluator, a bounded ReAct loop for MCP evidence-gathering, the real MCP protocol client, per-source circuit breakers, and DOC2FHIR's fail-closed review gate and evidence-to-page grounding). Those are documented as [ADRs 008–015](adr/README.md) rather than folded into this document's data-flow traces, §0.4 and §0.6 below describe the system as it stood before that work except where a specific line has since been corrected inline.

## Table of Contents
- [0.1 Problem Statement](#01-problem-statement)
- [0.2 System Context](#02-system-context)
- [0.3 Container / Service Map](#03-container--service-map)
- [0.4 End-to-End Data Flow](#04-end-to-end-data-flow)
- [0.5 Critical Path](#05-critical-path)
- [0.6 System Invariants](#06-system-invariants)

## 0.1 Problem Statement

**DOC2FHIR**: Clinical documents arrive as scanned PDFs (photographs, low-quality scans, mixed layouts, tables). A human currently has to read them to extract structured facts. The system turns a scanned document into structured, standards-compliant clinical data (FHIR resources) without a human manually transcribing it.

- **Input:** a PDF (scanned medical report).
- **Output:** either a FHIR bundle mapped in code from extracted fields (default path) or an LLM-written bundle (legacy path, see [ADR-004](adr/004-fhir-mapping-strategy.md)), delivered to a downstream consumer.
- **Guarantees attempted:** FHIR R5 structural validity (partially, see [Failure Modes](FAILURE_MODES.md)); GPU-serialized processing so concurrent jobs don't starve each other of the single GPU.
- **Deliberately not guaranteed:** clinical accuracy of extracted facts is not independently verified against the source document by any automated check; on 200 held-out images 19 were delivered with a wrong value and no warning. The legacy (LLM-direct) path also has no review gate.

**Clinical AI System**: A clinician has a patient with a long, multi-encounter history and wants an answer to a specific clinical question (differential diagnosis reasoning, medication history, treatment progression) without manually re-reading the whole chart, and without an LLM inventing facts not present in that history.

- **Input:** a natural-language clinical query, scoped (intendedly) to one patient's data, or a general medical question.
- **Output:** a generated response whose claims are checked against retrieved source documents before being returned.
- **Guarantees attempted:** every claim in a generated response is checked against retrieved evidence (`audit_claims`, bounded to 2 retries); the deterministic pipeline (Tickets 4-10) is fully tested (29/29 checks).
- **Deliberately not guaranteed:** there is no authentication, so nothing checks that a caller may see the `patient_id` they send. Retrieval itself always needs a patient: `/chat` returns 422 without one. The answer text is not proven grounded on the baseline path; measured accuracy is in the [evaluation report](RAG_EVAL_REPORT_2026-12-16.md).

## 0.2 System Context

```mermaid
flowchart LR
    CLIN["Clinician / User"]
    DOC["Scanned Medical Documents"]
    EXT["External Medical Sources<br/>PubMed / OpenFDA / MedlinePlus"]
    NODE["Node.js Downstream<br/>(external consumer)"]
    HAPI[("HAPI FHIR<br/>shared, hypothesized")]

    subgraph AI["ai/, this repo section"]
        D2F["DOC2FHIR"]
        CAI["Clinical AI System"]
    end

    DOC --> D2F
    D2F --> NODE
    D2F -. optional .-> HAPI
    HAPI -. hypothesized, unwired .-> CAI

    CLIN --> CAI
    CAI --> EXT
```

> This diagram is duplicated verbatim in [ai/README.md](../README.md); keep both in sync if it changes.

The dashed edge is not a simplification, it's the actual state of the code. [`ARCHITECTURE.md`](ARCHITECTURE.md) documents this in full: nothing in either codebase imports, calls, or tests against the other; the only evidence connecting them is that their HAPI FHIR port defaults now agree (`:8080`). Both subsystems' own docker-compose/config default the Node.js downstream, not HAPI FHIR, as DOC2FHIR's actual delivery target (`DOC2FHIR/gateway/config.py`: `downstream_type` defaults to `"nodejs"`), HAPI FHIR delivery exists but is opt-in, reached via a manual `/v1/document/{job_id}/push-to-hapi` call.

## 0.3 Container / Service Map

Every row is a real running process, verified against its actual entry point and startup command, not inferred from a README.

| Service | Entry point | Port | Subsystem |
|---|---|---|---|
| Gateway | `DOC2FHIR/gateway/main.py` | 8001 | DOC2FHIR |
| OCR wrapper | `DOC2FHIR/OCR/OCRpipelie/app/option3_ui.py` | 7862 (proxies to vLLM on 8118) | DOC2FHIR |
| Mapper (llama.cpp) | `DOC2FHIR/Mapper/scripts/run_llama_server.sh` | 8070 | DOC2FHIR |
| Pipeline UI (debug) | `DOC2FHIR/gateway/ui/app.py`, `ui_v2.py`, `Mapper/web/app.py` | 8502 / 8503 / 8501 | DOC2FHIR, not part of the documented data path |
| FastAPI Backend | `ai/src/api/FastAPI_Backend.py` | 8001, **collides with DOC2FHIR Gateway** | Clinical AI System |
| MCP Server | `ai/mcps/main.py` | 8002, **collides with DOC2FHIR's mock server** | Clinical AI System |
| Qdrant | docker-compose `qdrant` service | 6333 | Clinical AI System |
| llama.cpp / MedGemma 4B | native process, `launch.sh --local` | 8000 | Clinical AI System |
| Streamlit dashboard | `ai/src/ui/dashboard.py` | 8511 | Clinical AI System |
| HAPI FHIR | docker-compose (Clinical AI System) / external dependency (DOC2FHIR) | 8080 | shared, hypothesized (§0.2) |

**Caller → callee edges**, with real timeout/retry configuration (not assumed defaults, read from each adapter's constructor):

| Caller | Callee | Protocol | Timeout | Retries | Retry policy |
|---|---|---|---:|---:|---|
| Gateway | OCR (`/parse_api`) | HTTP multipart | 300s (`config.py:53`) | 3 (`ocr.py:77`) | Exponential backoff; timeout/network/5xx retryable, 4xx is not (`ocr.py:94-100`) |
| Gateway | Mapper (`/v1/chat/completions`) | HTTP, OpenAI chat format | 600s (`config.py:54`; also the adapter's own default, `mapper.py:65`) | 2 (`mapper.py:66`) | Same classification as OCR adapter |
| Gateway | Downstream (Node.js or HAPI FHIR) | HTTP POST | 30-60s (`config.py:55`, `downstream.py:56`) | 3 (`downstream.py:57`, `hapi_fhir.py:65`) | 5xx retryable, 4xx is not |
| Gateway | Node.js callback | HTTP POST, `X-Internal-Secret` header | 10s (`callback.py:55`) | 3 (`config.py:59`) | Fixed backoff base 1.0s (`config.py:60`) |
| Gateway (both stages) | GPU lock | `asyncio.Semaphore` | 5s acquire timeout (`config.py:52`) | n/a | Concurrency capped at 1 (`config.py:51`, `orchestrator.py:197`), OCR and Mapper stages of *different* jobs cannot run concurrently even though they're separate processes |
| Clinical AI Agent | HybridRetriever (Qdrant) | in-process Python call | none (no network) | n/a | Falls back to `ContextRetriever` on any exception (`nodes.py:461-464`), not a retry, a different code path entirely |
| Clinical AI Agent | MCP Server, via the real MCP protocol client by default (`MCP_TRANSPORT=rest` for the superseded direct-HTTP path) | MCP/SSE (protocol) or HTTP POST (REST fallback) | 60s | 2, exponential backoff (`MCP_MAX_RETRIES`, `nodes.py`) | Since [ADR-012](adr/012-mcp-protocol-adoption.md), previously 0 retries over a raw HTTP call; this row is superseded, kept only for the retry-policy comparison below |

DOC2FHIR's adapter layer and the Clinical AI System's MCP call path now both classify errors and retry with backoff, see [ADR-012](adr/012-mcp-protocol-adoption.md) for what changed and why a REST fallback was kept rather than removing the old path outright.

## 0.4 End-to-End Data Flow

**DOC2FHIR** (traced through `gateway/orchestrator.py`):

```
POST /v1/documents/upload
  → job queued (InMemoryJobQueue)
  → OCR stage: POST {ocr_base_url}/parse_api
  → [structured_pipeline_enabled=False, legacy] Mapper stage: LLM emits full FHIR bundle directly,
    followed by ~500 lines of regex/structural repair (mapper.py:_fix_r5_common_errors)
    OR
    [structured_pipeline_enabled=True, default] classify → extract (LLM) → pure-Python FHIR mapper
    (fhir_mapper.py:map_to_fhir) → validate → review gate (NEEDS_REVIEW holds the job)
  → PDF attached to bundle as Binary + DocumentReference
  → Downstream delivery: Node.js (default) or HAPI FHIR (opt-in, manual)
  → fire-and-forget callback to Node.js
Client polls GET /v1/documents/{job_id}/status and /result
```

**Fixed since this was first written:** the Gateway now reads the OCR service's real response shape (`raw_markdown`, `raw_json`), see [ADR-005](adr/005-vlm-based-ocr.md).

**Clinical AI System** (traced through `src/agent/graph/nodes.py` + `workflow.py`):

```
POST /chat (mode="auto")
  → classify_intent (IntentClassifier)
  → route_intent, checked in this order (workflow.py's route_intent):
      1. mode flag (chat / local / mcp), if set
      2. chart request → visualize
      3. needs only outside evidence → MCP
      4. everything else → the record: rag_retrieve, or record_agent when AGENT_V2=1
         (a question that also needs outside evidence reaches MCP after reasoning)
  → [record_agent, opt-in] model calls typed lookups on one patient's event table
             → names the rows that answer → code checks them and writes the answer → END
  → [RAG path] retrieve_patient_context: HybridRetriever (Qdrant, primary)
               → falls back to ContextRetriever (in-memory, PatientState-driven) on exception
             → run_deterministic_reasoning (ClinicalReasoner, bounded, no external knowledge)
             → route_after_reason: needs_drug_check=True → MCP Server (drug-safety evidence), else → generate_response
  → [MCP path] classify_mcp_question_type → construct query → call MCP Server → synthesize
  → generate_response (polymorphic: RAG / MCP / chat)
  → audit_claims: checks each claim's source_node_ids against retrieved encounter_groups
      → failed, retries < 2 → back to generate_response
      → passed → compute_confidence → response
      → retries exhausted → abstain → compute_confidence → response
```

There is no confidence gate: it was removed because its threshold could never be reached ([ADR-001](adr/001-multi-intent-routing-graph.md)).

**Patient scope on this path**: `ChatRequest` requires `patient_id` in `auto` mode (422 otherwise), it is passed into the graph, and the retriever refuses an empty id. The record agent binds its lookups to that patient in code, so the model cannot choose another one.

## 0.5 Critical Path

**DOC2FHIR**: minimum path to a delivered bundle:

```
Upload → OCR → Mapper (either branch) → Downstream delivery
```

Optional/parallel: Node.js callback (fire-and-forget, doesn't block the response), manual HAPI FHIR push, debug UIs.

**Clinical AI System**: minimum path to a cited response:

```
/chat → classify_intent → route_intent → (RAG or MCP) → generate_response → audit_claims → response
```

Optional branches:

```
                ┌→ visualize (chart generation, bypasses reasoning)
route_intent ───┼→ RAG (HybridRetriever → ClinicalReasoner), or record_agent (AGENT_V2=1) ──┐
                └→ MCP (PubMed / OpenFDA / MedlinePlus / RxNav) ◄── needs_drug_check ─────┘
```

The RAG path isn't a dead end into `generate_response`, `route_after_reason` can send it back out to MCP for external drug-safety evidence (`needs_drug_check`) before generation happens.

## 0.6 System Invariants

Properties that should always hold, verified where marked ✅, currently violated where marked ⚠️:

- ✅ Every claim in a Clinical AI System response is checked against `encounter_groups` before being returned (`audit_claims`, `nodes.py:292`), with a bounded (2) retry rather than an unbounded loop.
- ✅ `ClinicalReasoner` never calls out to an LLM or external HTTP endpoint (`src/agent/clinical_reasoning.py`, zero such imports); external medical knowledge only enters through the explicitly separate, separately-routed MCP path.
- ✅ DOC2FHIR never runs OCR and Mapper stages of concurrent jobs on the GPU simultaneously (`asyncio.Semaphore(gpu_max_concurrency=1)`), GPU contention degrades to queueing (`SERVER_BUSY`), not silent corruption or crash.
- ✅ Retrieval is scoped to one patient: `/chat` in `auto` mode returns 422 without a `patient_id`, it is passed into the graph, and the retriever refuses an empty id (`src/retrieval/service.py:149`). ⚠️ Nothing authenticates the caller, so the id is caller-asserted.
- ✅ DOC2FHIR's default path (`structured_pipeline_enabled=True`) maps to FHIR in code: the LLM only fills an intermediate schema. ⚠️ The legacy branch (flag false) still has the LLM write the whole bundle, with no review gate. See [ADR-004](adr/004-fhir-mapping-strategy.md).
- ⚠️ **Not currently true:** "the OCR→Mapper contract is validated." It isn't, see §0.4 and [Failure Modes](FAILURE_MODES.md).
- ❌ **Explicitly not attempted:** rate limiting, audit logging, and production monitoring on either subsystem (both confirmed absent from code, not just undocumented).
