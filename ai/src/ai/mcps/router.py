import logging
import os
import json
from typing import Annotated, TypedDict, Union, List, Dict, Optional
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from dotenv import load_dotenv

load_dotenv()

from adapters.pubmed import search_pubmed, search_pubmed_interactions
from adapters.openfda import get_drug_interactions
from adapters.medlineplus import search_medlineplus
from adapters.circuit_breaker import CircuitBreaker, CircuitOpenError
from adapters.timeouts import llm_timeout_s, llm_max_retries

logger = logging.getLogger(__name__)

# One breaker per external source,  an outage on one (e.g. PubMed) should not
# affect calls to another (e.g. MedlinePlus).
_pubmed_breaker = CircuitBreaker("pubmed", failure_threshold=3, reset_timeout_sec=60.0)
_medlineplus_breaker = CircuitBreaker("medlineplus", failure_threshold=3, reset_timeout_sec=60.0)
_openfda_breaker = CircuitBreaker("openfda", failure_threshold=3, reset_timeout_sec=60.0)

class GraphState(TypedDict):
    query: str
    classification: str
    entities: List[str]
    raw_data: List[Dict[str, str]]
    structured_response: Optional[Dict]
    conflicts: List[str]
    error: Optional[str]
    # Failures and fallbacks on this request (LR-B08), returned to the agent
    # in RetrievalDataSchema so it can record them.
    errors: List[str]
    fallbacks: List[str]

CATEGORIES = {
    "A": "General Medical Query",
    "B": "Reference Ranges",
    "C": "Drug Interactions",
    "D": "Treatment Guidelines",
    "E": "Differential Diagnosis",
    "F": "Patient Education",
    "G": "Insufficient Evidence / Off-topic / Harmful"
}

# LLM setup. Local endpoint by default (ADR-008: no patient-derived text leaves the
# host). Groq is an explicit opt-in: MEDMCP_USE_GROQ=true AND GROQ_API_KEY set.
LOCAL_DEFAULT_BASE = "http://localhost:8000/v1"  # same server as config.llamacpp_base_url


def groq_opted_in() -> bool:
    return os.getenv("MEDMCP_USE_GROQ", "").strip().lower() in ("1", "true", "yes", "on")


llm_api_key = os.getenv("LLAMACPP_API_KEY", "sk-no-token")
llm_base_url = os.getenv("LLAMACPP_API_BASE")
llm_model = os.getenv("MODEL_NAME", "medgemma-1.5-4b-it-Q6_K.gguf")
# Evaluation controls: same temperature/seed as the agent's LLM calls.
llm_temperature = float(os.getenv("MCP_LLM_TEMPERATURE", "0.1"))
llm_seed = os.getenv("MCP_LLM_SEED")

if os.getenv("EVAL_MODE", "").strip().lower() in ("1", "true", "yes", "on") and not llm_base_url:
    # During an eval every LLM call must reach the one inference server under
    # test; a hosted fallback would silently change the model.
    raise RuntimeError("EVAL_MODE requires LLAMACPP_API_BASE; the Groq fallback is disabled during evaluation")


def build_llm():
    if not llm_base_url and groq_opted_in() and os.getenv("GROQ_API_KEY"):
        logger.warning("MEDMCP_USE_GROQ is set: router prompts (query, drug and condition terms) go to Groq")
        from langchain_groq import ChatGroq
        return ChatGroq(model="llama-3.3-70b-versatile", api_key=os.getenv("GROQ_API_KEY"),
                        timeout=llm_timeout_s(), max_retries=llm_max_retries())
    # Explicit timeout and retry cap (the SDK default is 600 s with retries).
    return ChatOpenAI(
        model=llm_model,
        openai_api_key=llm_api_key,
        openai_api_base=llm_base_url or LOCAL_DEFAULT_BASE,
        temperature=llm_temperature,
        timeout=llm_timeout_s(),
        max_retries=llm_max_retries(),
        **({"seed": int(llm_seed)} if llm_seed else {}),
    )


llm = build_llm()

async def guardrail_node(state: GraphState):
    q = state["query"].lower()
    for k in ["homeopathy", "chakra", "crystal healing"]:
        if k in q: return {"classification": "G", "error": f"Guardrail: {k}"}
    return {"error": None}

