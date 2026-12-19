# Clinical AI System,  Component Diagram

> **Purpose:** High-level component diagram showing deployment boundaries, containers, and connections. Updated with dual LLM backend support (local 4B + Lightning AI 27B).

---

## Deployment Architecture

> A condensed version of this diagram, with LangGraph routing/audit-loop detail added, is adapted into [ai/README.md](../../../README.md)'s Clinical AI System section,  this file remains the full deployment/config reference.

<p align="center"><a href="../../../docs/img/deployment.png"><img src="../../../docs/img/deployment.png" alt="Processes and ports of the Clinical AI System and DOC2FHIR, with their external and opt-in dependencies" width="880"></a></p>

*Source: [`deployment.dot`](../../../docs/img/deployment.dot). Click the image for full size.*

See [ADR-012](../../../docs/adr/012-mcp-protocol-adoption.md) for the protocol-client migration and [ADR-013](../../../docs/adr/013-per-source-circuit-breakers-medmcp.md) for the circuit breakers,  both apply to the Agentic Graph's MCP path only; `FastAPI_Backend.py`'s own direct calls for explicit `mode=mcp` requests were not part of that migration and still use the original REST endpoints.

---

## Backend Selection

<p align="center"><a href="../../../docs/img/component-diagram-2.png"><img src="../../../docs/img/component-diagram-2.png" alt="Backend Selection, diagram" width="604"></a></p>

*Source: [`component-diagram-2.dot`](../../../docs/img/component-diagram-2.dot). Click the image for full size.*

---

## Connection Map

| Caller | Callee | Protocol | Port | Backend-Dependent? |
|--------|--------|----------|------|--------------------|
| FastAPI Backend | LLM (local or Lightning) | HTTP POST | 8000 or remote | Yes,  URL changes |
| Agent Graph | LLM (local or Lightning) | HTTP POST | 8000 or remote | Yes,  URL changes |
| FastAPI Backend | Qdrant | gRPC/HTTP | 6333 | No |
| FastAPI Backend | Redis Cloud | Redis protocol | 19534 | No |
| FastAPI Backend | MedMCP / VizMCP | HTTP POST (REST, not migrated) | 8002 | No |
| Agent Graph | MedMCP / VizMCP | MCP protocol (SSE), retry+backoff; `MCP_TRANSPORT=rest` fallback,  [ADR-012](../../../docs/adr/012-mcp-protocol-adoption.md) | 8002 | No |
| MedMCP | PubMed | HTTPS, circuit breaker,  [ADR-013](../../../docs/adr/013-per-source-circuit-breakers-medmcp.md) | 443 | No |
| MedMCP | OpenFDA | HTTPS, circuit breaker | 443 | No |
| MedMCP | Groq (off unless `MEDMCP_USE_GROQ=true`) | HTTPS | 443 | No |
| MedMCP | RxNorm | HTTPS | 443 | No |
| MedMCP | MedlinePlus | HTTPS, circuit breaker | 443 | No |
| dashboard.py | Agent Graph | in-process |,  | No |
| dashboard.py | Deterministic Pipeline | in-process |,  | No |
| streamlit_rag_app.py | FastAPI Backend | HTTP SSE | 8001 | No |

---

## Routing Logic

```
launch.sh --local
  → LLM_BACKEND=local
  → Start llama.cpp on port 8000
  → FastAPI uses http://localhost:8000/v1
  → Agent Graph uses http://localhost:8000/v1

launch.sh --lightning
  → LLM_BACKEND=lightning
  → Skip local llama.cpp
  → FastAPI uses https://<studio>/v1
  → Agent Graph uses https://<studio>/v1
  → Verify connectivity to Lightning AI health endpoint
```

---

## Key Configuration

| Env Var | Default | Used When |
|---------|---------|-----------|
| `LLM_BACKEND` | `local` | Always,  selects active backend |
| `LLAMACPP_BASE_URL` | `http://localhost:8000` | `LLM_BACKEND=local` |
| `LLAMACPP_MODEL` | `medgemma-1.5-4b-it-Q6_K.gguf` | `LLM_BACKEND=local` |
| `LIGHTNING_BASE_URL` | `""` | `LLM_BACKEND=lightning` |
| `LIGHTNING_MODEL_NAME` | `google/medgemma-27b-it` | `LLM_BACKEND=lightning` |
| `LIGHTNING_ACCESS_TOKEN` | `""` | `LLM_BACKEND=lightning` (only if port is Private) |

The `InfraConfig` singleton (`src/shared/config.py`) exposes:
- `config.active_llm_base_url`,  resolves to the correct URL
- `config.active_llm_model`,  resolves to the correct model name
- `config.active_llm_api_key`,  resolves to the correct API key
