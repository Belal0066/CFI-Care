"""How hard is a question? Decided from the question and its published query only, never from what a system answered.

One point each:
  crowded   the patient has at least 1,000 records of the resource type the query reads
  relative  the period must be worked out from a relative phrase ("since 6 years ago", "last month")
  order     the answer needs an ordering or a count over records (latest, first, how many), not one lookup
  several   the query joins three or more conditions
hard = 3 or 4 points, medium = 2, easy = 0 or 1. Thresholds were fixed on 2026-12-16 before any outcome was looked at.
"""
import re

TYPE = re.compile(r"resourceType\s*=\s*'(\w+)'")
RELATIVE = re.compile(r"\b(?:ago|last|this|previous|past|yesterday|today|current|until|since|within|recent(?:ly)?)\b[^.?]{0,25}\b(?:hour|day|week|month|year)s?\b"
                      r"|\b\d+\s+(?:hour|day|week|month|year)s?\s+ago\b|\byesterday\b|\btoday\b", re.I)


def difficulty(question: str, query: str, n_of_type: dict) -> dict:
    t = TYPE.search(query)
    kind = t.group(1) if t else None
    n = n_of_type.get(kind, 0)
    why = {"crowded": n >= 1000, "relative": bool(RELATIVE.search(question)),
           "order": bool(re.search(r"\.sort\(|\.count\(|\.last\(|\.first\(\)\.(?!to)|\.max\(|\.min\(", query)),
           "several": 1 + len(re.findall(r"\s(?:and|or)\s", query)) >= 4}
    p = sum(why.values())
    return {"type": kind, "n_of_type": n, "points": p, "level": "hard" if p >= 3 else "medium" if p == 2 else "easy", "why": [k for k, v in why.items() if v]}
