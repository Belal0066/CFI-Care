import logging
from typing import Dict, Any
from langgraph.graph import StateGraph, END
from langchain_core.messages import AIMessage, HumanMessage
from src.agent.graph.state import ClinicalAgentState
from src.agent.graph.nodes import (
    classify_intent,
    retrieve_patient_context,
    reformulate_query,
    handle_insufficient_evidence,
    run_deterministic_reasoning,
    query_mcp,
    generate_response,
    audit_claims,
    generate_visualization,
    MAX_AUDIT_RETRIES,
)
from src.agent.confidence import (
    compute_overall_confidence,
    build_confidence_block,
)
from src.retrieval.config import retriever_config

logger = logging.getLogger(__name__)


def _compute_confidence(state: ClinicalAgentState) -> Dict[str, Any]:
    """
    Layer 4 → Unified: Compute overall_confidence and append the confidence
    block to the generated response text.
    """
    # No confidence block on abstentions or error strings: there is no
    # generated answer to be confident about (fix 0.3).
    if state.get("abstained") or state.get("generation_failed"):
        return {"overall_confidence": 0.0}

    routing_conf = state.get("intent_confidence", 0.0)
    retrieval_conf = state.get("retrieval_confidence", 0.0)
    generation_conf = state.get("generation_confidence", 0.0)
    validation_conf = state.get("validation_confidence")

    overall = compute_overall_confidence(
        routing=routing_conf,
        retrieval=retrieval_conf,
        generation=generation_conf,
        validation=validation_conf,
    )

    block = build_confidence_block(
        routing=routing_conf,
        retrieval=retrieval_conf,
        generation=generation_conf,
        validation=validation_conf,
        overall=overall,
    )

    # Append confidence block to the last message
    messages = state.get("messages", [])
    if messages:
        last_msg = messages[-1]
        if hasattr(last_msg, "content"):
            last_msg.content += block

    logger.info(
        f"Confidence: routing={routing_conf:.2f} retrieval={retrieval_conf:.2f} "
        f"generation={generation_conf:.2f} validation={validation_conf} "
        f"overall={overall:.2f}"
    )

    return {
        "overall_confidence": overall,
    }


workflow = StateGraph(ClinicalAgentState)

def _prepare_retrieval_retry(state: ClinicalAgentState) -> Dict[str, Any]:
    """
    Bounded adaptive retrieval: the first retrieval pass scored below the
    sufficiency gate (has_insufficient_data). Retry once with a relaxed
    threshold rather than proceeding to reasoning on thin evidence.

    Deliberately deterministic, not model-controlled: the retrieval score
    is already a sufficient signal to decide "try again, more broadly", 
    no LLM call is needed to make or act on that decision, and the retry
    count is a hard, code-enforced bound regardless of what any later
    model-assisted step might otherwise "want."
    """
    iterations = state.get("retrieval_iterations", 0) + 1
    if retriever_config.retrieval_gating_mode == "dense_topk":
        # A cosine gate is a relevance judgement, so lowering it would just
        # accept weaker evidence. Search wider instead: more resources and no
        # intent filter (which can exclude whole FHIR resource types).
        current_k = state.get("retrieval_top_k") or retriever_config.retrieval_top_k
        widened_k = current_k * retriever_config.retry_top_k_multiplier
        logger.info(
            f"Retrieval insufficient (retry {iterations}/{retriever_config.max_retrieval_retries}),  "
            f"widening top-k {current_k} -> {widened_k}, intent filter off"
        )
        return {
            "retrieval_iterations": iterations,
            "retrieval_top_k": widened_k,
            "retrieval_use_intent_filter": False,
        }
    current_threshold = state.get("retrieval_threshold", retriever_config.retrieval_gatekeeper_threshold)
    relaxed_threshold = current_threshold * retriever_config.retrieval_retry_threshold_factor
    logger.info(
        f"Retrieval insufficient (retry {iterations}/{retriever_config.max_retrieval_retries}),  "
        f"relaxing threshold {current_threshold:.3f} -> {relaxed_threshold:.3f}"
    )
    return {"retrieval_iterations": iterations, "retrieval_threshold": relaxed_threshold}


