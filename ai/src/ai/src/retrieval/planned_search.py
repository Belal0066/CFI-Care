"""
Planned top-k retrieval (rag-v2): the deterministic QueryPlan narrows and re-orders the hybrid search.

  1. filter by resource type and date range (each optional), on top of the patient filter;
  2. back-fill from the unfiltered search when the filtered one returns fewer than k records,
     so a wrong filter can never empty the context;
  3. concept boost: records whose text names a planned concept move to the front (stable);
  4. order: for "last"/"first" questions, the concept-matched records are sorted by date.
  (optional) rerank: a cross-encoder re-scores the pool before steps 3 and 4 (which keep its order).

Every step can be switched off, so each one's effect is measured on its own (eval/retrieval_wins.py).
"""
from __future__ import annotations

from typing import Iterable, Optional

from qdrant_client.models import FieldCondition, MatchAny, Range

from src.retrieval.query_plan import QueryPlan

ALL_STEPS = ("types", "dates", "concepts", "order")


class CrossEncoderReranker:
    """fastembed cross-encoder over each record's text (truncated by the model)."""

    def __init__(self, model_name: str, cache_dir: Optional[str] = None, max_chars: int = 1500):
        from fastembed.rerank.cross_encoder import TextCrossEncoder
        self.model = TextCrossEncoder(model_name=model_name, cache_dir=cache_dir)
        self.max_chars = max_chars

    def order(self, query: str, groups: list) -> list:
        if not groups:
            return groups
        docs = [" ".join((c.anchor_content or "") for c in g.chunks)[: self.max_chars] for g in groups]
        scores = list(self.model.rerank(query, docs))
        return [g for _, g in sorted(zip(scores, groups), key=lambda t: -t[0])]


def plan_filters(p: QueryPlan, steps: Iterable[str]) -> list:
    steps = set(steps)
    must = []
    if "types" in steps and p.resource_types:
        must.append(FieldCondition(key="resource_type", match=MatchAny(any=p.resource_types)))
    if "dates" in steps and (p.date_from is not None or p.date_to is not None):
        must.append(FieldCondition(key="date_unix", range=Range(gte=p.date_from, lt=p.date_to)))
    return must


def _group_text(g) -> str:
    return " ".join((c.anchor_content or "") for c in g.chunks).casefold()


def _group_date(g) -> float:
    return max((c.date_unix or 0) for c in g.chunks) if g.chunks else 0


def planned_topk(retriever, patient_id: str, query: str, k: int, p: QueryPlan,
                 steps: Iterable[str] = ALL_STEPS, pool: int = 100, mode: str = "hybrid",
                 reranker: Optional[CrossEncoderReranker] = None, rerank_pool: int = 50) -> list:
    steps = set(steps)
    use_rerank = "rerank" in steps and reranker is not None
    want = max(k, pool) if ("concepts" in steps and p.concepts) else k
    if use_rerank:
        want = max(want, rerank_pool)
    must = plan_filters(p, steps)
    try:
        groups = retriever.search_topk_resources(patient_id=patient_id, query=query, k=want, use_intent_filter=False,
                                                 mode=mode, extra_must=must or None)
    except Exception:   # a failed narrowing falls back to the patient-only search below; never to no patient filter
        if not must:
            raise
        groups = []
    if must and len(groups) < want:
        seen = {g.encounter_id for g in groups}
        more = retriever.search_topk_resources(patient_id=patient_id, query=query, k=want,
                                               use_intent_filter=False, mode=mode)
        groups += [g for g in more if g.encounter_id not in seen][: want - len(groups)]
    if use_rerank:
        groups = reranker.order(query, groups[:rerank_pool]) + groups[rerank_pool:]
    if "concepts" in steps and p.concepts:
        hit = [g for g in groups if any(c in _group_text(g) for c in p.concepts)]
        rest = [g for g in groups if not any(c in _group_text(g) for c in p.concepts)]
        if "order" in steps and p.order:
            hit.sort(key=_group_date, reverse=(p.order == "last"))
        groups = hit + rest
    return groups[:k]


def planned_ids(retriever, patient_id: str, query: str, k: int, p: Optional[QueryPlan],
                steps: Iterable[str] = ALL_STEPS, reranker: Optional[CrossEncoderReranker] = None) -> list[str]:
    if p is None:
        groups = retriever.search_topk_resources(patient_id=patient_id, query=query, k=k, use_intent_filter=False)
    else:
        groups = planned_topk(retriever, patient_id, query, k, p, steps, reranker=reranker)
    return [g.encounter_id for g in groups]
