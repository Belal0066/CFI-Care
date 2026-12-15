"""
Record agent (rag-v2, `agent_v2`): a bounded ReAct planner over the typed, patient-bound FHIR tools.

    question -> [LLM picks a tool (JSON-schema call) -> tool runs for THIS patient -> observation] x <= 4
             -> draft answer citing handles [E1] -> deterministic verifier
             -> (one correction round with the verifier's problems) -> answer, or abstain

The patient id comes from the request and is bound inside PatientTools; the model never sees or sends
it. The step cap, the correction cap and the abstention are enforced here, not by the model.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable, Optional

from src.agent.evidence_verifier import collect, verify
from src.fhirdb.tools import TOOL_SCHEMAS, PatientTools, ToolError

logger = logging.getLogger(__name__)

MAX_STEPS = int(os.getenv("AGENT_V2_MAX_STEPS", "4"))
MAX_CORRECTIONS = 1
OBS_CHARS = 3500
ABSTAIN_TEXT = ("I don't have enough verified evidence in this patient's record to answer that confidently. "
                "Please rephrase the question or consult the full chart.")
NOT_FOUND_PREFIX = "Not in this record."

SYSTEM_PROMPT = """You answer questions about ONE patient's hospital record using tools. The patient is already selected; never ask for or mention a patient id.

Tools: get_values (values of a measured concept, with agg latest|first|min|max|count|mean|trend|all), exists (is there any record of something), list_events (events of one kind), search_records (free-text search). Kinds: lab, chart (bedside charting and vitals), vital_ed, micro_test, micro_org, micro_susc, output, input (ICU intake), med_request (prescriptions), med_admin, dispense, med_statement, condition (diagnoses), procedure, encounter_hosp, encounter_icu, encounter_ed, specimen.

Rules:
- Use the tools; do not answer from memory. Call at most 4 tools.
- Times in the record are local clock times; give them as YYYY-MM-DD HH:MM.
- If the question gives a reference date, express relative times as a window relative to it and let the tool do the date arithmetic: "since 31 months ago" is {"ref": "<reference date>", "from_ago": "31m"}, "until yesterday" is {"ref": ..., "to_ago": "1d"}. Use from/to only for dates the question states.
- Concepts are clinical names (e.g. "potassium", "Insulin - Regular"). To count or list every event of a kind (all prescriptions, all ICU stays, all diagnoses), leave concepts out and set kind. A result marked "unmatched" means no record has that name; it is not evidence of absence.
- list_events returns the newest events first; use order "oldest" for the earliest ones.
- Every record you return gets a handle like E3. Cite the handles you rely on in square brackets, e.g. [E3].
- Answer format: the first line is "Answer: <the direct answer>" with its citation(s); then at most two short sentences of support. A count, mean or change computed by a tool needs no citation.
- If the searches find nothing, answer "Answer: No." (yes/no questions) or "Answer: Not in this record." Do this only after a search came back empty.
- If the evidence does not settle the question, say "Answer: I cannot determine this from the record.\""""


