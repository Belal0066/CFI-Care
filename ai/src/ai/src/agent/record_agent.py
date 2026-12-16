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

from src.agent.evidence_verifier import collect
from src.agent.final_answer import FINAL_SCHEMA, render, validate
from src.agent.when import window_for
from src.fhirdb.tools import TOOL_SCHEMAS, PatientTools, ToolError

logger = logging.getLogger(__name__)

MAX_STEPS = int(os.getenv("AGENT_V2_MAX_STEPS", "4"))
MAX_CORRECTIONS = int(os.getenv("AGENT_V2_MAX_CORRECTIONS", "2"))
OBS_CHARS = 3500
ABSTAIN_TEXT = ("I don't have enough verified evidence in this patient's record to answer that confidently. "
                "Please rephrase the question or consult the full chart.")
NOT_FOUND_PREFIX = "Not in this record."

SYSTEM_PROMPT = """You answer questions about ONE patient's hospital record using tools. The patient is already selected; never ask for or mention a patient id.

Tools: patient_info (gender and birth date), get_values (values of a concept: agg latest|first|min|max|count|distinct|mean|trend|all), exists (is there any record), list_events (events of one kind, newest first or order=oldest), search_records (free-text search). Kinds: lab, chart (bedside charting and vitals), vital_ed, micro_test, micro_org (organisms a microbiology test found: its results), micro_susc, output, input (ICU intake), med_request (prescriptions), med_admin, dispense, med_statement, condition (diagnoses), procedure, encounter_hosp, encounter_icu, encounter_ed, specimen. Medication tools take an optional route (PO, IV, IM, NG, TD, ...). Filter by recorded attributes with where, e.g. {"admit_source": "EMERGENCY ROOM"} or {"specimen": "URINE"}; answer fields include care_unit, admission_type, admit_source, discharge, specimen.

Rules:
- Use the tools; do not answer from memory. Call at most 4 tools. Each result has a call_id (C1, C2, ...) and its rows have handles (E1, E2, ...).
- Concepts are clinical names ("potassium", "Insulin - Regular"). For every event of a kind (all prescriptions, all diagnoses, all ICU stays) leave concepts out and set kind. "unmatched" means no record has that name; it is not evidence of absence.
- If a result has "found_in", the records are under another kind: call again with that kind. Medications given or received may be recorded as med_request, med_admin or input.
- A "test" is kind lab unless the question says microbiology or culture. The specimen of a test is field=specimen of its row.
- Organisms: kind micro_org, e.g. the first organism of a urine test = get_values {"agg": "first", "kind": "micro_org", "where": {"specimen": "URINE"}}.
- A named item (an output, an intake, a lab) goes in concepts with get_values, e.g. {"agg": "latest", "concepts": ["Foley"], "kind": "output"}. Drug codes (FURO40I, an NDC, or NAME--CODE--NDC) go in concepts as written.
- "How many medications/drugs" counts different medications: get_values agg=distinct.
- Time windows: the question's reference date is "ref". "since X" is from X up to ref; "until X" is everything up to X (no from); relative times use from_ago/to_ago, e.g. "since 31 months ago" = {"ref": R, "from_ago": "31m"}, "until yesterday" = {"ref": R, "to_ago": "1d"}. Dates written D/M/Y are day/month/year.
- Finish by calling final_answer. Do not write the answer as text: reference the call and rows that answer the question, and the field (value, time, end_time, name, route). Use kind=count for "how many", kind=boolean for yes/no, kind=not_in_record only after a call returned 0 and found_in is empty, kind=cannot_determine if the evidence does not settle it."""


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
        self.calls: dict[str, dict] = {}       # call id -> {tool, args, result, handles}: provenance of every row
        self._memo: dict[str, str] = {}        # identical successful calls return the same observation

    def _run_tool(self, name: str, raw_args: str) -> str:
        try:
            args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else dict(raw_args or {})
            if not isinstance(args, dict):
                raise ToolError("arguments must be a JSON object")
            key = name + json.dumps(args, sort_keys=True)
            if key in self._memo:
                self.steps.append({"tool": name, "args": args, "repeat": True})
                return json.dumps({"note": "You already made exactly this call; its result is below. Change the arguments, "
                                           "or call final_answer."}) + "\n" + self._memo[key]
            res = self.tools.call(name, args)
        except (ToolError, json.JSONDecodeError, TypeError) as e:
            self.tool_errors += 1   # a refused call (e.g. an injected patient_id) counts every time
            self.steps.append({"tool": name, "args": raw_args, "error": str(e)[:300]})
            return json.dumps({"error": str(e)[:300]})
        cid = f"C{len(self.calls) + 1}"
        collect(res, self.evidence, self.aggregates)
        self.calls[cid] = {"tool": name, "args": args, "result": res,
                           "handles": [r["handle"] for r in res.get("rows") or [] if isinstance(r, dict) and r.get("handle")]}
        self.steps.append({"call": cid, "tool": name, "args": args, "count": res.get("count", len(res.get("rows") or []))})
        obs = _clip({"call_id": cid, **res})
        self._memo[key] = obs
        return obs

    def _recheck(self, concepts: Optional[list], window: Optional[dict], kind: Optional[str] = None,
                 route: Optional[str] = None) -> int:
        """Records of the same concepts in ANY kind, or of a given kind (same window): an absence in one kind may be
        a record in another."""
        try:
            return self.tools.exists(concepts=concepts, kind=kind, window=window, route=route)["count"]
        except ToolError:
            return 0

    def _loop(self, messages: list[dict], budget: int) -> Optional[dict]:
        """Run tool turns until the model calls final_answer; returns its arguments (or None)."""
        nudged = False
        for _ in range(budget + 1):
            m = _msg_dict(self.chat(messages, TOOL_SCHEMAS + [FINAL_SCHEMA], "auto"))
            messages.append(m)
            calls = m.get("tool_calls") or []
            fin = next((tc for tc in calls if tc["function"]["name"] == "final_answer"), None)
            if fin is not None:
                for tc in calls:
                    if tc is not fin:
                        messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps({"error": "ignored: final_answer given"})})
                self._final_id = fin["id"]
                try:
                    a = fin["function"]["arguments"]
                    return json.loads(a) if isinstance(a, str) else dict(a)
                except (json.JSONDecodeError, TypeError):
                    return {"kind": None}
            if not calls:
                if nudged:
                    return None
                nudged = True
                messages.append({"role": "user", "content": "Do not write the answer as text. Call final_answer with "
                                 "references to the tool results (call id, row handles, field)."})
                continue
            if budget <= 0:
                for tc in calls:
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps({"error": "step budget"})})
                continue
            budget -= 1
            for tc in calls[:2]:  # at most two calls per turn count against the step budget
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": self._run_tool(tc["function"]["name"], tc["function"]["arguments"])})
            for tc in calls[2:]:
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps({"error": "step budget"})})
        messages.append({"role": "user", "content": "Tool budget used. Call final_answer now."})
        m = _msg_dict(self.chat(messages, [FINAL_SCHEMA], "auto"))
        messages.append(m)
        fin = next((tc for tc in m.get("tool_calls") or [] if tc["function"]["name"] == "final_answer"), None)
        if fin is None:
            return None
        self._final_id = fin["id"]
        try:
            a = fin["function"]["arguments"]
            return json.loads(a) if isinstance(a, str) else dict(a)
        except (json.JSONDecodeError, TypeError):
            return {"kind": None}

    def answer(self, question: str) -> dict:
        t0 = time.perf_counter()
        w = window_for(question)
        note = (f"\n(Time window computed from the question's time phrase: {json.dumps(w)}. Use exactly this window "
                f"in the calls that answer it.)") if w else ""
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": question + note}]
        fa = self._loop(messages, self.max_steps)
        verdicts: list[dict] = []
        for attempt in range(MAX_CORRECTIONS + 1):
            problems = validate(question, fa, self.calls, self._recheck) if fa else ["no final_answer call"]
            verdicts.append({"ok": not problems, "problems": problems[:8], "final": fa})
            if not problems or fa is None or attempt == MAX_CORRECTIONS:
                break
            messages.append({"role": "tool", "tool_call_id": getattr(self, "_final_id", "final"),
                             "content": json.dumps({"rejected": problems[:8], "hint": "fix the references; you may "
                                                    "make at most 2 more tool calls, then call final_answer again"})})
            fa = self._loop(messages, 2)
        ok = verdicts[-1]["ok"] and fa is not None and fa.get("kind") != "cannot_determine"
        provenance = None
        if ok:
            text, cited = render(fa, self.calls, question)
            c = self.calls.get(str(fa.get("call") or "")) or {}
            res = c.get("result") or {}
            provenance = {"call": fa.get("call"), "tool": c.get("tool"), "args": c.get("args"), "kind": res.get("kind"),
                          "window": res.get("window"), "route": res.get("route"),
                          "concepts_resolved": [n for h in (res.get("concepts") or {}).values() for n in h.get("resolved") or []],
                          "count": res.get("count"), "answer_kind": fa.get("kind"), "field": fa.get("field"),
                          "rows": cited, "resource_ids": [self.tools.citations[h] for h in cited]}
        reason = None if ok else ("cannot_determine" if fa and fa.get("kind") == "cannot_determine" else "failed_validation")
        return {
            "answer_raw": json.dumps(fa) if fa is not None else "",
            "answer": text if ok else ABSTAIN_TEXT,
            "abstained": not ok,
            "abstain_reason": reason,
            "provenance": provenance,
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
