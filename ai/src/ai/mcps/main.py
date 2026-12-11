from fastapi import FastAPI
from fastmcp import FastMCP
from typing import List, Optional
import uuid
from dotenv import load_dotenv

load_dotenv()

# Evaluation runs: block every outbound host outside EVAL_EGRESS_ALLOWLIST.
# egress_guard.py is copied next to this file in the eval image; outside
# EVAL_MODE it is a no-op, and its absence is fine.
import os
try:
    import egress_guard
    egress_guard.install()
except ImportError:
    if os.getenv("EVAL_MODE", "").strip().lower() in ("1", "true", "yes", "on"):
        raise

# Record/replay of PubMed/OpenFDA/RxNav responses (no-op unless
# MCP_HTTP_CACHE_DIR is set). Installed after the guard so cache misses that
# go live are still checked against the allowlist.
import http_cache
http_cache.install()

from schemas import RetrievalDataSchema, VizRenderRequest, VizRenderResponse
from router import run_medical_flow
from adapters.clinical_viz import render_chart

# Initialize FastMCP Server
mcp = FastMCP("Medical MCP")

async def medical_retrieval_logic(query: str) -> RetrievalDataSchema:
    """
    Pure retrieval logic: Classify and fetch data from internet sources.
    NO synthesis - just return raw data for MedGemma to reason about.
    """
    print(f"DEBUG: MCP Retrieving for query: {query}")
    result = await run_medical_flow(query)
    print(f"DEBUG: MCP Router result classification: {result.get('classification')}")
    
    classification = result.get("classification", "A")
    entities = result.get("entities", [])
    raw_data = result.get("raw_data", [])
    error = result.get("error")
    errors = list(result.get("errors") or [])
    fallbacks = list(result.get("fallbacks") or [])
    if not raw_data and classification != "G" and fallbacks:
        # Every source that was tried failed: that is an error, not "no results".
        errors.append("no evidence: every source tried failed (" + "; ".join(fallbacks) + ")")

    # Extract unique sources
    sources = list(set(item.get("source", "Unknown") for item in raw_data))
    
    if classification == "G":
        return RetrievalDataSchema(
            query=query,
            classification="G",
            entities=[],
            raw_data=[{"source": "Guardrail", "content": error or "Query blocked by safety guardrail"}],
            sources=["Guardrail"],
            errors=errors,
            fallbacks=fallbacks,
        )
    
    if not raw_data:
        return RetrievalDataSchema(
            query=query,
            classification=classification,
            entities=entities,
            raw_data=[{"source": "Error", "content": error or "No data retrieved"}],
            sources=["Error"],
            errors=errors,
            fallbacks=fallbacks,
        )
    
    return RetrievalDataSchema(
        query=query,
        classification=classification,
        entities=entities,
        raw_data=raw_data,
        sources=sources,
        errors=errors,
        fallbacks=fallbacks,
    )

@mcp.tool()
async def get_medical_data(query: str) -> RetrievalDataSchema:
    """
    Retrieves raw medical data from internet sources using LangGraph.
    Returns unprocessed data for clinical reasoning by MedGemma.
    """
    return await medical_retrieval_logic(query)


@mcp.tool()
async def render_clinical_viz(patient_data: list[dict], query: str) -> dict:
    """
    Generate a clinical visualization chart from patient observations.
    Normalizes the data with deterministic rules (an LLM normalizer is opt-in via VIZ_USE_GROQ_NORMALIZER), then renders with matplotlib/seaborn.
    Returns base64-encoded PNG image, text summary, and chart type.
    """
    return await render_chart(patient_data, query)


from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp._lifespan_manager():
        yield

# Initialize FastAPI App
app = FastAPI(lifespan=lifespan)

from pydantic import BaseModel

class QueryRequest(BaseModel):
    query: str

@app.get("/health")
async def health():
    """Liveness for launch.sh and run_session (it only says the server is up)."""
    return {
        "status": "ok",
        "http_cache_mode": os.getenv("MCP_HTTP_CACHE_MODE", "") if os.getenv("MCP_HTTP_CACHE_DIR") else "off",
    }


@app.post("/mcp/query", response_model=RetrievalDataSchema)
async def query_medical_mcp(request: QueryRequest):
    """Retrieve raw medical data from internet sources (no synthesis)"""
    return await medical_retrieval_logic(request.query)


@app.post("/mcp/viz/render", response_model=VizRenderResponse)
async def viz_render_endpoint(request: VizRenderRequest):
    """Generate clinical visualization chart from patient observations."""
    result = await render_chart(request.patient_data, request.query)
    return VizRenderResponse(**result)


# Mount FastMCP SSE handles at /mcp
# This enables the standard MCP protocol over SSE for VS Code.
# path="/sse" puts the stream at /mcp/sse, the URL the agent's MCP client
# (config.mcp_server_url) and the docs use; with path="/" it was served at
# /mcp/ and every protocol call to /mcp/sse returned 404.
mcp_app = mcp.http_app(transport="sse", path="/sse")
app.mount("/mcp", mcp_app)

if __name__ == "__main__":
    import uvicorn
    print("Starting MCP Server on port 8002...")
    print("MCP SSE endpoint available at: http://localhost:8002/mcp/sse")
    print("MCP Query endpoint available at: http://localhost:8002/mcp/query")
    print("MCP Viz Render endpoint available at: http://localhost:8002/mcp/viz/render")
    uvicorn.run(app, host="0.0.0.0", port=8002)
