"""
Deterministic evidence verification for the record agent (rag-v2). No LLM.

Checks one draft answer against what the tools actually returned:
  1. every number and date stated in the answer appears either in a record the same sentence cites,
     or among the values the tools computed (counts, means, changes), for answers that are
     aggregates of records rather than a value of one record;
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
NUM = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?![\w])")
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
ABSENCE = re.compile(r"^\s*(?:answer:\s*)?(?:no\b|none\b|not in this record|there (?:is|are|were|was) no\b|"
                     r"the (?:patient|record) (?:has|had|did) not?\b|0\b)", re.I)
AGG_KEYS = ("count", "mean", "n_numeric", "change_first_to_last")


@dataclass
class Verdict:
    ok: bool
    problems: list[str] = field(default_factory=list)
    checked_values: int = 0
    absence_claim: bool = False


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


def _sentences(answer: str) -> list[tuple[str, list[str]]]:
    out = []
    for line in (answer or "").splitlines():
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(])", line):
            if s.strip():
                hs = [h.strip() for m in HANDLE.finditer(s) for h in m.group(1).split(",")]
                out.append((HANDLE.sub(" ", s), hs))
    return out


def _clock_values(text: str) -> set:
    """Dates in an answer that has a date and a separate clock time ("on 2150-01-02 at 09:00")."""
    t = UUID.sub(" ", text or "")
    days = [tuple(map(int, m.groups()[:3])) for m in ISO.finditer(t) if m.group(4) is None]
    clocks = [(int(a), int(b)) for a, b in CLOCK.findall(ISO.sub(" ", t))]
    return {d + c for d in days for c in clocks}


def verify(answer: str, evidence: dict[str, str], aggregates: list[dict],
           recheck_empty: Optional[Callable[[], int]] = None) -> Verdict:
    """evidence: handle -> record text the tools returned. aggregates: the tool results' computed fields.
    recheck_empty: re-runs the last empty structured search over all kinds; returns its count."""
    v = Verdict(ok=True)
    agg_nums = {d for a in aggregates for k in AGG_KEYS if isinstance(a.get(k), (int, float))
                for d in (_dec(repr(round(float(a[k]), 6))), _dec(str(a[k]))) if d is not None}
    cited_any = False
    for sent, hs in _sentences(answer):
        for h in hs:
            if h not in evidence:
                v.problems.append(f"citation [{h}] was not returned by any tool")
        cited_any = cited_any or bool(hs)
        nums, dates = values_in(sent)
        dates |= _clock_values(sent)
        cited_text = "\n".join(evidence.get(h, "") for h in hs)
        ev_nums, ev_dates = values_in(cited_text)
        for n in nums:
            v.checked_values += 1
            if n in ev_nums or (n in agg_nums):
                continue
            # a rounded value of a cited record (e.g. 12.35 stated as 12.4) is accepted at the stated precision
            exp = n.as_tuple().exponent
            if any(e.quantize(Decimal(1).scaleb(exp)) == n for e in ev_nums if isinstance(exp, int)):
                continue
            v.problems.append(f"the value {n} is not in the cited records" if hs else
                              f"the value {n} has no citation and is not a computed result")
        for d in dates:
            v.checked_values += 1
            if d not in ev_dates:
                v.problems.append(f"the date {'-'.join(map(str, d[:3]))}{' %02d:%02d' % d[3:] if len(d) > 3 else ''} "
                                  f"is not in the cited records")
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
    aggregates.append({k: result[k] for k in AGG_KEYS if k in result})