workflow.add_node("classify", classify_intent)
workflow.add_node("rag_retrieve", retrieve_patient_context)
workflow.add_node("retry_retrieval", _prepare_retrieval_retry)
workflow.add_node("reformulate_query", reformulate_query)
workflow.add_node("handle_insufficient_evidence", handle_insufficient_evidence)
workflow.add_node("reason", run_deterministic_reasoning)
workflow.add_node("mcp_search", query_mcp)
workflow.add_node("visualize", generate_visualization)
workflow.add_node("generate", generate_response)
workflow.add_node("audit_claims", audit_claims)
workflow.add_node("compute_confidence", _compute_confidence)


def _record_agent(state: ClinicalAgentState) -> Dict[str, Any]:
    """rag-v2 (AGENT_V2=1): bounded ReAct planner over the patient-bound typed tools, then the
    deterministic evidence verifier (src/agent/record_agent.py). Replaces retrieve -> reason ->
    generate -> audit for record questions; MedMCP and VizMCP routes are unchanged."""
    from src.agent.record_agent import run_for
    from src.agent.graph.nodes import _user_query
    res = run_for(state.get("patient_id"), _user_query(state))
    upd: Dict[str, Any] = {"record_agent_result": res, "abstained": res["abstained"],
                           "abstain_reason": res.get("abstain_reason"),
                           "messages": list(state.get("messages") or []) + [AIMessage(content=res["answer"])]}
    if res.get("error"):
        upd["errors"] = list(state.get("errors") or []) + [
            {"node": "record_agent", "type": "ValueError", "message": res["error"][:500]}]
    return upd


workflow.add_node("record_agent", _record_agent)
workflow.add_edge("record_agent", END)

# Define Logic
workflow.set_entry_point("classify")

def route_intent(state):
    """
    Route based on 'mode' flag (Manual Toggle) or the question itself (Auto).

    Priorities:
    1. mode == 'chat'  -> Skip retrieval, go to Generate
    2. mode == 'local' -> Force Local RAG
    3. mode == 'mcp'   -> Force External MCP
    4. mode == 'auto'  -> evidence_route set by classify_intent

    In auto mode two questions are asked separately (fix 1.2): does the
    question need the patient record, and does it need external evidence
    (drug label, interaction, literature, guideline wording)? A question that
    needs only external evidence goes to MedMCP; one that needs both goes
    through the record first and reaches MedMCP after reasoning
    (route_after_reason); everything else is answered from the record. The
    old gate on a pattern-fraction "confidence" (0.70, unreachable) is gone.
    """
    mode = state.get("mode", "auto")
    from src.agent.record_agent import enabled as _agent_v2

    if mode == "chat":
        return "generate"
    if mode == "local":
        return "record_agent" if _agent_v2() else "rag_retrieve"
    if mode == "mcp":
        return "mcp_search"

    if state.get("intent") == "visualization" or state.get("evidence_route") == "visualization":
        return "visualize"

    if state.get("is_mcp_query", False) or state.get("evidence_route") == "external":
        return "mcp_search"

    return "record_agent" if _agent_v2() else "rag_retrieve"

workflow.add_conditional_edges(
    "classify",
    route_intent,
    {
        "record_agent": "record_agent",
        "rag_retrieve": "rag_retrieve",
        "mcp_search": "mcp_search",
        "visualize": "visualize",
        "generate": "generate"
    }
)

# RAG Path,  bounded adaptive retry before reasoning on insufficient evidence
def route_after_retrieval(state):
    """
    When retriever_config.graded_retrieval_evaluator_enabled is off
    (default), this is the plain single-threshold retry: unchanged from
    before.

    When on, retrieval_grade (set by _grade_retrieval in nodes.py) selects
    among three branches: proceed (sufficient), a model-controlled
    reformulation retry (ambiguous,  the "Agentic RAG" branch), or a
    deterministic corrective fallback (insufficient,  the "Corrective RAG"
    branch). Both branches remain bounded by the same
    retrieval_iterations / max_retrieval_retries counter as the plain path.
    """
    if not retriever_config.graded_retrieval_evaluator_enabled:
        if (
            state.get("has_insufficient_data", False)
            and state.get("retrieval_iterations", 0) < retriever_config.max_retrieval_retries
        ):
            return "retry_retrieval"
        return "reason"

    grade = state.get("retrieval_grade")
    iterations = state.get("retrieval_iterations", 0)

    if grade == "insufficient":
        return "handle_insufficient_evidence"
    if grade == "ambiguous" and iterations < retriever_config.max_retrieval_retries:
        return "reformulate_query"
    return "reason"


