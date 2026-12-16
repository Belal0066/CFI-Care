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
  list_events(kind, window?, limit?, order?)  matching events, newest first (or oldest first)
  search_records(query, kind?, window?, k?)   hybrid retrieval + filters (+ reranker), for free text
Concepts are resolved against THIS patient's own concept names (exact, then whole-word containment,
then a small abbreviation table), and every result reports how each concept was resolved. When no name
matches, the result says so ("unmatched"): that is not evidence of absence.
A window is absolute ({"from", "to"}) or relative to a reference date ({"ref", "from_ago", "to_ago"}, offsets
like "319d", "36m", "2y"); the code does the date arithmetic and reports the absolute edges it used.
"""
from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date, timedelta
from typing import Any, Optional

KINDS = ["lab", "chart", "vital_ed", "micro_test", "micro_org", "micro_susc", "output", "input", "med_request",
         "med_admin", "dispense", "med_statement", "condition", "procedure", "encounter_hosp", "encounter_icu",
         "encounter_ed", "specimen"]
MED_KINDS = ("med_request", "med_admin", "input", "dispense", "med_statement")
ENC_KINDS = ("encounter_hosp", "encounter_icu", "encounter_ed")
AGGS = ["latest", "first", "min", "max", "count", "distinct", "mean", "trend", "all"]
ABBREV = {"hgb": "hemoglobin", "hb": "hemoglobin", "bp": "blood pressure", "hr": "heart rate", "rr": "respiratory rate",
          "temp": "temperature", "wbc": "white blood cells", "plt": "platelet count", "k": "potassium", "na": "sodium",
          "bun": "urea nitrogen", "cr": "creatinine", "spo2": "o2 saturation", "inr": "inr(pt)", "ptt": "ptt",
          "glu": "glucose", "mg": "magnesium", "ca": "calcium", "icu": "icu"}
MAX_ROWS = 25

_WINDOW = {"type": "object",
           "description": "Optional inclusive date range: from/to as YYYY-MM-DD, or ref plus from_ago/to_ago like 319d, 36m, 2y.",
           "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "ref": {"type": "string"},
                          "from_ago": {"type": "string"}, "to_ago": {"type": "string"}},
           "additionalProperties": False}
ORDERS = ["newest", "oldest"]
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+-Z]*)?$")
# record attributes kept in events.extra, usable as filters (where) and as answer fields
ATTRS = {"admit_source": "$.admit_source", "admission_type": "$.type", "discharge": "$.discharge",
         "interpretation": "$.interpretation", "care_unit": "$.units", "specimen": None}
_WHERE = {"type": "object", "description": "Optional filters on recorded attributes, text as recorded: admit_source, "
          "admission_type, discharge, care_unit (encounters); specimen (e.g. URINE, BLOOD CULTURE); interpretation."}
_ROUTE = {"type": "string", "description": "Optional administration route as recorded, e.g. PO, IV, IM, NG, TD."}
OFFSET = re.compile(r"^\s*(\d{1,5})\s*([dmy])\s*$", re.I)
UNMATCHED_NOTE = ("No record name of this patient matches these concepts, so this is not evidence of absence. "
                  "Call again without concepts to count or list every event of the kind, or use search_records.")


def _shift(d: date, n: int, unit: str) -> date:
    if unit == "d":
        return d - timedelta(days=n)
    months = n * (12 if unit == "y" else 1)
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


# Category words name a record KIND (or a route), not a concept: "prescriptions", "hospital visits", "po drug".
CATEGORY = {"prescription": "med_request", "prescriptions": "med_request", "prescribed": "med_request",
            "diagnosis": "condition", "diagnoses": "condition", "condition": "condition", "conditions": "condition",
            "lab": "lab", "labs": "lab", "laboratory": "lab", "procedure": "procedure", "procedures": "procedure",
            "output": "output", "outputs": "output", "intake": "input", "intakes": "input", "input": "input",
            "inputs": "input", "hospital": "encounter_hosp", "admission": "encounter_hosp",
            "admissions": "encounter_hosp", "icu": "encounter_icu", "careunit": "encounter_icu",
            "organism": "micro_org", "organisms": "micro_org", "specimen": "specimen", "specimens": "specimen"}
CATEGORY_FILLER = {"medication", "medications", "med", "meds", "drug", "drugs", "order", "orders", "visit", "visits",
                   "stay", "stays", "test", "tests", "result", "results", "event", "events", "record", "records",
                   "fluid", "fluids", "medicine", "medicines", "any", "all", "the", "of", "a", "an", "total", "number"}
ROUTE_WORDS = {"po", "iv", "im", "ng", "td", "sc", "sl", "pr", "inh", "ivpb", "subq"}


_CODE = re.compile(r"(?=[A-Z0-9/._+-]*[A-Z0-9]{2})(?:[A-Z0-9][A-Z0-9/._+-]{1,}|\d{5,})")   # MVI, FURO40I, 00409672924


def split_categories(concepts: Optional[list], kind: Optional[str], route: Optional[str]):
    """(concepts, kind, route, category_terms): concepts made only of category words leave the concept list and set
    the kind (when unset) and the route (when a route code is among them)."""
    if not concepts:
        return concepts, kind, route, []
    keep, dropped = [], []
    for c in concepts:
        toks = re.findall(r"[a-z]+", str(c).casefold())
        if str(c).strip().casefold() in KINDS:              # a record kind given as a concept ("med_request") is the kind
            dropped.append(c)
            kind = kind or str(c).strip().casefold()
        elif toks and all(t in CATEGORY or t in CATEGORY_FILLER or t in ROUTE_WORDS for t in toks):
            dropped.append(c)
            kinds = {CATEGORY[t] for t in toks if t in CATEGORY}
            if kind is None and len(kinds) == 1:
                kind = kinds.pop()
            elif kind is None and kinds == {"encounter_hosp", "encounter_icu"}:
                kind = "encounter_icu"                      # "icu admission"
            routes = [t.upper() for t in toks if t in ROUTE_WORDS]
            if route is None and routes:
                route = routes[0]
        else:
            keep.append(c)
    if dropped and kind is None:                            # no kind to fall back on: keep the words as concepts
        return concepts, kind, route, []
    return (keep or None), kind, route, dropped


def resolve_window(window: Optional[dict]) -> Optional[dict]:
    """Absolute {from, to} (YYYY-MM-DD) for a window given absolutely or relative to a reference date."""
    if not window:
        return None
    if not isinstance(window, dict):
        raise ToolError("window must be an object")

    def day(k: str) -> str:
        v = window.get(k)
        if not isinstance(v, str) or not DAY.match(v.strip()):
            raise ToolError(f"window.{k} must be a date written YYYY-MM-DD, not {json.dumps(v)}")
        try:
            return date.fromisoformat(v.strip()[:10]).isoformat()
        except ValueError:
            raise ToolError(f"window.{k} is not a valid date: {v!r}")
    out = {k: day(k) for k in ("from", "to") if window.get(k) not in (None, "")}
    if window.get("ref") not in (None, ""):
        day("ref")
    if window.get("from_ago") or window.get("to_ago"):
        if window.get("ref") in (None, ""):
            raise ToolError("a relative window needs ref as YYYY-MM-DD (the question's reference date)")
        ref = date.fromisoformat(day("ref"))
        for k in ("from", "to"):
            off = window.get(f"{k}_ago")
            if off:
                m = OFFSET.match(str(off))
                if not m:
                    raise ToolError(f"{k}_ago must look like 319d, 36m or 2y, not {off!r}")
                out[k] = _shift(ref, int(m.group(1)), m.group(2).lower()).isoformat()
    return out or None
_CONCEPTS = {"type": "array", "items": {"type": "string"},
             "description": "Clinical concept names as a clinician would say them, e.g. [\"hemoglobin\"]."}
_KIND = {"type": "string", "enum": KINDS, "description": "Kind of record, when known."}
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "patient_info", "description": "This patient's gender and birth date.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_values", "description": "Values of a concept for this patient: latest, first, min, max, count, distinct (number of different names, e.g. medications), mean, trend or all.",
        "parameters": {"type": "object", "properties": {"concepts": _CONCEPTS, "kind": _KIND, "window": _WINDOW,
                                                         "route": _ROUTE, "where": _WHERE, "agg": {"type": "string", "enum": AGGS}},
                       "required": ["agg"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "exists", "description": "Whether this patient has any record of the concepts (or kind), with the count and the range searched.",
        "parameters": {"type": "object", "properties": {"concepts": _CONCEPTS, "kind": _KIND, "window": _WINDOW, "route": _ROUTE, "where": _WHERE},
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "list_events", "description": "This patient's events of one kind, newest first (order=oldest for the earliest).",
        "parameters": {"type": "object", "properties": {"kind": _KIND, "window": _WINDOW,
                                                         "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS},
                                                         "order": {"type": "string", "enum": ORDERS}, "route": _ROUTE, "where": _WHERE},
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

    def _where(self, kind: Optional[str], window: Optional[dict], concepts: Optional[list[str]],
               route: Optional[str] = None, where: Optional[dict] = None, how: Optional[dict] = None):
        sql, args = ["patient_id = ?"], [self._pid]
        if where:
            if not isinstance(where, dict):
                raise ToolError("where must be an object of attribute: text")
            for k, v in where.items():
                if k not in ATTRS:
                    raise ToolError(f"unknown attribute {k!r}; use one of {sorted(ATTRS)}")
                if not isinstance(v, str) or not v.strip():
                    raise ToolError(f"where.{k} must be the attribute's text, not {json.dumps(v)}")
                v = v.strip().upper()
                if k == "specimen" and kind not in (None, "lab", "micro_test", "micro_org", "micro_susc", "specimen"):
                    raise ToolError(f"records of kind {kind} have no specimen; name the item in concepts with get_values")
                if k in ("care_unit", "admit_source", "admission_type", "discharge") and kind not in (None, *ENC_KINDS):
                    raise ToolError(f"{k} is recorded on encounters only, not on kind {kind}")
                if k == "specimen":
                    v = self._specimen(v)
                if k == "specimen":   # the record's own specimen, or (organisms) the specimen of the test it came from
                    spec = "SELECT resource_id FROM events WHERE patient_id = ? AND kind = 'specimen' AND upper(concept) = ?"
                    sql.append(f"(json_extract(extra, '$.specimen_id') IN ({spec}) OR json_extract(extra, '$.derived_from') IN "
                               f"(SELECT resource_id FROM events WHERE patient_id = ? AND json_extract(extra, '$.specimen_id') IN ({spec})))")
                    args += [self._pid, v, self._pid, self._pid, v]
                elif k == "care_unit":
                    sql.append("EXISTS (SELECT 1 FROM json_each(json_extract(extra, '$.units')) WHERE upper(value) = ?)")
                    args.append(v)
                else:
                    sql.append(f"upper(json_extract(extra, '{ATTRS[k]}')) = ?")
                    args.append(v)
        if route:
            sql.append("upper(route) = ?")
            args.append(str(route).strip().upper())
        if kind:
            if kind not in KINDS:
                raise ToolError(f"unknown kind {kind!r}")
            sql.append("kind = ?")
            args.append(kind)
        window = resolve_window(window)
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
            else:   # a concept asked by product code means the records of that product, not all records of its name
                ors, oargs = [], []
                by_name = {c for h in (how or {}).values() if not h.get("codes") and not h.get("product") for c in h.get("all", h["resolved"])}
                names = [c for c in concepts if not how or c in by_name]
                if names:
                    ors.append("concept IN (%s)" % ",".join("?" * len(names)))
                    oargs += names
                for h in (how or {}).values():
                    if h.get("product"):
                        ors.append("upper(json_extract(extra, '$.product')) = ?")
                        oargs.append(h["product"].upper())
                    elif h.get("codes"):
                        ors.append(self._has_code(len(h["codes"])))
                        oargs += [c.upper() for c in h["codes"]]
                sql.append("(" + " OR ".join(ors or ["0"]) + ")")
                args += oargs
        return " AND ".join(sql), args

    def _specimen(self, asked: str) -> str:
        """This patient's specimen name for the one asked: exact, or the only one containing it as whole words."""
        own = sorted({r[0] for r in self._con.execute("SELECT DISTINCT upper(concept) FROM events WHERE patient_id = ? AND "
                                                      "kind = 'specimen' AND concept IS NOT NULL", (self._pid,))})
        if asked in own:
            return asked
        near = [s for s in own if re.search(r"(?<![0-9A-Z])" + re.escape(asked) + r"(?![0-9A-Z])", s)]
        if len(near) == 1:
            return near[0]
        if near:
            raise ToolError(f"several specimens match {asked!r}: {near}; use the exact name")
        return asked          # not a specimen of this patient: the query returns 0, which is the truth

    @staticmethod
    def _has_code(n: int) -> str:
        return ("EXISTS (SELECT 1 FROM json_each(json_extract(extra, '$.codes')) WHERE upper(value) IN (%s))" % ",".join("?" * n))

    def _elsewhere(self, concepts: Optional[list], kind: Optional[str], window: Optional[dict], route: Optional[str]) -> dict:
        """Where the same thing IS recorded when a kind has none of it: {kind: count} in the same window and route.
        Without concepts only medication kinds are comparable (an order, an administration, an ICU input, a dispense)."""
        if not kind or (not concepts and kind not in MED_KINDS):
            return {}
        names, how = self.resolve(concepts) if concepts else (None, {})
        if concepts and not names:
            return {}
        w, a = self._where(None, window, names, route, None, how)
        found = dict(self._con.execute(f"SELECT kind, COUNT(*) FROM events WHERE {w} GROUP BY kind", a))
        return {k: n for k, n in sorted(found.items(), key=lambda x: -x[1]) if k != kind and (concepts or k in MED_KINDS)}

    def _note_elsewhere(self, res: dict, concepts, kind, window, route) -> None:
        if res["count"]:
            return
        found = self._elsewhere(concepts, kind, window, route)
        if found:
            res["found_in"] = found
            res["note"] = (f"No record of kind {kind}, but this is recorded under: "
                           + ", ".join(f"{k} ({n})" for k, n in found.items()) + ". Call again with that kind.")

    def _whole_test(self, rows: list[dict], kind: Optional[str], w: str, a: list) -> list[dict]:
        """A microbiology test can find several organisms: never return only some of the last returned test's."""
        t = ((rows[-1].get("extra") or {}).get("derived_from")) if rows and kind == "micro_org" else None
        if not t:
            return rows
        have = {r["handle"] for r in rows}
        more = self._rows(self._con.execute(
            f"SELECT resource_id, concept, value_num, value_text, unit, time_local, time_end_local, route, extra FROM events "
            f"WHERE {w} AND json_extract(extra, '$.derived_from') = ? ORDER BY resource_id", a + [t]))
        return rows + [r for r in more if r["handle"] not in have]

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
            if not contains:   # "Chest Tube #1 output" -> "Chest Tube #1": a kind word inside the name is not part of it
                q2 = " ".join(t for t in q.split() if t not in CATEGORY and t not in CATEGORY_FILLER)
                if q2 and q2 != q:
                    exact2 = [c for c, n in normed.items() if n == q2]
                    if exact2:
                        out += exact2
                        how[req] = {"match": "exact", "resolved": exact2, "without": "kind words"}
                        continue
            if contains:
                out += contains
                how[req] = {"match": "contains", "resolved": contains[:10], "n": len(contains), "all": contains}
            elif "--" in req or _CODE.fullmatch(req.strip()):
                # a drug code (formulary code or NDC, e.g. FURO40I, MVI), or a composite Medication name
                # "Name--CODE--NDC_Package--..." as some questions write drugs: match any of its codes, else its name
                if "--" in req:
                    label = [r[0] for r in self._con.execute(
                        f"SELECT DISTINCT concept FROM events WHERE {w} AND upper(json_extract(extra, '$.product')) = ? "
                        f"AND concept IS NOT NULL", a + [req.strip().upper()])]
                    if label:
                        how[req] = {"match": "product", "resolved": label, "product": req.strip()}
                        out += label
                        continue
                parts = [x.strip() for x in req.split("--") if x.strip()]
                codes = [x for x in parts if _CODE.fullmatch(x)] + [x.split("_")[0] for x in parts if "_" in x]
                by_code = sorted(r[0] for r in self._con.execute(
                    f"SELECT DISTINCT concept FROM events WHERE {w} AND concept IS NOT NULL AND {self._has_code(len(codes))}",
                    a + [c.upper() for c in codes])) if codes else []
                how[req] = {"match": "code" if by_code else "none", "resolved": by_code, **({"codes": codes} if by_code else {})}
                if not by_code and len(parts) > 1:
                    by_code = [c for c, n in normed.items() if n == _norm(parts[0])]
                    how[req] = {"match": "name part" if by_code else "none", "resolved": by_code}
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
        # organisms: the test they came from, by name, and that test's specimen
        tests = {r["extra"]["derived_from"] for r in out if isinstance(r.get("extra"), dict) and r["extra"].get("derived_from")}
        if tests:
            qs = ",".join("?" * len(tests))
            info = {t: (c, json.loads(x or "{}").get("specimen_id")) for t, c, x in self._con.execute(
                f"SELECT resource_id, concept, extra FROM events WHERE patient_id = ? AND resource_id IN ({qs})", [self._pid, *tests])}
            for r in out:
                t = (r.get("extra") or {}).get("derived_from") if isinstance(r.get("extra"), dict) else None
                if t in info:
                    r["extra"]["test"] = info[t][0]
                    if info[t][1] and not r["extra"].get("specimen_id"):
                        r["extra"]["specimen_id"] = info[t][1]
        ids = {r["extra"]["specimen_id"] for r in out if isinstance(r.get("extra"), dict) and r["extra"].get("specimen_id")}
        if ids:   # the specimen a test was run on, by name (Observation.specimen -> Specimen.type)
            qs = ",".join("?" * len(ids))
            names = dict(self._con.execute(f"SELECT resource_id, concept FROM events WHERE patient_id = ? AND "
                                           f"kind = 'specimen' AND resource_id IN ({qs})", [self._pid, *ids]))
            for r in out:
                sid = (r.get("extra") or {}).get("specimen_id") if isinstance(r.get("extra"), dict) else None
                if sid in names:
                    r["extra"]["specimen"] = names[sid]
        return out

    def _log(self, name: str, args: dict, result: dict) -> dict:
        self.calls.append({"tool": name, "args": args, "n": result.get("count", len(result.get("rows", [])))})
        return result

    # ---------------------------------------------------------------- tools
    def get_values(self, agg: str, concepts: Optional[list[str]] = None, kind: Optional[str] = None,
                   window: Optional[dict] = None, route: Optional[str] = None, where: Optional[dict] = None) -> dict:
        concepts, kind, route, cats = split_categories(concepts, kind, route)
        if agg not in AGGS:
            raise ToolError(f"unknown agg {agg!r}")
        resolved, how = self.resolve(concepts, kind) if concepts else (None, {})
        w, a = self._where(kind, window, resolved, route, where, how)
        how = {k: {x: y for x, y in h.items() if x != "all"} for k, h in how.items()}
        window = resolve_window(window)
        sel = "SELECT resource_id, concept, value_num, value_text, unit, time_local, time_end_local, route, extra FROM events"
        n = self._con.execute(f"SELECT COUNT(*) FROM events WHERE {w}", a).fetchone()[0]
        res: dict = {"agg": agg, "count": n, "concepts": how, "kind": kind, "window": window, "route": route}
        if cats:
            res["category_terms"] = cats
        if concepts and not resolved:
            res.update(unmatched=list(concepts), note=UNMATCHED_NOTE)
        self._note_elsewhere(res, concepts, kind, window, route)
        if agg == "distinct":   # distinct concept names (e.g. distinct medications), with their first record
            names = [r[0] for r in self._con.execute(
                f"SELECT concept FROM events WHERE {w} AND concept IS NOT NULL GROUP BY concept ORDER BY MIN(time_local)", a)]
            # different medications = different Medication resources (products); records without one count by name
            n_distinct = self._con.execute(f"SELECT COUNT(DISTINCT coalesce(json_extract(extra, '$.med_ref'), concept)) "
                                           f"FROM events WHERE {w} AND concept IS NOT NULL", a).fetchone()[0]
            res["distinct_count"], res["names"] = n_distinct, names[:MAX_ROWS]
        if agg in ("count", "distinct") or n == 0:
            return self._log("get_values", {"agg": agg, "concepts": concepts, "kind": kind, "window": window}, res)
        if agg in ("latest", "first"):
            order = "DESC" if agg == "latest" else "ASC"
            cur = self._con.execute(f"{sel} WHERE {w} ORDER BY time_local {order}, resource_id LIMIT 1", a)
            res["rows"] = self._whole_test(self._rows(cur), kind, w, a)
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
               window: Optional[dict] = None, route: Optional[str] = None, where: Optional[dict] = None) -> dict:
        concepts, kind, route, cats = split_categories(concepts, kind, route)
        resolved, how = self.resolve(concepts, kind) if concepts else (None, {})
        w, a = self._where(kind, window, resolved, route, where, how)
        how = {k: {x: y for x, y in h.items() if x != "all"} for k, h in how.items()}
        window = resolve_window(window)
        n, lo, hi = self._con.execute(f"SELECT COUNT(*), MIN(time_local), MAX(time_local) FROM events WHERE {w}", a).fetchone()
        res = {"exists": n > 0, "count": n, "first_time": lo, "last_time": hi, "concepts": how, "kind": kind,
               "window": window, "route": route, **({"category_terms": cats} if cats else {}), "searched": {"kind": kind or "all kinds", "window": window or "whole record",
                            "concept_names_matched": resolved if resolved is not None else "any"}}
        if concepts and not resolved:
            res.update(unmatched=list(concepts), note=UNMATCHED_NOTE)
        self._note_elsewhere(res, concepts, kind, window, route)
        if n:
            res["rows"] = self._rows(self._con.execute(
                f"SELECT resource_id, concept, time_local FROM events WHERE {w} ORDER BY time_local DESC LIMIT 3", a))
        return self._log("exists", {"concepts": concepts, "kind": kind, "window": window}, res)

    def list_events(self, kind: str, window: Optional[dict] = None, limit: int = MAX_ROWS,
                    order: str = "newest", route: Optional[str] = None, where: Optional[dict] = None) -> dict:
        if order not in ORDERS:
            raise ToolError(f"order must be one of {ORDERS}")
        limit = max(1, min(int(limit or MAX_ROWS), MAX_ROWS))
        w, a = self._where(kind, window, None, route, where)
        window = resolve_window(window)
        direction = "DESC" if order == "newest" else "ASC"
        n = self._con.execute(f"SELECT COUNT(*) FROM events WHERE {w}", a).fetchone()[0]
        rows = self._rows(self._con.execute(
            f"SELECT resource_id, concept, value_num, value_text, unit, time_local, time_end_local, route, extra "
            f"FROM events WHERE {w} ORDER BY time_local {direction}, resource_id LIMIT {limit}", a))
        rows = self._whole_test(rows, kind, w, a)
        res = {"count": n, "rows": rows, "truncated": n > len(rows), "order": order, "window": window}
        self._note_elsewhere(res, None, kind, window, route)
        return self._log("list_events", {"kind": kind, "window": window, "limit": limit, "order": order}, res)

    def search_records(self, query: str, kind: Optional[str] = None, window: Optional[dict] = None, k: int = 10) -> dict:
        if self._retriever is None:
            raise ToolError("search is not available")
        from src.retrieval.planned_search import planned_topk
        from src.retrieval.query_plan import QueryPlan, plan
        p = plan(query, self._cidx)
        if kind:
            p.resource_types = [KIND_TO_TYPE.get(kind, "Observation")]
        window = resolve_window(window)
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
        return self._log("search_records", {"query": query, "kind": kind, "window": window}, {"count": len(rows), "rows": rows, "kind": kind,
                                                                                       "window": resolve_window(window)})

    def patient_info(self) -> dict:
        """This patient's gender and birth date (the Patient resource)."""
        g, b = self._con.execute("SELECT gender, birth_date FROM patients WHERE patient_id = ?", (self._pid,)).fetchone() or (None, None)
        row = {k: v for k, v in {"handle": self._handle(self._pid), "concept": "Patient", "gender": g, "birth_date": b}.items() if v}
        return self._log("patient_info", {}, {"count": 1, "rows": [row], "kind": "patient"})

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