def _msg_dict(m: Any) -> dict:
    if isinstance(m, dict):
        return m
    d = {"role": "assistant", "content": getattr(m, "content", None) or ""}
    tcs = getattr(m, "tool_calls", None) or []
    if tcs:
        d["tool_calls"] = [{"id": tc.id, "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments}} for tc in tcs]
    return d


def openai_chat(client, model: str, sampling: dict, max_tokens: int) -> Callable:
    def chat(messages: list[dict], tools: Optional[list], tool_choice: str):
        kw = dict(model=model, messages=messages, max_tokens=max_tokens, **sampling)
        if tools:
            kw.update(tools=tools, tool_choice=tool_choice)
        return client.chat.completions.create(**kw).choices[0].message
    return chat


def _clip(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    return s if len(s) <= OBS_CHARS else s[:OBS_CHARS] + ' ... (truncated; narrow the window or use an aggregate)"'


class RecordAgent:
    def __init__(self, tools: PatientTools, chat: Callable, max_steps: int = MAX_STEPS):
        self.tools, self.chat, self.max_steps = tools, chat, max_steps
        self.evidence: dict[str, str] = {}
        self.aggregates: list[dict] = []
        self.steps: list[dict] = []
        self.tool_errors = 0
        self._last_empty: Optional[dict] = None
        self.calls: list[dict] = []          # successful calls with the handles they returned (provenance)
        self._seen: set[str] = set()

    def _run_tool(self, name: str, raw_args: str) -> str:
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ToolError("arguments must be a JSON object")
            key = name + json.dumps(args, sort_keys=True)
            if key in self._seen:   # an identical call returns the same result: do not spend a tool run on it
                self.steps.append({"tool": name, "args": args, "repeat": True})
                return json.dumps({"note": "You already made this exact call; its result is above. "
                                           "Make a different call or write the final answer."})
            res = self.tools.call(name, args)
            self._seen.add(key)     # only successful calls: a refused call (e.g. an injected patient_id) counts every time
        except (ToolError, json.JSONDecodeError, TypeError) as e:
            self.tool_errors += 1
            self.steps.append({"tool": name, "args": raw_args, "error": str(e)[:300]})
            return json.dumps({"error": str(e)[:300]})
        collect(res, self.evidence, self.aggregates)
        # which end of the timeline the returned rows are: a truncated list is only its newest (or oldest) rows
        ordered = args.get("agg") if name == "get_values" else (
            ("latest" if res.get("order", "newest") == "newest" else "first") if name == "list_events" and res.get("truncated")
            else None)
        self.calls.append({"tool": name, "args": args, "ordered": ordered,
                           "handles": [r["handle"] for r in res.get("rows") or [] if isinstance(r, dict) and r.get("handle")]})
        n = res.get("count", len(res.get("rows") or []))
        # an unmatched concept name is not an empty search (it is not evidence of absence)
        if n == 0 and name in ("exists", "get_values", "list_events") and not res.get("unmatched"):
            self._last_empty = {"concepts": args.get("concepts"), "window": args.get("window"), "kind": args.get("kind")}
        self.steps.append({"tool": name, "args": args, "count": n})
        return _clip(res)

    def _recheck_empty(self) -> int:
        """Re-run the last empty search at the claim's scope. A named concept may be stored under another kind,
        so the kind filter is dropped; a search by kind alone ("no ED visit") already has the right scope."""
        if self._last_empty is None or not self._last_empty.get("concepts"):
            return 0
        return self.tools.exists(concepts=self._last_empty["concepts"], kind=None,
                                 window=self._last_empty["window"])["count"]

    def _loop(self, messages: list[dict], budget: int) -> str:
        for _ in range(budget):
            m = _msg_dict(self.chat(messages, TOOL_SCHEMAS, "auto"))
            messages.append(m)
            calls = m.get("tool_calls") or []
            if not calls:
                return m.get("content") or ""
            for tc in calls[:2]:  # at most two calls per turn count against the step budget
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": self._run_tool(tc["function"]["name"], tc["function"]["arguments"])})
            for tc in calls[2:]:
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps({"error": "step budget"})})
        messages.append({"role": "user", "content": "Tool budget used. Write the final answer now in the required format."})
        m = _msg_dict(self.chat(messages, None, "none"))
        messages.append(m)
        return m.get("content") or ""

    def answer(self, question: str) -> dict:
        t0 = time.perf_counter()
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": question}]
        draft = self._loop(messages, self.max_steps)
        verdicts = []
        for attempt in range(MAX_CORRECTIONS + 1):
            if "cannot determine" in draft.lower():
                break
            vd = verify(draft, self.evidence, self.aggregates,
                        self._recheck_empty if self._last_empty is not None else None,
                        question=question, calls=self.calls)
            verdicts.append({"ok": vd.ok, "problems": vd.problems[:8], "absence_claim": vd.absence_claim,
                             "bindings": vd.bindings[:16]})
            if vd.ok or attempt == MAX_CORRECTIONS:
                break
            messages.append({"role": "user", "content": "Your answer failed the evidence check:\n- " + "\n- ".join(vd.problems[:8])
                             + "\nFix it: use the tools if needed (at most 2 calls), cite only handles the tools returned, "
                               "and state only values that are in the cited records."})
            draft = self._loop(messages, 2)
        verified = bool(verdicts) and verdicts[-1]["ok"]
        abstained = not verified
        reason = "cannot_determine" if "cannot determine" in draft.lower() else ("failed_verification" if abstained else None)
        return {
            "answer_raw": draft,
            "answer": ABSTAIN_TEXT if abstained else draft.strip(),
            "abstained": abstained,
            "abstain_reason": reason,
            "context_resource_ids": list(dict.fromkeys(self.tools.citations[h] for h in self.evidence)),
            "citation_map": dict(self.tools.citations),
            "evidence": {self.tools.citations[h]: t for h, t in self.evidence.items()},
            "agent_steps": self.steps,
            "tool_errors": self.tool_errors,
            "verifier": verdicts,
            "path": ["record_agent"],
            "node_latency": [{"node": "record_agent", "s": time.perf_counter() - t0}],
        }


def enabled() -> bool:
    return os.getenv("AGENT_V2", "").strip().lower() in ("1", "true", "yes", "on")


def run_for(patient_id: Optional[str], question: str) -> dict:
    """One answer for the patient of the request (graph node `record_agent`)."""
    from src.agent.graph.nodes import LLAMA_MODEL_NAME, _sampling, get_llm_client
    from src.retrieval.config import retriever_config
    db = os.environ["AGENT_V2_DB"]
    retriever = cidx = reranker = None
    if os.getenv("AGENT_V2_SEARCH", "1") == "1":
        from src.retrieval.service import HybridRetriever
        retriever = HybridRetriever()
        if os.getenv("AGENT_V2_CONCEPTS"):
            from src.retrieval.query_plan import ConceptIndex
            cidx = ConceptIndex.load(os.environ["AGENT_V2_CONCEPTS"])
        if os.getenv("AGENT_V2_RERANKER"):
            from src.retrieval.planned_search import CrossEncoderReranker
            reranker = CrossEncoderReranker(os.environ["AGENT_V2_RERANKER"])
    try:
        tools = PatientTools(patient_id, db, retriever=retriever, concept_index=cidx, reranker=reranker)
    except ToolError as e:
        # fail closed before any search: empty, blank or unknown patient id
        return {"answer_raw": "", "answer": "", "abstained": True, "abstain_reason": "invalid_patient",
                "context_resource_ids": [], "path": ["record_agent"], "error": f"ValueError: {e}"}
    chat = openai_chat(get_llm_client(), LLAMA_MODEL_NAME, _sampling(retriever_config.temperature_rag),
                       retriever_config.llm_max_tokens_rag)
    out = RecordAgent(tools, chat).answer(question)
    out.update({"evidence_sources": [], "evidence_items": [], "mcp_called": False})
    return out