async def classification_node(state: GraphState):
    if state.get("classification") == "G" or not llm: return {}
    
    prompt = (
        "You are an expert medical search optimizer. Analyze the query and extract precise search parameters.\n"
        "1. Classify the query into ONE category (A-G).\n"
        "2. Extract 'search_keywords': A list of 2-3 specific medical terms for PubMed search. Avoid natural language.\n"
        "3. Rewrite the query into an 'optimized_query' string suitable for broad medical search engines.\n"
        "4. Extract 'drug_names': A list of generic drug names if this is an interaction query.\n\n"
        "Categories:\n"
        "A: General Medical\n"
        "B: Reference Ranges\n"
        "C: Drug Interactions\n"
        "D: Clinical Guidelines\n"
        "E: Differential Diagnosis\n"
        "F: Patient Education\n"
        "G: Harmful / Pseudoseince\n\n"
        f"Query: {state['query']}\n\n"
        "Respond in strict JSON format:\n"
        "{\n"
        '  "classification": "Letter",\n'
        '  "search_keywords": ["term1", "term2"],\n'
        '  "optimized_query": "medical condition treatment guidelines",\n'
        '  "drug_names": []\n'
        "}"
    )
    try:
        res = llm.invoke([SystemMessage(content="You are a medical classifier."), HumanMessage(content=prompt)])
        import re
        m = re.search(r'\{.*\}', res.content or "", re.DOTALL)
        data = json.loads(m.group(0)) if m else {}
        classification = str(data.get("classification") or "").strip().upper()[:1]
        defaulted = None
        if classification not in "ABCDEFG" or not classification:
            # A silent "A" sent drug-interaction (C) questions down the wrong tools, and
            # the miss showed up as a tool failure instead (RAG audit A11).
            defaulted = ("classifier returned no JSON" if not m else
                         f"classifier returned classification {data.get('classification')!r}") + "; defaulted to A"
            logger.warning(defaulted)
            classification = "A"
        # Use drug_names for Class C, otherwise search_keywords
        entities = data.get("drug_names", []) if classification == "C" else data.get("search_keywords", [])

        out = {
            "classification": classification,
            "entities": entities,
            "query": data.get("optimized_query", state["query"]) # Updated query for downstream use
        }
        if defaulted:
            out["fallbacks"] = list(state.get("fallbacks") or []) + [defaulted]
        return out
    except Exception as e:
        # Still stops the flow (classification "G"), but as a recorded error,
        # not as a guardrail block the agent would answer from.
        msg = f"Classification Error: {type(e).__name__}: {e}"
        logger.error(msg)
        return {"classification": "G", "error": msg, "errors": list(state.get("errors") or []) + [msg]}

async def summarizer_node(state: GraphState):
    """
    Summarizes specific content for each retrieved link relative to the original query.
    """
    raw_data = state.get("raw_data", [])
    if not raw_data: return {}

    query = state["query"]
    
    # Process only items that have substantial content (skip simple link placeholders if they have no abstract)
    # We'll enable parallel summarization if needed, but for now sequential is safer for rate limits
    processed_data = []
    fallbacks = list(state.get("fallbacks") or [])

    for item in raw_data:
        content = item.get("content", "")
        # Skip if content is very short or just a title
        if len(content) < 100:
            processed_data.append(item)
            continue
            
        prompt = (
            f"Summarize the following medical content in 2-3 sentences, specifically addressing the query: '{query}'.\n"
            "Focus on clinical findings, guidelines, or recommendations.\n\n"
            f"Content:\n{content[:4000]}" # Truncate to avoid context limits
        )
        
        try:
             # Fast summarization
            res = llm.invoke([SystemMessage(content="You are a medical summarizer."), HumanMessage(content=prompt)])
            summary = res.content.strip()
            item["summary"] = summary
            # We treat the 'summary' as the new display content, but keep original full content in 'full_text' if needed
            # For the UI, we might want to show the summary. 
            # Let's append the summary to the content for visibility.
            item["content"] = f"**Summary:** {summary}\n\n**Source Detail:**\n{content}"
        except Exception as e:
            # If summarization fails, keep original, and say so.
            msg = f"summary failed ({type(e).__name__}: {e}), kept the original content"
            logger.warning(msg)
            fallbacks.append(msg)

        processed_data.append(item)

    return {"raw_data": processed_data, "fallbacks": fallbacks}

async def _search_pubmed_safe(query: str, max_results: int, notes: Optional[list] = None) -> list:
    """Breaker-guarded PubMed call. Returns [] on failure or an open
    circuit,  degrades this source gracefully instead of raising and
    aborting the whole retrieval. A skipped source is added to notes."""
    try:
        return await _pubmed_breaker.call(search_pubmed, query, max_results=max_results)
    except CircuitOpenError:
        logger.warning("PubMed circuit open,  skipping this source for now")
        if notes is not None:
            notes.append("PubMed skipped: circuit open")
        return []
    except Exception as e:
        logger.error(f"PubMed search failed: {type(e).__name__}: {e}")
        if notes is not None:
            notes.append(f"PubMed skipped: {type(e).__name__}: {e}")
        return []


async def _search_medlineplus_safe(query: str, notes: Optional[list] = None) -> list:
    try:
        return await _medlineplus_breaker.call(search_medlineplus, query)
    except CircuitOpenError:
        logger.warning("MedlinePlus circuit open,  skipping this source for now")
        if notes is not None:
            notes.append("MedlinePlus skipped: circuit open")
        return []
    except Exception as e:
        logger.error(f"MedlinePlus search failed: {type(e).__name__}: {e}")
        if notes is not None:
            notes.append(f"MedlinePlus skipped: {type(e).__name__}: {e}")
        return []