workflow.add_conditional_edges(
    "rag_retrieve",
    route_after_retrieval,
    {
        "retry_retrieval": "retry_retrieval",
        "reformulate_query": "reformulate_query",
        "handle_insufficient_evidence": "handle_insufficient_evidence",
        "reason": "reason",
    },
)
workflow.add_edge("retry_retrieval", "rag_retrieve")
workflow.add_edge("reformulate_query", "rag_retrieve")


def route_after_insufficient_evidence(state):
    """Deterministic dispatch after the Corrective-RAG fallback decision."""
    if state.get("general_knowledge_fallback", False):
        return "mcp_search"
    return "abstain"


def route_after_reason(state):
    """After clinical reasoning, go to MCP for external evidence if the question needs it."""
    if state.get("needs_drug_check", False) or state.get("needs_external_evidence", False):
        logger.info("external evidence needed,  routing reason → mcp_search")
        return "mcp_search"
    return "generate"


workflow.add_conditional_edges(
    "reason",
    route_after_reason,
    {"mcp_search": "mcp_search", "generate": "generate"},
)

# MCP Path
workflow.add_edge("mcp_search", "generate")

# Visualization Path
workflow.add_edge("visualize", "generate")

# Audit Path,  self-correction loop after generation
workflow.add_edge("generate", "audit_claims")


def route_after_audit(state):
    """Route back to generate for correction on audit failure, up to MAX_AUDIT_RETRIES.
    If the retry budget is exhausted without passing, fail closed instead of
    returning a response whose claims never verified against evidence."""
    if state.get("audit_passed", True):
        logger.info("Audit passed,  computing confidence")
        return "compute_confidence"

    retries = state.get("audit_retry_count", 0)
    if retries < MAX_AUDIT_RETRIES:
        logger.info(f"Audit failed,  retry {retries + 1}/{MAX_AUDIT_RETRIES}")
        return "retry_generate"

    logger.warning(f"Audit failed after {MAX_AUDIT_RETRIES} retries,  abstaining rather than returning unverified content")
    return "abstain"


ABSTENTION_MESSAGES = {
    "no_matching_patient_data": (
        "I couldn't find relevant data in this patient's record for that "
        "question. Please rephrase the question or consult the full chart."
    ),
    "default": (
        "I don't have enough verified evidence in this patient's record to "
        "answer that confidently. Please rephrase the question or consult "
        "the full chart."
    ),
}


def _abstain_on_failed_audit(state: ClinicalAgentState) -> Dict[str, Any]:
    """
    Fail-closed exit, reached from two places: the self-correction loop
    exhausting its retry budget without the audit passing, or the graded
    retrieval evaluator's Corrective-RAG branch finding no relevant patient
    data at all with no general-knowledge fallback available. One
    mechanism, one node,  the message varies by reason rather than
    duplicating the abstention machinery.
    """
    reason = state.get("abstain_reason") or "default"
    abstention = ABSTENTION_MESSAGES.get(reason, ABSTENTION_MESSAGES["default"])
    # Never overwrite the user's question (on the retrieval-gate path it is
    # messages[-1]; LR-B08). Keep history up to this turn's question, drop an
    # unverified answer from a failed audit, and append the abstention.
    history = list(state.get("messages") or [])
    last_human = max((i for i, m in enumerate(history) if isinstance(m, HumanMessage)), default=-1)
    messages = history[: last_human + 1] + [AIMessage(content=abstention)]
    return {"abstained": True, "messages": messages}


workflow.add_node("abstain", _abstain_on_failed_audit)

workflow.add_conditional_edges(
    "audit_claims",
    route_after_audit,
    {
        "retry_generate": "generate",
        "compute_confidence": "compute_confidence",
        "abstain": "abstain",
    }
)

workflow.add_conditional_edges(
    "handle_insufficient_evidence",
    route_after_insufficient_evidence,
    {"mcp_search": "mcp_search", "abstain": "abstain"},
)

workflow.add_edge("abstain", "compute_confidence")
workflow.add_edge("compute_confidence", END)

app = workflow.compile()
