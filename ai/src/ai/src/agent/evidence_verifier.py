"""
Deterministic evidence verification for the record agent (rag-v2). No LLM.

Checks one draft answer against what the tools actually returned, and records where each stated value
comes from (claim -> handle or tool call -> resource id):
  1. every number and date stated in the answer is bound to a source:
       - a query parameter: it is in the question, or is a time-window edge the agent passed to a tool
         (these restate the question; they are not claims about the record);
       - a computed result of a tool call (count, mean, change, first/last time found);
       - a record: one the same sentence cites, or, for an uncited sentence, any record a tool returned.
     A date stated with a time must match a record to the minute. If the question asks for the first or the
     latest value and the value's only source is a get_values call with the opposite aggregation, it fails;
  2. every citation handle was issued by a tool in this conversation (no invented handles);
  3. an answer that says the record has nothing ("no", "none", "not in this record") is allowed
     only after an empty search: some structured call returned 0, and the same search re-run
     over ALL record kinds (kind filter dropped, same window and concepts) also returns 0.

This is the system's own check; the evaluation scorers (eval/grounding.py) read answers with
their own code so that the system cannot pass them by construction.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

HANDLE = re.compile(r"\[((?:E\d{1,4})(?:\s*,\s*E\d{1,4})*)\]")
ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2})?)?")
CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\b")
NUM = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?![\d.]|\.\d)")   # "40mg" reads 40; "FURO40I" reads nothing
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
ABSENCE = re.compile(r"^\s*(?:answer:\s*)?(?:no\b|none\b|not in this record|there (?:is|are|were|was) no\b|"
                     r"the (?:patient|record) (?:has|had|did) not?\b|0\b)", re.I)
AGG_KEYS = ("count", "mean", "n_numeric", "change_first_to_last")
TIME_KEYS = ("first_time", "last_time")
WANTS_FIRST = re.compile(r"\b(?:first|earliest|initial)\b", re.I)
WANTS_LAST = re.compile(r"\b(?:last|latest|most recent|newest)\b", re.I)


@dataclass
class Verdict:
    ok: bool
    problems: list[str] = field(default_factory=list)
    checked_values: int = 0
    absence_claim: bool = False
    bindings: list[dict] = field(default_factory=list)


def _dec(s: str) -> Optional[Decimal]:
    try:
        return Decimal(s).normalize()
    except InvalidOperation:
        return None


def values_in(text: str) -> tuple[set, set]:
    """(numbers, dates) stated in a text. Dates are (y, m, d) or (y, m, d, h, mi); their digits and clock
    times are not read again as numbers, and UUIDs are ignored."""
    t = UUID.sub(" ", text or "")
    dates: set = set()
    for m in ISO.finditer(t):
        y, mo, d, h, mi = m.groups()
        dates.add((int(y), int(mo), int(d)))
        if h is not None:
            dates.add((int(y), int(mo), int(d), int(h), int(mi)))
    t2 = CLOCK.sub(" ", ISO.sub(" ", t))
    nums = {v for v in (_dec(x) for x in NUM.findall(t2.replace(",", ""))) if v is not None}
    return nums, dates


def _show(n: Decimal) -> str:
    """A number as written, never in exponent form ("40", not "4E+1")."""
    s = format(n, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _show_date(d: tuple) -> str:
    return "%04d-%02d-%02d" % d[:3] + (" %02d:%02d" % d[3:] if len(d) > 3 else "")


def _sentences(answer: str) -> list[tuple[str, list[str]]]:
    out = []
    for line in (answer or "").splitlines():
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(])", line):
            if s.strip():
                hs = [h.strip() for m in HANDLE.finditer(s) for h in m.group(1).split(",")]
                out.append((HANDLE.sub(" ", s), hs))
    return out


def _clock_values(text: str) -> set:
    """A date stated with a separate clock time ("on 2150-01-02 at 09:00"). Paired only when the sentence has
    exactly one date, so two dates and one time never make an invented date-time."""
    t = UUID.sub(" ", text or "")
    all_days = {tuple(map(int, m.groups()[:3])) for m in ISO.finditer(t)}
    days = [tuple(map(int, m.groups()[:3])) for m in ISO.finditer(t) if m.group(4) is None]
    clocks = [(int(a), int(b)) for a, b in CLOCK.findall(ISO.sub(" ", t))]
    if len(all_days) != 1 or len(days) != 1:
        return set()
    return {days[0] + c for c in clocks}


def _params(question: str, calls: list[dict]) -> tuple[set, set]:
    """Numbers and dates that restate the query: from the question, and the window edges the agent passed."""
    nums, dates = values_in(question or "")
    for c in calls or []:
        w = (c.get("args") or {}).get("window") or {}
        for k in ("from", "to"):
            if isinstance(w, dict) and w.get(k):
                n2, d2 = values_in(str(w[k])[:10])
                dates |= d2
    nums |= {Decimal(d[0]) for d in dates}          # a year alone ("in 2146") restates a date of the query
    return nums, dates


def _matches(n: Decimal, pool: set) -> bool:
    if n in pool:
        return True
    exp = n.as_tuple().exponent      # a rounded value (12.35 stated as 12.4) is accepted at the stated precision
    return isinstance(exp, int) and any(e.quantize(Decimal(1).scaleb(exp)) == n for e in pool)


def verify(answer: str, evidence: dict[str, str], aggregates: list[dict],
           recheck_empty: Optional[Callable[[], int]] = None, question: str = "",
           calls: Optional[list[dict]] = None) -> Verdict:
    """evidence: handle -> record text the tools returned. aggregates: the tool results' computed fields.
    recheck_empty: re-runs the last empty structured search at its proper scope; returns its count.
    calls: [{"tool", "args", "handles"}] in call order, for parameters, provenance and the intent check."""
    v = Verdict(ok=True)
    calls = calls or []
    agg_nums = {d for a in aggregates for k in AGG_KEYS if isinstance(a.get(k), (int, float))
                for d in (_dec(repr(round(float(a[k]), 6))), _dec(str(a[k]))) if d is not None}
    agg_dates: set = set()
    for a in aggregates:
        for k in TIME_KEYS:
            if a.get(k):
                agg_dates |= values_in(str(a[k]))[1]
    p_nums, p_dates = _params(question, calls)
    per_handle = {h: values_in(t) for h, t in evidence.items()}
    want = "first" if WANTS_FIRST.search(question or "") else ("latest" if WANTS_LAST.search(question or "") else None)
    by_handle_agg: dict[str, set] = {}
    for c in calls:
        agg = c.get("ordered") or ((c.get("args") or {}).get("agg") if c.get("tool") == "get_values" else c.get("tool"))
        for h in c.get("handles") or []:
            by_handle_agg.setdefault(h, set()).add(agg)

    def bind(value, shown, hs, kind):
        pool_hs = hs or list(evidence)
        src = [h for h in pool_hs if (_matches(value, per_handle[h][0]) if kind == "num" else value in per_handle[h][1])]
        return src

    cited_any = False
    for i, (sent, hs) in enumerate(_sentences(answer)):
        for h in hs:
            if h not in evidence:
                v.problems.append(f"citation [{h}] was not returned by any tool")
        cited_any = cited_any or bool(hs)
        hs_ok = [h for h in hs if h in evidence]
        nums, dates = values_in(sent)
        dates |= _clock_values(sent)
        for n in nums:
            v.checked_values += 1
            shown = _show(n)
            if n in agg_nums:
                v.bindings.append({"sentence": i, "value": shown, "source": "computed"})
                continue
            src = bind(n, shown, hs_ok, "num")
            if src:
                v.bindings.append({"sentence": i, "value": shown, "source": "record", "handles": src})
                continue
            if n in p_nums:
                v.bindings.append({"sentence": i, "value": shown, "source": "query parameter"})
                continue
            v.problems.append(f"the value {shown} is not in the cited records" if hs else
                              f"the value {shown} is not in any record the tools returned and is not a computed result")
        for d in dates:
            v.checked_values += 1
            shown = _show_date(d)
            if d in agg_dates:
                v.bindings.append({"sentence": i, "value": shown, "source": "computed"})
                continue
            src = bind(d, shown, hs_ok, "date")
            if src:
                v.bindings.append({"sentence": i, "value": shown, "source": "record", "handles": src})
                continue
            if d in p_dates:
                v.bindings.append({"sentence": i, "value": shown, "source": "query parameter"})
                continue
            v.problems.append(f"the date {shown} is not in the cited records" if hs else
                              f"the date {shown} is not in any record the tools returned")
    # intent: the first value bound to records must not come only from the opposite aggregation
    if want:
        opposite = "latest" if want == "first" else "first"
        for b in v.bindings:
            if b["source"] != "record" or b["sentence"] != 0:
                continue
            aggs = set().union(*(by_handle_agg.get(h, set()) for h in b["handles"]))
            if aggs and aggs <= {opposite}:
                v.problems.append(f"the question asks for the {want} value, but {b['value']} comes from a "
                                  f"get_values call with agg={opposite}")
                break
    first = (answer or "").strip().splitlines()[0] if (answer or "").strip() else ""
    if ABSENCE.search(first) and not cited_any:
        v.absence_claim = True
        if recheck_empty is None:
            v.problems.append("the answer says the record has nothing, but no structured search came back empty")
        else:
            n = recheck_empty()
            if n:
                v.problems.append(f"the answer says the record has nothing, but the same search over all record "
                                  f"kinds finds {n} record(s); look at them before answering")
    v.ok = not v.problems
    return v


def record_text(row: dict) -> str:
    """The text of one tool row, as the verifier reads it (handle removed)."""
    return json.dumps({k: v for k, v in row.items() if k != "handle"}, ensure_ascii=False, default=str)


def collect(result: Any, evidence: dict[str, str], aggregates: list[dict]) -> None:
    """Add one tool result's rows (by handle) and computed fields to the verifier's inputs."""
    if not isinstance(result, dict):
        return
    for r in result.get("rows") or []:
        if isinstance(r, dict) and r.get("handle"):
            evidence[r["handle"]] = record_text(r)
    aggregates.append({k: result[k] for k in AGG_KEYS + TIME_KEYS if k in result})
