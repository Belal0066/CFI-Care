from pydantic_settings import BaseSettings
import os

from pydantic import ConfigDict, field_validator
from typing import Optional


class RetrieverConfig(BaseSettings):
    model_config = ConfigDict(extra="allow")

    # ---- Named Vectors ----
    dense_vector_name: str = "text-dense"
    sparse_vector_name: str = "text-sparse"

    # ---- Hybrid Search (Manual RRF) ----
    prefetch_multiplier: int = 2
    rrf_rank_constant: int = 60
    fusion_score_threshold: Optional[float] = None

    # ---- Dense-only Fallback ----
    dense_score_threshold: float = 0.60

    # ---- Limits ----
    default_top_k: int = 10
    agent_max_docs: int = 15

    # ---- Relevance gating (see ai/docs/SYSTEM_CARD.md, fix F1) ----
    # RRF scores are rank-based: with k=60 each list contributes at most
    # 1/61, so they carry no relevance meaning and no threshold on them is
    # principled. "dense_topk" takes the top-k resources after fusion and
    # gates sufficiency on the max dense cosine of those k (computed for
    # every fused hit, including sparse-only ones). "legacy_rrf_threshold"
    # keeps the old per-intent thresholds on RRF scores, only so the fix
    # can be measured before/after; do not use it for serving.
    retrieval_gating_mode: str = "dense_topk"

    @field_validator("retrieval_gating_mode")
    @classmethod
    def _gating_mode_is_safe(cls, value: str) -> str:
        # Serving must never gate on RRF scores (fix F1). The legacy mode is
        # only for an explicit eval run that measures the old behaviour.
        if value == "dense_topk":
            return value
        if value == "legacy_rrf_threshold":
            if os.getenv("EVAL_MODE", "").strip().lower() in ("1", "true", "yes"):
                return value
            raise ValueError(
                "retrieval_gating_mode=legacy_rrf_threshold gates on RRF scores "
                "and is allowed only with EVAL_MODE=1"
            )
        raise ValueError(f"unknown retrieval_gating_mode: {value!r}")
    retrieval_top_k: int = 5
    # "hybrid" (dense + sparse, RRF), "dense" or "sparse"; single-list modes
    # exist for the retrieval ablation (E002).
    retrieval_search_mode: str = "hybrid"
    # Dense cosine scale (bge-base-en-v1.5). Placeholder values: calibrate
    # on the dev split and record the ROC in ai/docs/EVAL.md.
    relevance_gate_threshold: float = 0.60
    relevance_gate_ambiguous_threshold: float = 0.50
    # A retry widens the search (k * multiplier, intent filter dropped)
    # instead of lowering a score bar.
    retry_top_k_multiplier: int = 2
    # Payload-flag filters per intent (src/retrieval/service.py). On FHIR
    # data these flags can exclude whole resource types; decided by the
    # retrieval study (fix F7): off by default, as in eval/configs/full.yaml
    # (the evaluated system); tests/test_config_defaults.py keeps them equal.
    intent_filter_enabled: bool = False

    # ---- Temporal ----
    temporal_window_days: int = 7
    summary_window_days: int = 30

    # ---- LLM Generation ----
    temperature_rag: float = 0.1
    temperature_chat: float = 0.7
    temperature_mcp: float = 0.1
    llm_timeout_seconds: int = 60
    llm_max_tokens_rag: int = 1024
    llm_max_tokens_chat: int = 5000
    # Evaluation controls (fix F3). When set, every LLM call in the graph
    # uses this temperature and seed instead of its per-call default.
    llm_temperature_override: Optional[float] = None
    llm_seed: Optional[int] = None

    # ---- Confidence Thresholds (Multi-Layer) ----
    retrieval_gatekeeper_threshold: float = 0.15
    generation_entropy_warning_threshold: float = 0.30

    # ---- Adaptive retrieval (bounded, deterministic,  no model call) ----
    # If the first retrieval pass scores below the gatekeeper threshold,
    # retry once with a relaxed threshold before proceeding to reasoning on
    # thin evidence. Hard-bounded by max_retrieval_retries; the decision to
    # retry and how to relax the threshold are both deterministic, not
    # model-controlled.
    max_retrieval_retries: int = 1
    retrieval_retry_threshold_factor: float = 0.5

    # ---- Graded retrieval evaluator (Corrective RAG-style grading) ----
    # On by default, as in eval/configs/full.yaml (the evaluated system); it
    # is what lets the relevance gate route to abstention. When off,
    # route_after_retrieval behaves exactly as the single-threshold retry above. When on, retrieval_avg_top3 is graded
    # into three bands instead of a binary check:
    #   >= retrieval_gatekeeper_threshold        -> sufficient
    #   >= retrieval_insufficient_threshold       -> ambiguous (model-
    #      and < retrieval_gatekeeper_threshold      controlled reformulation
    #                                                 retry,  the "Agentic
    #                                                 RAG" branch)
    #   <  retrieval_insufficient_threshold       -> insufficient (deterministic
    #                                                 corrective fallback, 
    #                                                 the "Corrective RAG"
    #                                                 branch)
    # retrieval_insufficient_threshold defaults to the same number the
    # existing retry already relaxes to (gatekeeper * retry_threshold_factor)
    # so grading and the pre-existing retry math stay consistent.
    graded_retrieval_evaluator_enabled: bool = True
    retrieval_insufficient_threshold: float = 0.075

    # ---- Bounded ReAct loop (MedMCP evidence-gathering only) ----
    # Off by default. Scoped deliberately to MedMCP's read-only external
    # lookups (get_medical_data),  never to patient-record reasoning, which
    # stays fully deterministic (ClinicalReasoner). See src/agent/react.py.
    mcp_react_loop_enabled: bool = False
    mcp_react_max_iterations: int = 3

    # ---- Confidence Weights for Unified Formula ----
    confidence_weight_routing: float = 0.15
    confidence_weight_retrieval: float = 0.25
    confidence_weight_generation: float = 0.30
    confidence_weight_validation: float = 0.30

    # ---- Overall confidence labels ----
    confidence_low_max: float = 0.50
    confidence_medium_max: float = 0.75

    # ---- Evidence Verification (semantic grounding, distinct from citation-ID audit) ----
    # Both default off: this is a new, unevaluated capability. Turn on
    # `semantic_verification_enabled` to compute NLI entailment scores in
    # shadow mode (logged via claim_verifications, not gating audit_passed).
    # Turn on `semantic_verification_gating_enabled` only after evaluating
    # verifier precision/recall against a held-out claim/evidence set.
    semantic_verification_enabled: bool = False
    semantic_verification_gating_enabled: bool = False
    nli_model_name: str = "cross-encoder/nli-deberta-v3-base"
    nli_entailment_threshold: float = 0.5


retriever_config = RetrieverConfig()
