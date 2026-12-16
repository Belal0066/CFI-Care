"""
Typed final answer for the record agent (rag-v2): the model REFERENCES evidence, code RENDERS the answer.

The model ends by calling `final_answer` with:
    kind   value | list | count | boolean | not_in_record | cannot_determine
    call   the id ("C1", "C2", ...) of the tool call whose result answers the question
    rows   the handles ("E3", ...) of the rows of that result it relies on (value, list)
    field  which field of those rows is the answer: value | time | end_time | name | route
It never types a number, date or name: `render` reads them from the referenced rows, formats them and
attaches the citations; a yes/no is derived from the referenced call's count, never typed by the model.

`validate` checks that the referenced evidence answers the QUESTION, not only that it exists:
  - provenance: the call exists, and every row was returned by that call (so by this patient's tools);
  - shape: a count question needs a count; a yes/no question a boolean or not_in_record;
  - order: "first"/"last"/"highest"/"lowest" needs that aggregation, or the selected row is that extreme
    of a complete (untruncated) result; free-text search results are not ordered;
  - time: a question restricted in time needs a call with a window;
  - concept: concept names the call resolved must be named in the question;
  - record kind: a kind the question's wording rules out (e.g. a diagnosis for "prescribed") fails;
  - absence: not_in_record needs an `exists` call that matched the concept and returned 0, and a "no" or
    an absence is re-checked in the other record kinds (`recheck(concepts, window)` -> count there).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Callable, Optional

from src.agent.when import window_for
from src.fhirdb.tools import MED_KINDS

KINDS = ["value", "list", "count", "boolean", "not_in_record", "cannot_determine"]
FIELDS = {"value": None, "time": "time_local", "end_time": "time_end_local", "name": "concept", "route": "route",
          "gender": "gender", "birth_date": "birth_date", "care_unit": ("extra", "units"),
          "admission_type": ("extra", "type"), "admit_source": ("extra", "admit_source"),
          "discharge": ("extra", "discharge"), "specimen": ("extra", "specimen"),
          "interpretation": ("extra", "interpretation")}
FIELD_ALIASES = {"value_num": "value", "value_text": "value", "concept": "name", "time_local": "time",
                 "time_end_local": "end_time"}          # the row's own column names, as models often give them

FINAL_SCHEMA = {"type": "function", "function": {
    "name": "final_answer",
    "description": ("Give the answer by referencing tool results; do not type values. kind: value (one row's field), "
                    "list (several rows' field), count (the call's count), boolean (yes/no from the call's count), "
                    "not_in_record (an exists call that returned 0), cannot_determine."),
    "parameters": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": KINDS},
        "call": {"type": "string", "description": "id of the tool call that answers the question, e.g. C2"},
        "rows": {"type": "array", "items": {"type": "string"}, "description": "row handles of that call, e.g. [\"E3\"]"},
        "field": {"type": "string", "enum": list(FIELDS)}},
        "required": ["kind"], "additionalProperties": False}}}

REF_LINE = re.compile(r"^\s*reference date[^:\n]*:\s*\d{4}-\d{2}-\d{2}\.?\s*", re.I | re.M)
TEMPORAL_NOISE = re.compile(r"\b(?:last|this|next)\s+(?:year|month|week|night)\b", re.I)
WANT = [("first", re.compile(r"\b(?:first|earliest|initial)\b", re.I)),
        ("latest", re.compile(r"\b(?:last|latest|most recent)\b", re.I)),
        ("max", re.compile(r"\b(?:highest|maximum|max|peak)\b", re.I)),
        ("min", re.compile(r"\b(?:lowest|minimum|min)\b", re.I))]
COUNT_Q = re.compile(r"\b(?:how many|number of|count|quantity of|total number)\b", re.I)
YESNO_Q = re.compile(r"^\W*(?:has|have|had|did|does|do|is|was|were|are)\b|\bwas it\b|\bwere they\b|"
                     r"^\W*check (?:if|whether)\b", re.I)
# "Can you tell me / Do you know / Could you check ..." wraps the real question: if/whether -> yes/no, wh- -> not
WRAPPER = re.compile(r"^\W*(?:can|could|would|will|do|did)\s+you\s+(?:please\s+)?(?:tell me|know|let me know|check|"
                     r"find out|confirm|determine|identify|specify|say|see)\b\s*", re.I)
WH = re.compile(r"^\W*(?:what|when|which|how|who|where|whose)\b", re.I)
IFQ = re.compile(r"^\W*(?:if|whether)\b", re.I)
TIME_Q = re.compile(r"\b(?:since|until|before|after|ago|yesterday|today|during|between|"
                    r"(?:this|last) (?:year|month|week))\b|\bin \d{4}\b|\b\d{1,2}/\d{4}\b|\b\d{1,2}/\d{1,2}/\d{4}\b", re.I)
KIND_CUES = [(re.compile(r"\bprescri", re.I), {"med_request"}),
             (re.compile(r"\b(?:administered|given|intakes?)\b", re.I), set(MED_KINDS)),
             (re.compile(r"\bdiagnos", re.I), {"condition"}),
             (re.compile(r"\b(?:microbiolog|cultures?\b|organisms?\b|swab)", re.I), {"micro_test", "micro_org", "micro_susc", "specimen"}),
             (re.compile(r"\blab(?:oratory)?\b", re.I), {"lab"}),
             (re.compile(r"\bprocedures?\b", re.I), {"procedure"}),
             (re.compile(r"\boutputs?\b", re.I), {"output"})]
# what the question asks for, to check the referenced field (the concept's own words are removed first)
WHEN_Q = re.compile(r"^\W*when\b|\b(?:what|which)\s+(?:time|date|day)\b|\bat what time\b|\btiming\b", re.I)
TIME_WORDS = re.compile(r"\b(?:when|time|times|date|dates|day|timing|o'clock)\b", re.I)
NAME_Q = re.compile(r"\bnames?\b|\b(?:which|what)\s+(?:was|is|were|are)\s+the\s+(?:\w+\s+)?(?:drug|medication|medicine|organism|"
                    r"specimen|diagnosis|procedure)\b|\b(?:which|what)\s+(?:kind|type|output|drug|medication|medicine|lab|test|procedure|"
                    r"diagnosis|organism|specimen|unit|careunit|intake|input)\b", re.I)
SPECIMEN_Q = re.compile(r"\bspecimens?\b", re.I)
ORGANISM_Q = re.compile(r"\borganisms?\b", re.I)
STOP = {"the", "and", "of", "for", "with", "unspecified", "test", "tests", "level", "total", "count", "value", "other"}


def _question(q: str) -> str:
    return REF_LINE.sub("", q or "").strip()


def _yes_no(q: str) -> bool:
    m = WRAPPER.match(q)
    if m:
        rest = q[m.end():]
        return bool(IFQ.match(rest)) or (not WH.match(rest) and bool(YESNO_Q.match(rest)))
    return bool(YESNO_Q.search(q))


def _without(q: str, names: list) -> str:
    """The question with the concept names it mentions removed (their words must not set the question's shape)."""
    for n in sorted({str(x) for x in names if x}, key=len, reverse=True):
        q = re.sub(re.escape(n), " ", q, flags=re.I)
    return q


def _stems(s: str) -> set[str]:
    return {t[:5] for t in _tokens(s)}


def _concept_named(q: str, requested: list, res: dict) -> bool:
    """The call's concept is the question's: a resolved name, or a requested name (any word form, or a code) is in it."""
    if any(_tokens(n) & _tokens(q) or n.casefold() in q.casefold() for n in _resolved(res)):
        return True
    return any(str(r).casefold() in q.casefold() or (_stems(str(r)) and _stems(str(r)) <= _stems(q)) for r in requested or [])


def _tokens(s: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9#]+", (s or "").casefold()) if len(t) >= 3 and t not in STOP}


def fmt_number(v) -> str:
    d = Decimal(str(v))
    return str(int(d)) if d == d.to_integral_value() else format(d.normalize(), "f")


def fmt_time(t: str) -> str:
    return str(t).replace("T", " ")[:16]


def _field_value(row: dict, field: str, last: bool = False) -> Optional[str]:
    if isinstance(FIELDS.get(field), tuple):
        v = (row.get("extra") or {}).get(FIELDS[field][1]) if isinstance(row.get("extra"), dict) else None
        if isinstance(v, list):          # e.g. the care units of a stay, in order: the first, or the last one asked
            v = (v[-1] if last else v[0]) if v else None
        return v
    if field == "value":
        if row.get("value_num") is not None:
            return (fmt_number(row["value_num"]) + (" " + row["unit"] if row.get("unit") else "")).strip()
        return row.get("value_text")
    v = row.get(FIELDS[field])
    return fmt_time(v) if field in ("time", "end_time") and v else v


def _resolved(result: dict) -> list[str]:
    out: list[str] = []
    for how in (result.get("concepts") or {}).values():
        out += how.get("resolved") or []
    return out


def _wants(q: str) -> Optional[str]:
    q = TEMPORAL_NOISE.sub(" ", q)
    for name, rx in WANT:
        if rx.search(q):
            return name
    return None


def validate(question: str, fa: dict, calls: dict[str, dict],
             recheck: Optional[Callable[[list, Optional[dict]], int]] = None) -> list[str]:
    """Problems with a final answer (empty list = valid). calls: id -> {tool, args, result, handles}."""
    q = _question(question)
    kind = fa.get("kind")
    if kind not in KINDS:
        return [f"kind must be one of {KINDS}"]
    if kind == "cannot_determine":
        return []
    if kind == "not_in_record" and str(fa.get("call") or "") not in calls:
        # the reference is missing, not the evidence: the last exists call that returned 0 (all checks below still apply)
        fa["call"] = next((i for i in reversed(list(calls)) if calls[i]["tool"] == "exists" and not calls[i]["result"].get("count")), None)
    c = calls.get(str(fa.get("call") or ""))
    if c is None:
        return [f"call {fa.get('call')!r} is not one of the tool calls made ({', '.join(calls) or 'none'})"]
    res, args, tool = c["result"], c["args"], c["tool"]
    if fa.get("field") in FIELD_ALIASES:
        fa["field"] = FIELD_ALIASES[fa["field"]]
    p: list[str] = []
    # shape of the question (the concept's own words, e.g. "Reticulocyte Count", do not count)
    used = [c for c in args.get("concepts") or [] if c not in (res.get("category_terms") or [])]   # not category words
    qs = _without(q, used + _resolved(res))
    if COUNT_Q.search(qs) and kind not in ("count", "not_in_record"):
        p.append("the question asks how many: answer with kind=count from a count/distinct/list call")
    if _yes_no(qs) and kind not in ("boolean", "not_in_record"):
        p.append("the question is a yes/no question: answer with kind=boolean")
    # time restriction: the window computed from the question's phrase, exactly; else at least some window
    want_w = window_for(question)
    got_w = {k: v for k, v in (res.get("window") or {}).items() if v}
    if want_w is not None and got_w != want_w and not (kind == "not_in_record" and not want_w):
        p.append(f"the question's time phrase means window {json.dumps(want_w)}, but the referenced call used "
                 f"{json.dumps(got_w or None)}; repeat the call with exactly that window")
    elif want_w is None and TIME_Q.search(q) and not got_w:
        p.append("the question is restricted in time, but the referenced call has no window")
    # concepts named in the question
    names = _resolved(res)
    if names and not _concept_named(q, args.get("concepts") or [], res):
        p.append(f"the call's concept {names[:3]} is not the concept the question names")
    # record kind
    if res.get("kind") or args.get("kind"):
        k = res.get("kind") or args.get("kind")
        cued = [ks for rx, ks in KIND_CUES if rx.search(q)]
        if cued and k not in set().union(*cued):
            p.append(f"the question's wording does not fit record kind {k!r}")
    if kind in ("value", "list"):
        if tool == "patient_info" and fa.get("field") in ("gender", "birth_date"):
            p = [x for x in p if "time phrase" not in x and "restricted in time" not in x]
        rows = fa.get("rows") or []
        field = fa.get("field")
        if not rows:
            p.append("kind=value/list needs rows: the handles of the rows that hold the answer")
        if field not in FIELDS:
            p.append(f"field must be one of {list(FIELDS)}")
        own = {r.get("handle"): r for r in res.get("rows") or [] if isinstance(r, dict)}
        bad = [h for h in rows if h not in own]
        if bad:
            p.append(f"rows {bad} were not returned by call {fa.get('call')}")
        if p:
            return p
        if any(_field_value(own[h], field) in (None, "") for h in rows):
            p.append(f"the referenced rows have no {field}")
        f = fa.get("field")
        qt = TEMPORAL_NOISE.sub(" ", qs)
        if f in ("time", "end_time") and not TIME_WORDS.search(qt):
            p.append("the question asks for a value or a name, not a time: reference the field that holds it")
        elif WHEN_Q.search(qt) and f not in ("time", "end_time", "birth_date"):
            p.append("the question asks when: answer with field=time (or end_time)")
        elif f == "value" and NAME_Q.search(qt) and not re.search(r"\b(?:value|result|measurement|level|amount|dose|dosage|weight|how much)\b", qt, re.I):
            p.append("the question asks for the specimen: answer with field=specimen of a lab or microbiology row"
                     if SPECIMEN_Q.search(qt) else "the question asks for a name: answer with field=name")
        elif f == "value" and ORGANISM_Q.search(qt):
            p.append("the question asks for an organism: answer with field=name")
        chosen = [own[h] for h in rows]
        if ORGANISM_Q.search(q) and (res.get("kind") or args.get("kind")) not in (None, "micro_org"):
            p.append('organisms are records of kind micro_org, not of the test; use get_values or list_events with '
                     'kind=micro_org (and where={"specimen": ...} if the question names a specimen)')
        spec = _named(q, [_extra(r, "specimen") for r in res.get("rows") or [] if isinstance(r, dict)])
        if spec and any(_extra(r, "specimen") != spec for r in chosen):
            p.append(f"the question names the specimen {spec!r}, but a referenced row is from another specimen")
        want = _wants(qs)
        if want and kind in ("value", "list"):      # a list answer to "the last ..." must be the last rows too
            p += _order_problems(want, tool, args, res, chosen, _scope_rows(q, res))
        return p
    if kind == "count":
        if tool not in ("get_values", "list_events", "exists") or (tool == "get_values" and args.get("agg") not in ("count", "distinct")):
            p.append("kind=count needs a get_values call with agg=count or distinct, or an exists/list_events call")
        if res.get("unmatched"):
            p.append("that call matched no record name, so its count is not a count of the concept")
        elif res.get("found_in"):
            p.append(f"that kind has none, but there are records under {res['found_in']}; count those")
        return p
    # boolean and not_in_record
    if tool not in ("exists", "get_values", "list_events"):
        p.append("yes/no and absence need an exists, get_values or list_events call")
        return p
    n = res.get("count") or 0
    if kind == "not_in_record" and n:
        p.append("not_in_record needs a call that returned 0 records")
    if (kind == "not_in_record" or n == 0):
        concepts = args.get("concepts")
        k = res.get("kind") or args.get("kind")
        if not concepts and k in MED_KINDS and recheck is not None:
            # a medication may be recorded as an order, an administration, an ICU input or a dispense
            by_route = (args["route"],) if args.get("route") else ()      # the same route, when the call had one
            m = sum(recheck(None, args.get("window"), o, *by_route) for o in MED_KINDS if o != k)
            if m:
                p.append(f"there are {m} record(s) in the other medication record kinds in that window "
                         f"({', '.join(o for o in MED_KINDS if o != k)}); look there before answering no")
        if concepts and recheck is not None:
            m = recheck(concepts, args.get("window"))
            if m:
                p.append(f"the concept has {m} record(s) in other record kinds in that window; look there before "
                         f"answering no")
        if res.get("unmatched") and not any("other record kinds" in x for x in p):
            p.append("no record name matched that concept, which is not evidence of absence; search without the "
                     "concept, or by another name")
    return p


def _extra(row: dict, key: str) -> Optional[str]:
    return row["extra"].get(key) if isinstance(row.get("extra"), dict) else None


def _named(q: str, values: list) -> Optional[str]:
    """The longest of these recorded texts that the question names, as whole words."""
    hit = [v for v in {str(x) for x in values if x} if re.search(r"(?<![0-9a-z])" + re.escape(v.casefold()) + r"(?![0-9a-z])", q.casefold())]
    return max(hit, key=len) if hit else None


def _scope_rows(q: str, res: dict) -> Optional[list[dict]]:
    """The rows the question is about, when it names a specimen or a record name found in the result; else None."""
    rows = [r for r in res.get("rows") or [] if isinstance(r, dict)]
    spec, name = _named(q, [_extra(r, "specimen") for r in rows]), _named(q, [r.get("concept") for r in rows])
    if not spec and not name:
        return None
    return [r for r in rows if (not spec or _extra(r, "specimen") == spec) and (not name or r.get("concept") == name)]


def _order_problems(want: str, tool: str, args: dict, res: dict, chosen: list[dict], scope: Optional[list] = None) -> list[str]:
    agg = args.get("agg") if tool == "get_values" else None
    order = res.get("order") if tool == "list_events" else None
    if (want, order) in (("first", "oldest"), ("latest", "newest")):
        # the list is sorted from the end the question asks about: its first row in scope is the extreme, even if truncated
        sc = scope if scope is not None else [r for r in res.get("rows") or [] if isinstance(r, dict)]
        if sc and all(any(r is s for s in sc) and r.get("time_local") == sc[0].get("time_local") for r in chosen):
            return []
        return [f"the question asks for the {want} one, but the referenced rows are not the {want} matching rows of that list"]
    if agg == want or (want == "first" and order == "oldest" and len(chosen) == 1 and chosen[0] is (res.get("rows") or [None])[0]):
        return []
    if want == "latest" and order == "newest" and chosen and chosen[0] is (res.get("rows") or [None])[0]:
        return []
    if tool == "search_records":
        return [f"the question asks for the {want} one; search results are not ordered, use get_values or list_events"]
    rows = [r for r in res.get("rows") or [] if isinstance(r, dict)]
    complete = not res.get("truncated") and agg in (None, "all", "trend") and tool in ("get_values", "list_events")
    if complete and rows:
        if want in ("first", "latest"):
            ts = [r.get("time_local") or "" for r in rows]
            target = min(ts) if want == "first" else max(ts)
            if all((r.get("time_local") or "") == target for r in chosen):
                return []
        else:
            vs = [r["value_num"] for r in rows if r.get("value_num") is not None]
            target = (max(vs) if want == "max" else min(vs)) if vs else None
            if vs and all(r.get("value_num") == target for r in chosen):
                return []
    shown = agg or (f"list_events order={order}" if order else tool)
    return [f"the question asks for the {want} one, but the referenced call is {shown}"]


def render(fa: dict, calls: dict[str, dict], question: str = "") -> tuple[str, list[str]]:
    """(answer text, cited handles) for a VALID final answer."""
    kind = fa["kind"]
    c = calls.get(str(fa.get("call") or "")) or {}
    res = c.get("result") or {}
    if kind == "count":
        n = res["distinct_count"] if res.get("agg") == "distinct" else res.get("count", 0)
        return f"Answer: {n}", []
    if kind == "boolean":
        return ("Answer: Yes." if res.get("count") else "Answer: No."), []
    if kind == "not_in_record":
        return "Answer: Not in this record.", []
    own = {r.get("handle"): r for r in res.get("rows") or [] if isinstance(r, dict)}
    rows = list(dict.fromkeys(fa.get("rows") or []))
    if fa["field"] == "name" and ORGANISM_Q.search(_question(question)) and _wants(_question(question)) in ("first", "latest"):
        tests = {_extra(own[h], "derived_from") for h in rows} - {None}     # one test, all the organisms it found
        rows += [h for h, r in own.items() if h not in rows and _extra(r, "derived_from") in tests]
    last = _wants(_question(question)) == "latest"
    vals = list(dict.fromkeys(_field_value(own[h], fa["field"], last) for h in rows))
    return f"Answer: {'; '.join(vals)} [{', '.join(rows)}]", rows
