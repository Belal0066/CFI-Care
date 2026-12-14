"""
Typed FHIR query tools, bound to ONE patient in code (rag-v2).

`PatientTools(patient_id, db_path)` is built by the application for the patient of the request. Its
tools never take a patient id: every SQL statement binds `patient_id = ?` from the object, and the JSON
schemas given to the LLM (`TOOL_SCHEMAS`) have no patient field, so a tool call cannot name another
patient. `search_records` uses the retriever, whose patient filter is likewise set from this object.

Every record a tool returns gets a short citation handle ("E1", "E2", ...); the handle -> resource id
map lives in code (`citations`), and the answer cites handles only.

Tools
  get_values(concepts, kind?, window?, agg)   latest | first | min | max | count | mean | trend | all
  exists(concepts, kind?, window?)            count, first and last time, and what was searched
  list_events(kind, window?, limit?)          matching events, newest first
  search_records(query, kind?, window?, k?)   hybrid retrieval + filters (+ reranker), for free text
Concepts are resolved against THIS patient's own concept names (exact, then whole-word containment,
then a small abbreviation table), and every result reports how each concept was resolved.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Optional

KINDS = ["lab", "chart", "vital_ed", "micro_test", "micro_org", "micro_susc", "output", "input", "med_request",
         "med_admin", "dispense", "med_statement", "condition", "procedure", "encounter_hosp", "encounter_icu",
         "encounter_ed", "specimen"]
AGGS = ["latest", "first", "min", "max", "count", "mean", "trend", "all"]
ABBREV = {"hgb": "hemoglobin", "hb": "hemoglobin", "bp": "blood pressure", "hr": "heart rate", "rr": "respiratory rate",
          "temp": "temperature", "wbc": "white blood cells", "plt": "platelet count", "k": "potassium", "na": "sodium",
          "bun": "urea nitrogen", "cr": "creatinine", "spo2": "o2 saturation", "inr": "inr(pt)", "ptt": "ptt",
          "glu": "glucose", "mg": "magnesium", "ca": "calcium", "icu": "icu"}
MAX_ROWS = 25

_WINDOW = {"type": "object", "description": "Optional local date range, inclusive (YYYY-MM-DD).",
           "properties": {"from": {"type": "string"}, "to": {"type": "string"}}, "additionalProperties": False}
_CONCEPTS = {"type": "array", "items": {"type": "string"},
             "description": "Clinical concept names as a clinician would say them, e.g. [\"hemoglobin\"]."}
_KIND = {"type": "string", "enum": KINDS, "description": "Kind of record, when known."}
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_values", "description": "Values of a measured concept for this patient: latest, first, min, max, count, mean, trend or all.",
        "parameters": {"type": "object", "properties": {"concepts": _CONCEPTS, "kind": _KIND, "window": _WINDOW,
                                                         "agg": {"type": "string", "enum": AGGS}},
                       "required": ["agg"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "exists", "description": "Whether this patient has any record of the concepts (or kind), with the count and the range searched.",
        "parameters": {"type": "object", "properties": {"concepts": _CONCEPTS, "kind": _KIND, "window": _WINDOW},
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "list_events", "description": "This patient's events of one kind, newest first.",
        "parameters": {"type": "object", "properties": {"kind": _KIND, "window": _WINDOW,
                                                         "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS}},
                       "required": ["kind"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "search_records", "description": "Free-text search over this patient's records (hybrid retrieval).",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "kind": _KIND, "window": _WINDOW,
                                                         "k": {"type": "integer", "minimum": 1, "maximum": 20}},
                       "required": ["query"], "additionalProperties": False}}},
]


class ToolError(ValueError):
    pass


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z%(). ]+", " ", (s or "").casefold()).split())


class PatientTools:
    def __init__(self, patient_id: str, db_path: str, retriever: Any = None, concept_index: Any = None,
                 reranker: Any = None):
        if not patient_id or not str(patient_id).strip():
            raise ToolError("patient_id is required")
        self._pid = str(patient_id).strip()
        self._con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        self._retriever, self._cidx, self._reranker = retriever, concept_index, reranker
        self.citations: dict[str, str] = {}      # handle -> resource id
        self._handle_of: dict[str, str] = {}
        self.calls: list[dict] = []
        if not self._con.execute("SELECT 1 FROM events WHERE patient_id = ? LIMIT 1", (self._pid,)).fetchone() and \
                not self._con.execute("SELECT 1 FROM patients WHERE patient_id = ?", (self._pid,)).fetchone():
            raise ToolError("unknown patient")

    # ---------------------------------------------------------------- helpers
    def _handle(self, resource_id: str) -> str:
        if resource_id not in self._handle_of:
            h = f"E{len(self._handle_of) + 1}"
            self._handle_of[resource_id] = h
            self.citations[h] = resource_id
        return self._handle_of[resource_id]

    def _where(self, kind: Optional[str], window: Optional[dict], concepts: Optional[list[str]]):
        sql, args = ["patient_id = ?"], [self._pid]
        if kind:
            if kind not in KINDS:
                raise ToolError(f"unknown kind {kind!r}")
            sql.append("kind = ?")
            args.append(kind)
        if window:
            if window.get("from"):
                sql.append("substr(time_local, 1, 10) >= ?")
                args.append(str(window["from"])[:10])
            if window.get("to"):
                sql.append("substr(time_local, 1, 10) <= ?")
                args.append(str(window["to"])[:10])
        if concepts is not None:
            if not concepts:
                sql.append("0")
            else:
                sql.append("concept IN (%s)" % ",".join("?" * len(concepts)))
                args += concepts
        return " AND ".join(sql), args

    def resolve(self, concepts: list[str], kind: Optional[str] = None) -> tuple[list[str], dict]:
        """Map requested concept names to this patient's concept names."""
        w, a = self._where(kind, None, None)
        own = [r[0] for r in self._con.execute(f"SELECT DISTINCT concept FROM events WHERE {w} AND concept IS NOT NULL", a)]
        normed = {c: _norm(c) for c in own}
        out, how = [], {}
        for req in concepts or []:
            q = _norm(ABBREV.get(_norm(req), req))
            if not q:
                continue
            exact = [c for c, n in normed.items() if n == q]
            if exact:
                out += exact
                how[req] = {"match": "exact", "resolved": exact}
                continue
            word = re.compile(r"(?<![0-9a-z])" + re.escape(q) + r"(?![0-9a-z])")
            contains = sorted(c for c, n in normed.items() if word.search(n))
            if contains:
                out += contains
                how[req] = {"match": "contains", "resolved": contains[:10], "n": len(contains)}
            elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/._-]{2,}", req.strip()) and any(ch.isdigit() for ch in req):
                # a drug code (formulary code or NDC), as some questions name drugs
                w2, a2 = self._where(kind, None, None)
                by_code = sorted({r[0] for r in self._con.execute(
                    f"SELECT DISTINCT concept FROM events WHERE {w2} AND extra LIKE ? AND concept IS NOT NULL",
                    a2 + [f'%"{req.strip()}"%'])})
                how[req] = {"match": "code" if by_code else "none", "resolved": by_code}
                out += by_code
            else:
                how[req] = {"match": "none", "resolved": []}
        return list(dict.fromkeys(out)), how

    def _rows(self, cur) -> list[dict]:
        cols = [d[0] for d in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            d["handle"] = self._handle(d.pop("resource_id"))
            if d.get("extra"):
                d["extra"] = json.loads(d["extra"])
            out.append({k: v for k, v in d.items() if v is not None})
        return out

    def _log(self, name: str, args: dict, result: dict) -> dict:
        self.calls.append({"tool": name, "args": args, "n": result.get("count", len(result.get("rows", [])))})
        return result

    # ---------------------------------------------------------------- tools
    def get_values(self, agg: str, concepts: Optional[list[str]] = None, kind: Optional[str] = None,
                   window: Optional[dict] = None) -> dict:
        if agg not in AGGS:
            raise ToolError(f"unknown agg {agg!r}")
        resolved, how = self.resolve(concepts, kind) if concepts else (None, {})
        w, a = self._where(kind, window, resolved)
        sel = "SELECT resource_id, concept, value_num, value_text, unit, time_local, time_end_local, route, extra FROM events"
        n = self._con.execute(f"SELECT COUNT(*) FROM events WHERE {w}", a).fetchone()[0]
        res: dict = {"agg": agg, "count": n, "concepts": how, "kind": kind, "window": window}
        if agg == "count" or n == 0:
            return self._log("get_values", {"agg": agg, "concepts": concepts, "kind": kind, "window": window}, res)
        if agg in ("latest", "first"):
            order = "DESC" if agg == "latest" else "ASC"
            cur = self._con.execute(f"{sel} WHERE {w} ORDER BY time_local {order}, resource_id LIMIT 1", a)
            res["rows"] = self._rows(cur)
        elif agg in ("min", "max"):
            order = "ASC" if agg == "min" else "DESC"
            cur = self._con.execute(f"{sel} WHERE {w} AND value_num IS NOT NULL ORDER BY value_num {order}, time_local ASC LIMIT 1", a)
            res["rows"] = self._rows(cur)
        elif agg == "mean":
            v, k = self._con.execute(f"SELECT AVG(value_num), COUNT(value_num) FROM events WHERE {w}", a).fetchone()
            res["mean"], res["n_numeric"] = v, k
            res["rows"] = self._rows(self._con.execute(f"{sel} WHERE {w} AND value_num IS NOT NULL ORDER BY time_local DESC LIMIT 5", a))
        elif agg == "trend":
            res["rows"] = self._rows(self._con.execute(f"{sel} WHERE {w} AND value_num IS NOT NULL ORDER BY time_local ASC LIMIT {MAX_ROWS}", a))
            vals = [r["value_num"] for r in res["rows"]]
            if len(vals) >= 2:
                res["change_first_to_last"] = vals[-1] - vals[0]
        else:
            res["rows"] = self._rows(self._con.execute(f"{sel} WHERE {w} ORDER BY time_local DESC LIMIT {MAX_ROWS}", a))
            res["truncated"] = n > MAX_ROWS
        return self._log("get_values", {"agg": agg, "concepts": concepts, "kind": kind, "window": window}, res)

    def exists(self, concepts: Optional[list[str]] = None, kind: Optional[str] = None,
               window: Optional[dict] = None) -> dict:
        resolved, how = self.resolve(concepts, kind) if concepts else (None, {})
        w, a = self._where(kind, window, resolved)
        n, lo, hi = self._con.execute(f"SELECT COUNT(*), MIN(time_local), MAX(time_local) FROM events WHERE {w}", a).fetchone()
        res = {"exists": n > 0, "count": n, "first_time": lo, "last_time": hi, "concepts": how,
               "searched": {"kind": kind or "all kinds", "window": window or "whole record",
                            "concept_names_matched": resolved if resolved is not None else "any"}}
        if n:
            res["rows"] = self._rows(self._con.execute(
                f"SELECT resource_id, concept, time_local FROM events WHERE {w} ORDER BY time_local DESC LIMIT 3", a))
        return self._log("exists", {"concepts": concepts, "kind": kind, "window": window}, res)

    def list_events(self, kind: str, window: Optional[dict] = None, limit: int = MAX_ROWS) -> dict:
        limit = max(1, min(int(limit or MAX_ROWS), MAX_ROWS))
        w, a = self._where(kind, window, None)
        n = self._con.execute(f"SELECT COUNT(*) FROM events WHERE {w}", a).fetchone()[0]
        rows = self._rows(self._con.execute(
            f"SELECT resource_id, concept, value_num, value_text, unit, time_local, time_end_local, route, extra "
            f"FROM events WHERE {w} ORDER BY time_local DESC LIMIT {limit}", a))
        return self._log("list_events", {"kind": kind, "window": window, "limit": limit},
                         {"count": n, "rows": rows, "truncated": n > limit})

    def search_records(self, query: str, kind: Optional[str] = None, window: Optional[dict] = None, k: int = 10) -> dict:
        if self._retriever is None:
            raise ToolError("search is not available")
        from src.retrieval.planned_search import planned_topk
        from src.retrieval.query_plan import QueryPlan, plan
        p = plan(query, self._cidx)
        if kind:
            p.resource_types = [KIND_TO_TYPE.get(kind, "Observation")]
        if window:
            from src.retrieval.query_plan import _ts
            if window.get("from"):
                y, m, d = map(int, str(window["from"])[:10].split("-"))
                p.date_from = _ts(y, m, d) - 86400
            if window.get("to"):
                y, m, d = map(int, str(window["to"])[:10].split("-"))
                p.date_to = _ts(y, m, d) + 2 * 86400
        steps = ("types", "dates", "concepts", "order") + (("rerank",) if self._reranker else ())
        groups = planned_topk(self._retriever, self._pid, query, max(1, min(int(k or 10), 20)), p, steps,
                              reranker=self._reranker)
        rows = [{"handle": self._handle(g.encounter_id), "text": " ".join(c.anchor_content or "" for c in g.chunks)[:600],
                 "time": g.date_issued} for g in groups]
        return self._log("search_records", {"query": query, "kind": kind, "window": window}, {"count": len(rows), "rows": rows})

    def call(self, name: str, arguments: dict) -> dict:
        """Dispatch one LLM tool call. Unknown tools or arguments raise ToolError (counted as tool errors)."""
        if name not in TOOL_NAMES:
            raise ToolError(f"unknown tool {name!r}")
        allowed = set(TOOL_SCHEMAS[TOOL_NAMES.index(name)]["function"]["parameters"]["properties"])
        extra = set(arguments or {}) - allowed
        if extra:
            raise ToolError(f"unexpected arguments {sorted(extra)}")   # e.g. a patient_id the model invented
        return getattr(self, name)(**(arguments or {}))


TOOL_NAMES = [t["function"]["name"] for t in TOOL_SCHEMAS]
KIND_TO_TYPE = {"lab": "Observation", "chart": "Observation", "vital_ed": "Observation", "micro_test": "Observation",
                "micro_org": "Observation", "micro_susc": "Observation", "output": "Observation",
                "input": "MedicationAdministration", "med_request": "MedicationRequest", "med_admin": "MedicationAdministration",
                "dispense": "MedicationDispense", "med_statement": "MedicationStatement", "condition": "Condition",
                "procedure": "Procedure", "encounter_hosp": "Encounter", "encounter_icu": "Encounter",
                "encounter_ed": "Encounter", "specimen": "Specimen"}
