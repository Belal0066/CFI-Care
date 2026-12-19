# Clinical AI System

**An agentic RAG system over longitudinal patient records.** It answers a question about one patient from their FHIR data, shows the records each answer was built from, and declines when it cannot find or verify them. It uses hybrid (dense + sparse) vector search, a self-correcting LangGraph agent, and local open models (MedGemma). It routes between the patient's record and internet-sourced drug and literature evidence.

**Status (2026-12-16):** two answer paths exist. The baseline path (hybrid search, then the model writes) is what runs by default. The newer record agent, rag-v2 (`AGENT_V2=1`), answered 79.0% of 200 unseen questions correctly against 38.5% for the baseline on the frozen automatic score. See [Results](#results) and [Honest Status](#honest-status).

## Table of Contents
- [What This Solves](#what-this-solves)
- [Architecture](#architecture)
- [Honest Status](#honest-status)
- [Key Technical Decisions](#key-technical-decisions)
- [Results](#results)
- [Quick Start](#quick-start)
- [Using the System](#using-the-system)
- [Project Structure](#project-structure)
- [Testing](#testing)
- [Roadmap](#roadmap)

## What This Solves

Naive RAG over clinical records fails in two specific ways: it retrieves documents that are topically similar but temporally irrelevant (an old resolved diagnosis outranking a current one), and it lets the LLM fill gaps with plausible-sounding but unsupported claims. This system addresses both:

- **Temporal + intent-aware retrieval** — queries are classified into one of 10 intents (differential, medication history, treatment progression, etc.) before retrieval, and results are filtered/ranked accordingly, not just nearest-neighbor.
- **Citation enforcement** — every claim in a generated response is checked against the retrieved documents by a dedicated `ClaimAuditor` node before the response is returned. Claims that fail the audit trigger a bounded retry (max 2) before falling through.

## Architecture

```mermaid
graph TD
    Clinician([Clinician]) <--> Dashboard[Streamlit Dashboard]
    Dashboard <--> FastAPI["FastAPI Backend :8001<br/>(patient_id-scoped)"]

    FastAPI --> LGA{LangGraph Agent}
    LGA --> IC[Intent Classifier — regex]
    IC --> RLogic{route_intent<br/>chart request → visualize<br/>needs only outside evidence → MCP<br/>everything else → the record}

    RLogic -- "patient-context intent" --> RPC[rag_retrieve]
    RLogic -- "general/drug-safety intent,<br/>or is_mcp_query" --> MCP[MCPToolManager<br/>MCP protocol, retry+backoff<br/>REST fallback: MCP_TRANSPORT=rest]
    RLogic -- "visualization intent" --> Viz[visualize]

    subgraph Ingestion
        JSON[Patient JSON / FHIR R4] --> Preproc[ClinicalPreprocessor]
        Preproc --> Chunk[DocumentChunker]
        Chunk --> Embed["Embed: bge-base-en-v1.5 (dense)<br/>+ SPLADE PP (sparse)"]
        Embed --> Qdrant[(Qdrant)]
        Preproc --> PSC[PatientStateCompiler] --> PS[(Immutable PatientState)]
    end

    RPC -- "primary" --> HR[HybridRetriever<br/>Qdrant dense+sparse+RRF]
    RPC -- "fallback, on exception" --> CTX[ContextRetriever<br/>in-memory, intent-strategy]
    RPC -.-> RGate{{"adaptive retry<br/>default: relaxed threshold, x1<br/>graded reformulate/abstain: off by default"}}
    Qdrant <--> HR
    PS --> CTX
    HR --> Reason[ClinicalReasoner<br/>bounded, cited reasoning]
    CTX --> Reason

    MCP <--> MCPServer["Medical MCP Server :8002<br/>get_medical_data (MedMCP): PubMed/OpenFDA/MedlinePlus/RxNav,<br/>circuit breaker per source<br/>render_clinical_viz (VizMCP)"]

    Reason --> Gen[generate_response]
    MCPServer --> Gen
    Viz --> Gen
    Gen --> Audit["audit_claims<br/>tier 1: citation IDs exist (always on)<br/>tier 2: NLI entailment (off by default)"]
    Audit -- failed, retries < 2 --> Gen
    Audit -- passed --> Response([Cited response])
    Audit -- retries exhausted --> Abstain([Fail-closed abstention]) --> Response
```

Full annotated diagrams (including the LangGraph state machine with its confidence-gated routing, adaptive retry, and bounded ReAct loop) live in [`docs/diagrams/LangGraph-Agent-Workflow.mmd`](docs/diagrams/LangGraph-Agent-Workflow.mmd). Design rationale: [`../../docs/adr/`](../../docs/adr/) (008–013). Cross-subsystem port map: [`../../docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md).

## Honest Status

| Layer | State |
|---|---|
| Deterministic pipeline (preprocessing → patient state → indexing → retrieval → reasoning) | ✅ **Implemented & tested** — 29/29 checks, see [Results](#results) |
| Hybrid retrieval (dense + sparse, RRF fusion) | ✅ **Implemented** — `src/retrieval/service.py`, tested |
| LangGraph agent (`src/agent/graph/`): routing, citation check | ✅ **Implemented & tested**: graph, routing and failure tests in `src/agent/tests/`, run end-to-end in the evaluation |
| Record agent, rag-v2 (`src/agent/record_agent.py`, `src/fhirdb/`) | ✅ **Implemented, tested and measured**, ⚠️ **opt-in**: needs `AGENT_V2=1` and an event table (`AGENT_V2_DB`). Measured through the evaluation runner, not through the FastAPI service |
| MCP internet retrieval (PubMed / OpenFDA / RxNav) | ✅ **Implemented & tested**: `mcps/`. MedlinePlus only builds a search link, it fetches nothing. Answer quality with MCP evidence is not measured |
| FHIR R4 ingestion | ✅ **Implemented**: `scripts/ingest_fhir_ndjson.py` indexed the MIMIC-IV demo (927,109 resources, 0 failed). The dashboard still uses the older JSON/Redis path |
| `src/agent/workflow.py` (older LangGraph DDx workflow) | ❌ **Superseded** by `src/agent/graph/workflow.py`, kept only because a test script still imports it |
| Rate limiting, audit logging, monitoring | ❌ **Not implemented** |
| Per-patient isolation | ✅ **Enforced**: `/chat` (`auto`) and chart requests return 422 without a `patient_id`, the retriever refuses an empty id, and 5,000 search tests found no other patient's record. ⚠️ There is no authentication, so nothing checks that the caller may see that patient |

This table is kept honest on purpose — see [`context.md`](context.md) for the full module-by-module breakdown, known bugs, and dead code, maintained as a living index rather than aspirational documentation. For the system-wide view (including DOC2FHIR) and the reasoning behind key architectural choices, see [`../../docs/SYSTEM_OVERVIEW.md`](../../docs/SYSTEM_OVERVIEW.md), [`../../docs/FAILURE_MODES.md`](../../docs/FAILURE_MODES.md), and [`../../docs/adr/`](../../docs/adr/).

## Key Technical Decisions

- **Manual RRF instead of Qdrant's native fusion API** — `qdrant-client==1.7.0` predates `Prefetch`/`FusionQuery`, so `HybridRetriever` (`src/retrieval/service.py`) implements Reciprocal Rank Fusion by hand over separate dense and `NamedSparseVector` sparse queries.
- **SPLADE sparse + BGE dense, not dense-only** — sparse vectors (`prithivida/Splade_PP_en_v1`) catch exact clinical terms (drug names, lab codes) that dense embeddings alone under-rank; fused via RRF rather than either search running alone.
- **Routing asks what evidence the question needs.** `classify_intent` decides separately whether a question needs the patient record and whether it needs outside evidence (drug label, interaction, literature, guideline). Outside-only questions go to MedMCP, record questions to the record, and mixed ones to the record first. An earlier confidence gate (0.70) could never be reached and was removed. The outside-evidence detector is a list of patterns: 75% right on one split of 24 questions it had not seen.
- **Two-path retrieval with automatic fallback** — `retrieve_patient_context` tries `HybridRetriever` (Qdrant, primary) first; on any exception it falls back to `ContextRetriever`, a separate in-memory, intent-strategy-based retriever driven by the compiled `PatientState` rather than vector search. Both paths converge on the same `EncounterGroup` shape before reasoning, so a Qdrant outage degrades retrieval quality instead of taking the agent down.
- **Citation audit as a graph node, not a prompt instruction** — `audit_claims` structurally checks each claim's `source_node_ids` against the IDs actually present in the retrieved `encounter_groups`, and can force a bounded regeneration (max 2 retries), rather than relying on the LLM to self-police citations.
- **Deterministic reasoning is intentionally bounded** — `ClinicalReasoner` never calls out to general medical knowledge; it only reasons over documents it was actually given. External medical knowledge only enters through the explicit, separately-routed MCP path.

## Results

Tested once on 2026-12-16 on 200 unseen FHIRPath-QA questions over 100 de-identified patients (MIMIC-IV demo on FHIR), after both systems were frozen. Both used MedGemma 2 26B-A4B (Q6_K) on 2x T4.

| | Baseline | rag-v2 (`AGENT_V2=1`) |
|---|---|---|
| Correct, frozen automatic score | 77 (38.5%) | **158 (79.0%, 95% CI 73 to 84)** |
| Correct, after reading all 400 answers (not blind) | 88 (44.0%) | 159 (79.5%) |
| Confident wrong answers, frozen automatic score | 102 (51.0%) | **15 (7.5%)** |
| False-premise questions declined | 17 of 27 | **24 of 27** |
| Time per question, P50 / P95 (2 at a time) | 12.5 s / 23.2 s | **5.3 s / 18.4 s** |

Search on its own was tested separately: recall@5 rose from 0.418 to 0.584 on 143 held-out questions. Search is not what raised answer accuracy.

Full report, limits and what may be claimed: [`../../docs/RAG_EVAL_REPORT_2026-12-16.md`](../../docs/RAG_EVAL_REPORT_2026-12-16.md). Every question, step by step: [`../../docs/clinical-rag-console/index.html`](../../docs/clinical-rag-console/index.html).

**Older numbers, superseded.** The reports in [`results/`](results/) from June 2026 (faithfulness 1.000, hallucination 0.000, recall@10 1.000) came from a 10-document corpus. They do not show how the system performs and should not be quoted.

## Quick Start

```bash
# 1. Start infrastructure (Qdrant + optional HAPI FHIR)
docker-compose up -d

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env   # set FHIR_DB_PASSWORD before starting HAPI FHIR

# 4. Verify infrastructure
python scripts/verify_infra.py

# 5. Launch everything (Qdrant, LLM backend, FastAPI, MCP server)
./launch.sh --local        # llama.cpp MedGemma 4B, local GPU
# or: ./launch.sh --lightning   # MedGemma 27B via Lightning AI (remote)

# 6. Launch the dashboard
./launch_dashboard.sh      # http://localhost:8511
```

## Using the System

```python
from src.retrieval.service import HybridRetriever

retriever = HybridRetriever()
results = retriever.search(
    patient_id="patient-123",
    query="elevated glucose levels",
    limit=5,
)

for ctx in results:
    print(ctx.anchor_content, ctx.score)
```

Or via the FastAPI backend directly:

```bash
curl -X POST http://localhost:8001/chat \
  -H "Content-Type: application/json" \
  -d '{"query": "What was the treatment progression?", "mode": "auto", "patient_id": "patient-123"}'
```

`ChatRequest` (`src/api/FastAPI_Backend.py`) takes `query`, `patient_id` (required in `auto` mode, 422 otherwise), `history`, `mode` (`"auto"`, the default, or `"mcp"`), `score_threshold`, `top_k`, and `temperature`. `FastAPI_Backend.py` also exposes `/health`, `/ingest`, and `/patient/{patient_id}` (the last takes `patient_id` as a path parameter, for direct Redis lookup — unrelated to `/chat`).

## Project Structure

```
ai/src/ai/
├── docker-compose.yml       # Qdrant + HAPI FHIR
├── launch.sh                 # Full stack launcher (--local | --lightning)
├── src/
│   ├── shared/                # Config, DB clients, Pydantic models
│   ├── ingestion/              # Preprocessing, patient-state compilation, Qdrant indexing
│   ├── retrieval/               # HybridRetriever, query understanding, context assembly
│   ├── agent/
│   │   └── graph/                 # Active LangGraph agent (state, nodes, workflow)
│   ├── api/                    # FastAPI_Backend.py (active)
│   └── ui/                     # Streamlit dashboard
├── mcps/                     # MCP server: PubMed / OpenFDA / MedlinePlus adapters
├── scripts/                  # Validation, evaluation, and seeding scripts
├── docs/diagrams/            # Mermaid architecture + agent-workflow diagrams
├── results/                  # Dated benchmark reports
└── context.md                 # Full module-by-module index, kept current by hand
```

**Also in this directory:** [`LAUNCH.md`](LAUNCH.md) (step-by-step launch instructions), [`API.md`](API.md) (full API reference). **In `docs/`:** [`ui-usage-guide.md`](docs/ui-usage-guide.md) (the real 3-tab dashboard), [`data-reference.md`](docs/data-reference.md) (input JSON format + internal model attributes), [`component_diagram.md`](docs/component_diagram.md) (deployment/connection diagram), [`vision-support.md`](docs/vision-support.md) (image/vision capability). System-wide docs spanning both AI subsystems live in [`../../docs/`](../../docs/) — see the full documentation map in [`../../README.md`](../../README.md).

## Testing

```bash
# 29 deterministic pipeline checks (needs only pydantic; see ../../requirements-test.txt)
PYTHONPATH=$PWD python3 scripts/validate_system.py

# MCP internet-retrieval flow
PYTHONPATH=$PWD python3 test_mcp_flow.py

# Retrieval / ingestion / DDx (see context.md §10 for the full matrix and prerequisites)
python scripts/test_retrieval.py
python scripts/test_ingestion.py
python scripts/test_ddx.py        # requires a running LLM backend
```

```bash
# Agent graph, record agent, event tables and evaluation scorers
PYTHONPATH=$PWD python3 -m pytest src/agent/tests src/fhirdb/tests eval/tests
```

## Roadmap

- [ ] Fix the record agent's answer check: it blocked a right answer in 10 of its 42 misses (needs a new unseen test set)
- [ ] Say so when a question names a patient other than the open one
- [ ] Serve rag-v2 through the FastAPI service and measure it there
- [ ] MCP-1: deterministic vitals-chart tool from FHIR Observation arrays
- [ ] PII-scrubbing sub-agent for internet search queries
- [ ] Rate limiting, audit logging, monitoring

See [`context.md §11`](context.md) for the complete, unfiltered backlog.
