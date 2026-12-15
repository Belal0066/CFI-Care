"""
Deterministic time semantics for record questions (rag-v2): the question's time phrase -> an inclusive day window.

The model does not do date arithmetic; this module does, and the agent requires the call that answers the
question to use exactly this window. Rules (the benchmark's own, read off its FHIRPath on dev items):
  since X -> from start(X);  until X -> to end(X);  in/during X -> start(X)..end(X);
  before X -> to start(X) - 1 day;  after X -> from end(X) + 1 day;  between X and Y -> start(X)..end(Y)
  X: D/M/YYYY (day/month/year) | M/YYYY | YYYY | N days/weeks ago (that day) | N months ago (that calendar
     month) | N years ago (that calendar year) | yesterday | today | last/this month | last/this year
Granularity is a day: the question carries a reference DATE, not a time.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Optional

REF = re.compile(r"reference date[^:\n]*:\s*(\d{4}-\d{2}-\d{2})", re.I)
_X = (r"(?:\d{1,2}/\d{1,2}/\d{4}|\d{1,2}/\d{4}|(?:19|20|21|22)\d{2}|\d+\s+(?:days?|weeks?|months?|years?)\s+ago|"
      r"yesterday|today|(?:last|this)\s+(?:month|year))")
PHRASE = re.compile(rf"\b(since|until|till|before|after|in|during|between)\s+(?:the\s+)?({_X})(?:\s+and\s+({_X}))?\b", re.I)
BARE = re.compile(r"\b(yesterday|today|(?:last|this)\s+(?:month|year))\b", re.I)   # "... last month." = in last month


def reference_date(question: str) -> Optional[date]:
    m = REF.search(question or "")
    return date.fromisoformat(m.group(1)) if m else None


def _month_span(y: int, m: int) -> tuple[date, date]:
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _back_months(ref: date, n: int) -> tuple[int, int]:
    k = ref.year * 12 + ref.month - 1 - n
    return k // 12, k % 12 + 1


def span(x: str, ref: date) -> Optional[tuple[date, date]]:
    """(start, end) of a time expression."""
    x = re.sub(r"\s+", " ", x.strip().lower())
    try:
        if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", x):
            d = date(int(m[3]), int(m[2]), int(m[1]))
            return d, d
        if m := re.fullmatch(r"(\d{1,2})/(\d{4})", x):
            return _month_span(int(m[2]), int(m[1]))
        if re.fullmatch(r"\d{4}", x):
            return date(int(x), 1, 1), date(int(x), 12, 31)
    except ValueError:
        return None
    if m := re.fullmatch(r"(\d+) (day|week|month|year)s? ago", x):
        n, u = int(m[1]), m[2]
        if u in ("day", "week"):
            d = ref - timedelta(days=n * (7 if u == "week" else 1))
            return d, d
        if u == "month":
            return _month_span(*_back_months(ref, n))
        return date(ref.year - n, 1, 1), date(ref.year - n, 12, 31)
    if x in ("today", "yesterday"):
        d = ref - timedelta(days=x == "yesterday")
        return d, d
    if x in ("this month", "last month"):
        return _month_span(*_back_months(ref, x == "last month"))
    if x in ("this year", "last year"):
        y = ref.year - (x == "last year")
        return date(y, 1, 1), date(y, 12, 31)
    return None


def window_for(question: str) -> Optional[dict]:
    """The inclusive day window the question's time phrase means, or None when it has no (single) time phrase."""
    ref = reference_date(question)
    if ref is None:
        return None
    body = REF.sub("", question)
    found: list[dict] = []
    for m in PHRASE.finditer(body):
        op, a, b = m[1].lower(), span(m[2], ref), span(m[3], ref) if m[3] else None
        if a is None or (m[3] and b is None):
            return None
        if op == "between" and b:
            found.append({"from": a[0], "to": b[1]})
        elif op == "since":
            found.append({"from": a[0]})
        elif op in ("until", "till"):
            found.append({"to": a[1]})
        elif op == "before":
            found.append({"to": a[0] - timedelta(days=1)})
        elif op == "after":
            found.append({"from": a[1] + timedelta(days=1)})
        else:
            found.append({"from": a[0], "to": a[1]})
    if not found:
        for m in BARE.finditer(body):
            a = span(m[1], ref)
            found.append({"from": a[0], "to": a[1]})
    if not found:
        return None
    out: dict = {}
    for w in found:
        for k, v in w.items():
            if k in out and out[k] != v:
                return None                     # two different phrases: let the model and the checks handle it
            out[k] = v
    return {k: v.isoformat() for k, v in sorted(out.items())}