async def retriever_node(state: GraphState):
    c = state["classification"]
    q = state["query"]
    entities = state.get("entities", [])
    if c == "G": return {}
    raw_data = []
    notes: List[str] = []

    # Each source below is individually guarded,  an outage or open circuit
    # on one source degrades that source only, rather than the previous
    # behavior of one exception anywhere aborting the entire retrieval.
    if c in ["A", "D", "E", "F"]:
        # 1. PubMed Search
        search_query = " AND ".join(entities) if entities else q
        results = await _search_pubmed_safe(search_query, 5, notes)

        # Failures never reach here (the safe wrapper returns [] and the breaker
        # counts them); an empty list means "no results" and adds no evidence.
        found_pubmed = bool(results)
        for r in results:
            title = r.get("title", "")

            abstract = r.get("abstract", "") if isinstance(r, dict) else ""
            content = f"{title}\n\nAbstract: {abstract}" if abstract else title

            raw_data.append({
                "source": "PubMed",
                "content": content,
                "url": r.get("url", "") if isinstance(r, dict) else "",
                "pmid": r.get("pmid", "") if isinstance(r, dict) else "",
                "abstract": abstract
            })

        # 2. MedlinePlus Search (Parallel Resource)
        # Add if explicitly educational (F) or general (A), or as fallback
        if c in ["A", "F"] or not found_pubmed or len(raw_data) < 3:
            mpl_results = await _search_medlineplus_safe(q, notes)
            raw_data.extend([{"source": "NIH/MedlinePlus", **res} for res in mpl_results])

    elif c == "B":
        # Reference Ranges -> MedlinePlus is primary
        mpl_results = await _search_medlineplus_safe(q, notes)
        raw_data.extend([{"source": "NIH/MedlinePlus", **res} for res in mpl_results])

    elif c == "C":
        # 1. OpenFDA (Interactions)
        terms = entities if entities else [q]
        for term in terms:
            try:
                res = await _openfda_breaker.call(get_drug_interactions, term)
            except CircuitOpenError:
                logger.warning("OpenFDA circuit open,  skipping this source for now")
                notes.append("OpenFDA skipped: circuit open")
                continue
            except Exception as e:
                logger.error(f"OpenFDA lookup failed for '{term}': {type(e).__name__}: {e}")
                notes.append(f"OpenFDA skipped for '{term}': {type(e).__name__}: {e}")
                continue
            if isinstance(res, dict):
                raw_data.append({"source": "OpenFDA", "content": json.dumps(res)})

        # 2. PubMed Fallback for Interactions
        if not any(d["source"] == "OpenFDA" for d in raw_data) or len(terms) >= 2:
            pm_query = f"{terms[0]} AND {terms[1]} AND Drug Interactions" if len(terms) >= 2 else f"{terms[0]} interactions"
            pm_results = await _search_pubmed_safe(pm_query, 3, notes)
            for r in pm_results:
                 raw_data.append({"source": "PubMed Interaction", "content": str(r)})

    return {"raw_data": raw_data, "fallbacks": list(state.get("fallbacks") or []) + notes}

async def synthesizer_node(state: GraphState):
    if not state["raw_data"] or state["classification"] == "G": return {}
    prompt = (
        "Synthesize the following medical data into a structured response.\n"
        "FIELDS: clinical_summary, evidence_level, recommendation, confidence_score, references, warnings, notes\n"
        f"DATA:\n{json.dumps(state['raw_data'], indent=2)}\n\n"
        f"QUERY: {state['query']}\n"
        "JSON ONLY."
    )
    try:
        res = llm.invoke([SystemMessage(content="You are a medical synthesizer."), HumanMessage(content=prompt)])
        import re
        m = re.search(r'\{.*\}', res.content, re.DOTALL)
        return {"structured_response": json.loads(m.group(0))} if m else {"error": "Synthesis failed to produce JSON"}
    except Exception as e:
        return {"error": f"Synthesis Error: {str(e)}"}

async def validator_node(state: GraphState):
    if len(state["raw_data"]) < 2: return {}
    # Simplified validator to save tokens/time
    return {}

def get_medical_graph():
    workflow = StateGraph(GraphState)
    workflow.add_node("guardrail", guardrail_node)
    workflow.add_node("classifier", classification_node)
    workflow.add_node("retriever", retriever_node)
    workflow.add_node("summarizer", summarizer_node)
    
    workflow.set_entry_point("guardrail")
    workflow.add_conditional_edges("guardrail", lambda x: "end" if x.get("classification") == "G" else "continue", {"end": END, "continue": "classifier"})
    workflow.add_edge("classifier", "retriever")
    workflow.add_edge("retriever", "summarizer")
    workflow.add_edge("summarizer", END)
    return workflow.compile()

medical_app = get_medical_graph()

async def run_medical_flow(query: str) -> Dict:
    return await medical_app.ainvoke({"query": query, "classification": "", "raw_data": [], "structured_response": None,
                                      "conflicts": [], "error": None, "errors": [], "fallbacks": []})
