"""
Deterministic query planning for record retrieval (rag-v2): what the question asks about, read by
code, not by the LLM. Rules were written from DEV questions only (FHIR-AgentBench dev patients).

- resource types:   "prescribed/drug/dose" -> medications, "hospital/ICU/admission/stay" -> encounters,
                    "test/lab/weight/blood pressure/output" -> observations, "diagnos-" -> conditions,
                    "procedure" -> procedures. Several matches are unioned; none means no type filter.
- date range:       "since MM/YYYY|MM/DD/YYYY|YYYY", "in MM/YYYY", "on MM/DD/YYYY"; relative forms
                    ("this year", "last month", "N days/months/years ago", "MM/this year") only when a
                    reference time is given (an "Assume the current time is ..." or "Reference date ..."
                    line). Bounds get one day of margin each side (offsets, rounding).
- concepts:         cohort concept names (concept_vocab.py) found in the question, longest first.
- order:            "last/latest/most recent" or "first/earliest", when a concept is named.

The patient filter is never part of the plan: it is always applied by the retriever itself.
"""
from __future__ import annotations

import calendar
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

TYPE_RULES = [
    (re.compile(r"\b(prescri\w*|drugs?|medications?|medicines?|doses?|ordered|orders?)\b"),
     ["MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement"]),
    (re.compile(r"\b(hospitals?|admi(?:t|tted|ssions?)|icu|intensive care|stays?|discharg\w*|careunit|care unit|visits?|checked into|length of stay)\b"),
     ["Encounter"]),
    (re.compile(r"\b(tests?|labs?|laboratory|microbiology|specimens?|organisms?|cultures?|weights?|heights?|blood pressure|"
                r"heart rate|respiratory rate|temperature|o2|oxygen|output|intake|inputs?|foley|urine|values?|measured|"
                r"measurements?|levels?|vitals?)\b"),
     ["Observation", "Specimen"]),
    (re.compile(r"\bdiagnos\w*\b"), ["Condition"]),
    (re.compile(r"\b(procedures?|surgery|operations?)\b"), ["Procedure"]),
]
STOP_CONCEPTS = {"test", "tests", "value", "values", "total", "amount", "name", "time", "first", "last", "dose", "drug",
                 "visit", "hospital", "admission", "patient", "date", "day", "days", "type", "number", "count", "other",
                 "unknown", "none", "this", "year", "month", "change", "difference", "since", "blood", "urine"}
ORDER_LAST = re.compile(r"\b(last|latest|most recent|most recently|recent)\b", re.I)
ORDER_FIRST = re.compile(r"\b(first|earliest)\b", re.I)
REF_TIME = re.compile(r"(?:current time is|reference date[^:]*:)\s*(\d{4})-(\d{2})-(\d{2})", re.I)


@dataclass
class QueryPlan:
    resource_types: list[str] = field(default_factory=list)
    date_from: Optional[float] = None      # unix seconds, inclusive
    date_to: Optional[float] = None
    concepts: list[str] = field(default_factory=list)
    order: Optional[str] = None             # "last" | "first" | None


def _ts(y: int, m: int, d: int) -> float:
    return datetime(y, m, d, tzinfo=timezone.utc).timestamp()


def _month_end(y: int, m: int) -> float:
    return _ts(y, m, calendar.monthrange(y, m)[1]) + 86400


def _add_months(y: int, m: int, n: int) -> tuple[int, int]:
    t = y * 12 + (m - 1) + n
    return t // 12, t % 12 + 1


def parse_dates(q: str) -> tuple[Optional[float], Optional[float]]:
    ql = q.lower()
    ref = REF_TIME.search(q)
    now = (int(ref.group(1)), int(ref.group(2)), int(ref.group(3))) if ref else None
    lo = hi = None
    if m := re.search(r"\bsince (\d{1,2})/(\d{1,2})/(\d{4})\b", ql):
        lo = _ts(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    elif m := re.search(r"\bsince (\d{1,2})/(\d{4})\b", ql):
        lo = _ts(int(m.group(2)), int(m.group(1)), 1)
    elif m := re.search(r"\bsince (\d{4})\b", ql):
        lo = _ts(int(m.group(1)), 1, 1)
    elif m := re.search(r"\b(?:on) (\d{1,2})/(\d{1,2})/(\d{4})\b", ql):
        lo = _ts(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        hi = lo + 86400
    elif m := re.search(r"\b(?:in|during) (\d{1,2})/(\d{4})\b", ql):
        y, mo = int(m.group(2)), int(m.group(1))
        lo, hi = _ts(y, mo, 1), _month_end(y, mo)
    elif now:
        y, mo, d = now
        if m := re.search(r"\b(\d{1,2})/this year\b", ql):
            lo, hi = _ts(y, int(m.group(1)), 1), _month_end(y, int(m.group(1)))
        elif re.search(r"\bthis year\b", ql):
            lo = _ts(y, 1, 1)
        elif re.search(r"\bthis month\b", ql):
            lo = _ts(y, mo, 1)
        elif re.search(r"\blast month\b", ql):
            py, pm = _add_months(y, mo, -1)
            lo, hi = _ts(py, pm, 1), _month_end(py, pm)
        elif re.search(r"\blast year\b", ql):
            lo, hi = _ts(y - 1, 1, 1), _ts(y, 1, 1)
        elif m := re.search(r"\b(\d+) (day|month|year)s? ago\b", ql):
            n, unit = int(m.group(1)), m.group(2)
            if unit == "day":
                lo = _ts(y, mo, d) - n * 86400
            else:
                py, pm = _add_months(y, mo, -n * (12 if unit == "year" else 1))
                lo = _ts(py, pm, min(d, calendar.monthrange(py, pm)[1]))
    lo = lo - 86400 if lo is not None else None
    hi = hi + 86400 if hi is not None else None
    return lo, hi


class ConceptIndex:
    def __init__(self, vocab: dict[str, list[str]]):
        names = {n.casefold().strip() for v in vocab.values() for n in v}
        self.names = sorted((n for n in names if len(n) >= 4 and n not in STOP_CONCEPTS and not n.isdigit()),
                            key=len, reverse=True)

    @classmethod
    def load(cls, path: str | Path | None) -> "ConceptIndex":
        if not path or not Path(path).exists():
            return cls({})
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def find(self, q: str, limit: int = 3) -> list[str]:
        low = q.casefold()
        taken: list[tuple[int, int]] = []
        out = []
        for n in self.names:
            i = low.find(n)
            while i != -1:
                j = i + len(n)
                if (i == 0 or not low[i - 1].isalnum()) and (j == len(low) or not low[j].isalnum()) \
                        and all(j <= a or i >= b for a, b in taken):
                    taken.append((i, j))
                    out.append(n)
                    break
                i = low.find(n, i + 1)
            if len(out) >= limit:
                break
        return out


def plan(question: str, concepts: Optional[ConceptIndex] = None) -> QueryPlan:
    ql = question.lower()
    types: list[str] = []
    for rx, ts in TYPE_RULES:
        if rx.search(ql):
            types += [t for t in ts if t not in types]
    lo, hi = parse_dates(question)
    found = concepts.find(question) if concepts else []
    order = None
    if found:
        order = "last" if ORDER_LAST.search(question) else "first" if ORDER_FIRST.search(question) else None
    return QueryPlan(resource_types=types, date_from=lo, date_to=hi, concepts=found, order=order)
