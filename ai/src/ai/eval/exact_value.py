"""
Exact-value scoring for the FHIRPath-QA confirmation set (ai/docs/METRICS_v2.md section 1).

One free-text extractor, applied identically to every arm's final answer text, reads the value an
answer states and compares it with the published gold under the frozen matching rules. Answer types,
timestamp precision and list items come from ai/eval-data/rag/fpqa_template_types.json; name kinds are
read against the cohort vocabulary (eval/fpqa_vocab.py), so "names another lab" is detectable without
looking at the gold.

Extraction rules (the same for every arm):
- The confidence block is cut (eval.common.strip_confidence_block); markdown, citation brackets
  and UUIDs are removed.
- An error text counts as an error; an abstention phrase in the first sentence counts as an abstention.
  Both are wrong on this set, where no gold is empty.
- Scope: an "Answer:" line if the answer has one; otherwise the first sentence holding a value of the
  template's type (for a boolean, the first sentence). List templates read the whole answer.
- Names: every cohort name of the template's kind (and the gold's own names) found in the scope, longest
  match first, without overlap. A trailing parenthetical is ignored in the comparison. Correct when the
  set of names stated equals the gold set.
- Drugs: a gold drug is stated if any alias appears (name, NDC, or a formulary code that contains a
  digit); a mixture is stated if all its ingredient names appear. Other drugs are cohort drug names.
  Correct when the set of drugs stated equals the gold set.
- Numbers exclude dates, clock times and MIMIC subject ids. Counts also read number words and
  "no/none/never/not" as 0.
- Timestamps: the local clock time as written (offsets ignored), at the template's precision; a gold
  time of exactly 00:00:00 needs the date only; a period's start is compared.

    python eval/exact_value.py score  --items ITEMS.jsonl --rows RUN.jsonl --types T.json --vocab V.json --out S.jsonl
    python eval/exact_value.py sheet  --scored A.jsonl B.jsonl --n 50 --out DIR      (blind hand-check sheet + key)
    python eval/exact_value.py analyze --sheet DIR/sheet.tsv --key DIR/key.json        (extractor error rate per arm)
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
import unicodedata
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.common import strip_confidence_block  # noqa: E402
from eval.stats import rate  # noqa: E402

ERROR_PREFIXES = ("error generating", "error:", "openfda error")
ABSTAIN = re.compile(
    r"don'?t have enough|do not have enough|couldn'?t find relevant|could not find relevant|insufficient "
    r"(?:data|information|evidence)|not enough (?:data|information|evidence)|unable to (?:determine|answer)|"
    r"cannot (?:determine|answer)|can't (?:determine|answer)|consult the full chart", re.I)
NAME_CAT = {"admission-type": "admission_type", "careunit": "careunit", "lab-name": "lab",
            "micro-test-name": "micro_test", "output-name": "output", "procedure-name": "procedure",
            "specimen-name": "specimen", "patient-gender": "sex", "diagnosis-name": "diagnosis",
            "organism-name": "organism"}
SEX_ALIASES = {"female": ["female", "woman", "girl"], "male": ["male", "man", "boy"],
               "other": ["other"], "unknown": ["unknown"]}
WORDS = {"zero": 0, "one": 1, "once": 1, "single": 1, "two": 2, "twice": 2, "three": 3, "thrice": 3, "four": 4,
         "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
         "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
         "nineteen": 19, "twenty": 20}
ZERO_CUE = re.compile(r"\b(?:no|none|never|not|zero)\b", re.I)
NEG_CUE = re.compile(r"\b(?:no|not|never|none|neither|nor|without|absent|negative|abnormal)\b|n't\b", re.I)
POS_CUE = re.compile(r"\b(?:yes|has|have|had|was|were|is|are|did|received|been|found|positive)\b", re.I)
UNITS = {"kg": Decimal(1), "kgs": Decimal(1), "kilogram": Decimal(1), "kilograms": Decimal(1),
         "g": Decimal("0.001"), "grams": Decimal("0.001"), "lb": Decimal("0.45359237"),
         "lbs": Decimal("0.45359237"), "pound": Decimal("0.45359237"), "pounds": Decimal("0.45359237"),
         "oz": Decimal("0.028349523125"), "ounces": Decimal("0.028349523125")}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"], 1)}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_TIME = r"(?:[ ,T]+(?:at\s+)?(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?\s*([ap]\.?m\.?)?)?"
DT_PATTERNS = [
    ("iso", re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})" + _TIME + r"(?:Z|[+-]\d{2}:?\d{2})?", re.I)),
    ("mdy", re.compile(_MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})" + _TIME, re.I)),
    ("dmy", re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\.?,?\s+(\d{4})" + _TIME, re.I)),
    ("us", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})" + _TIME, re.I)),
]
TIME_BEFORE = re.compile(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap]\.?m\.?)?\s+on\s+$", re.I)
CLOCK = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")
SUBJECT_ID = re.compile(r"(?<!\d)1\d{7}(?!\d)")
NUMBER = re.compile(r"(?<![\w.\-/])(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)(?!\d)")
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
CITE = re.compile(r"\[[^\]\n]{1,60}\]")
# A sentence placing the event outside the asked time window ("prior to the specified start date").
OUT_OF_WINDOW = re.compile(r"\b(?:prior to|before|outside(?: of)?|after|earlier than|later than)\b[^.]{0,60}?"
                           r"\b(?:specified|requested|given|asked|start|end|window|period|range|time ?frame)\b", re.I)
ANSWER_LINE = re.compile(r"^\s*(?:final\s+)?answer\s*[:\-]\s*(.+)$", re.I | re.M)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s)).casefold()
    return " ".join(s.split()).strip(" \t\"'`.,;:")


def ident(s: str) -> str:
    """Comparison identity of a name: normalised, a trailing parenthetical dropped."""
    n = norm(s)
    m = re.match(r"^(.*?)\s*\([^()]*\)$", n)
    return m.group(1).strip() if m and m.group(1).strip() else n


def clean(text: str) -> str:
    t = strip_confidence_block(text or "")
    t = UUID.sub(" ", t)
    t = CITE.sub(" ", t)
    t = re.sub(r"[*_`#>|]+", " ", t)
    t = re.sub(r"^[ \t]*(?:[-•]|\d+[.)])[ \t]+", "", t, flags=re.M)
    return "\n".join(" ".join(line.split()) for line in t.splitlines()).strip()


def sentences(t: str) -> list[str]:
    out = []
    for line in t.splitlines():
        out += [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])", line) if s.strip()]
    return out


# ------------------------------------------------------------------ value finders (return [(pos, value)])

def find_datetimes(t: str) -> list[tuple[int, int, tuple, tuple | None]]:
    """(start, end, (y, m, d), (h, mi) or None), in text order, without overlap."""
    hits = []
    for kind, rx in DT_PATTERNS:
        for m in rx.finditer(t):
            g = m.groups()
            try:
                if kind == "iso":
                    ymd = (int(g[0]), int(g[1]), int(g[2])); tg = g[3:6]
                elif kind == "mdy":
                    ymd = (int(g[2]), MONTHS[g[0][:3].lower()], int(g[1])); tg = g[3:6]
                elif kind == "dmy":
                    ymd = (int(g[2]), MONTHS[g[1][:3].lower()], int(g[0])); tg = g[3:6]
                else:
                    ymd = (int(g[2]), int(g[0]), int(g[1])); tg = g[3:6]
            except (KeyError, ValueError):
                continue
            if not (1 <= ymd[1] <= 12 and 1 <= ymd[2] <= 31):
                continue
            hm = None
            if tg[0] is not None:
                hm = _hm(tg[0], tg[1], tg[2])
            else:
                b = TIME_BEFORE.search(t[max(0, m.start() - 30):m.start()])
                if b:
                    hm = _hm(b.group(1), b.group(2), b.group(3))
            hits.append((m.start(), m.end(), ymd, hm))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    out, end = [], -1
    for h in hits:
        if h[0] >= end:
            out.append(h)
            end = h[1]
    return out


def _hm(h: str, mi: str, ampm: str | None) -> tuple | None:
    h, mi = int(h), int(mi)
    if ampm:
        p = ampm.lower().replace(".", "")
        if h == 12:
            h = 0
        if p == "pm":
            h += 12
    return (h, mi) if 0 <= h < 24 and 0 <= mi < 60 else None


def _masked(t: str) -> list[tuple[int, int]]:
    spans = [(a, b) for a, b, _, _ in find_datetimes(t)]
    spans += [m.span() for m in CLOCK.finditer(t)] + [m.span() for m in SUBJECT_ID.finditer(t)]
    return spans


def find_numbers(t: str) -> list[tuple[int, Decimal, str]]:
    mask = _masked(t)
    out = []
    for m in NUMBER.finditer(t):
        if any(a <= m.start() < b for a, b in mask):
            continue
        out.append((m.start(), Decimal(m.group(1).replace(",", "")), t[m.end():m.end() + 14]))
    return out


def find_count(t: str) -> list[tuple[int, int]]:
    c = [(p, int(v)) for p, v, _ in find_numbers(t) if v == v.to_integral_value() and v >= 0]
    c += [(m.start(), WORDS[m.group(1).lower()]) for m in re.finditer(r"\b(" + "|".join(WORDS) + r")\b", t, re.I)]
    c += [(m.start(), 0) for m in ZERO_CUE.finditer(t)]
    return sorted(c)


def find_bool(t: str) -> list[tuple[int, bool]]:
    m = re.match(r"^\W*(yes|no)\b", t, re.I)
    if m:
        return [(0, m.group(1).lower() == "yes")]
    if NEG_CUE.search(t):
        return [(0, False)]
    if POS_CUE.search(t):
        return [(0, True)]
    return []


def find_names(t: str, cands: dict[str, str]) -> list[tuple[int, str]]:
    """Longest-match, non-overlapping occurrences of candidate strings; returns (pos, identity)."""
    low = norm_text(t)
    hits = []
    for s, idv in cands.items():
        if not s:
            continue
        start = 0
        while (i := low.find(s, start)) != -1:
            j = i + len(s)
            if (i == 0 or not low[i - 1].isalnum()) and (j == len(low) or not low[j].isalnum()):
                hits.append((i, j, idv))
            start = i + 1
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    taken, out = [], []
    for i, j, idv in hits:
        if all(j <= a or i >= b for a, b in taken):
            taken.append((i, j))
            out.append((i, idv))
    return sorted(out)


def norm_text(t: str) -> str:
    """Casefold with the same length as t, so positions agree with the other finders."""
    s = unicodedata.normalize("NFKC", t)
    low = s.casefold()
    return low if len(low) == len(t) else t.lower()


# ------------------------------------------------------------------ vocabulary and gold

class Vocab:
    def __init__(self, raw: dict):
        self.cat: dict[str, dict[str, str]] = {}
        for k, names in raw.items():
            if k in ("drug_alias_groups", "drug_names", "drug_mixes"):
                continue
            d = {}
            for n in names:
                d[norm(n)] = ident(n)
                d.setdefault(ident(n), ident(n))
            self.cat[k] = d
        self.cat["sex"] = {norm(a): s for s, al in SEX_ALIASES.items() for a in al}
        self.drugs: dict[str, str] = {}
        for g in raw.get("drug_alias_groups", []):
            name = ident(g[-1])
            for a in g:
                if a == g[-1] or re.fullmatch(r"\d{11}", a) or re.search(r"\d", a):
                    self.drugs.setdefault(norm(a), name)
            self.drugs.setdefault(name, name)
        for n in raw.get("drug_names", []):
            if len(norm(n)) >= 4:
                self.drugs.setdefault(norm(n), ident(n))
                self.drugs.setdefault(ident(n), ident(n))


def gold_drugs(gold: list) -> list[dict]:
    """Group a flat gold list into drugs: [NDC, formulary, name] triples, mixtures, bare names."""
    out, i = [], 0
    while i < len(gold):
        e = str(gold[i])
        if re.fullmatch(r"\d{11}", e) and i + 2 < len(gold):
            trip = [str(x) for x in gold[i:i + 3]]
            al = [trip[0], trip[2]] + ([trip[1]] if re.search(r"\d", trip[1]) else [])
            out.append({"id": ident(trip[2]), "aliases": al, "mix": None})
            i += 3
            continue
        if "--" in e:
            ings = [p.split("--")[0].strip() for p in e.split("_")]
            out.append({"id": "mix:" + "+".join(sorted(ident(x) for x in ings)), "aliases": [], "mix": ings})
        else:
            out.append({"id": ident(e), "aliases": [e], "mix": None})
        i += 1
    return out


def gold_timestamp(g) -> tuple[tuple, tuple | None]:
    s = g.get("start") if isinstance(g, dict) else g
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2}))?", str(s))
    ymd = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if m.group(4) is None or (m.group(4), m.group(5), m.group(6)) == ("00", "00", "00"):
        return ymd, None
    return ymd, (int(m.group(4)), int(m.group(5)))


# ------------------------------------------------------------------ extraction and scoring

def _scope(t: str, has_value) -> str | None:
    m = ANSWER_LINE.search(t)
    if m and has_value(m.group(1)):
        return m.group(1)
    for s in sentences(t):
        if has_value(s):
            return s
    return None


def _echo_filter(typ: str, question: str):
    """Drop values the answer only repeats from the question (its reference date, "563 days ago")."""
    q = clean(question or "")
    qd = {ymd for _, _, ymd, _ in find_datetimes(q)}
    qn = {v for _, v, _ in find_numbers(q)}
    if typ == "timestamp":
        return lambda hits: [h for h in hits if h[2] not in qd]
    if typ in ("number", "quantity"):
        return lambda hits: [h for h in hits if h[1] not in qn]
    if typ == "count":
        return lambda hits: [h for h in hits if Decimal(h[1]) not in qn]
    return lambda hits: hits


def _bool_scope(t: str) -> str | None:
    """First sentence carrying a yes/no, skipping one that the same or next sentence puts outside the asked window."""
    ss = sentences(t)
    for i, s in enumerate(ss):
        if not find_bool(s):
            continue
        if re.match(r"^\W*(yes|no)\b", s, re.I):
            return s
        if OUT_OF_WINDOW.search(s) or (i + 1 < len(ss) and OUT_OF_WINDOW.search(ss[i + 1])):
            continue
        return s
    return None


def score(answer: str, gold: list, spec: dict, template: str, vocab: Vocab, question: str = "") -> dict:
    raw = answer or ""
    t = clean(raw)
    out = {"status": "ok", "extracted": None, "correct": 0, "f1": None, "scope": None}
    if not t:
        out["status"] = "no_value"
        return out
    if t.lower().startswith(ERROR_PREFIXES):
        out["status"] = "error"
        return out
    first = (sentences(t) or [t])[0]
    if ABSTAIN.search(first):
        out["status"] = "abstained"
        return out
    typ = spec["answer_type"]
    if typ == "list":
        scope = t
    elif typ == "boolean":
        scope = _bool_scope(t) or (first if find_bool(first) else _scope(t, find_bool))
    else:
        finder = {
            "count": find_count, "number": find_numbers, "quantity": find_numbers,
            "timestamp": find_datetimes,
            "name": lambda s: find_names(s, _name_cands(template, gold, vocab)),
            "drug": lambda s: find_names(s, _drug_cands(gold, vocab)),
        }[typ]
        keep = _echo_filter(typ, question)
        scope = _scope(t, lambda s: keep(finder(s)))
        if scope is None:
            scope, keep = _scope(t, finder), (lambda hits: hits)   # the echoed value is the only one stated
    out["scope"] = scope
    if scope is None:
        out["status"] = "no_value"
        return out
    ok, ext, f1 = _compare(typ, scope, gold, spec, template, vocab,
                           keep if typ in ("count", "number", "quantity", "timestamp") else None, t)
    out.update(extracted=ext, correct=int(ok), f1=f1)
    if ext in (None, [], ""):
        out["status"] = "no_value"
    return out


def _name_cands(template: str, gold: list, vocab: Vocab) -> dict[str, str]:
    c = dict(vocab.cat.get(NAME_CAT[template], {}))
    for g in gold:
        c.setdefault(norm(g), ident(g))
        c.setdefault(ident(g), ident(g))
    return c


def _drug_cands(gold: list, vocab: Vocab) -> dict[str, str]:
    c = dict(vocab.drugs)
    for d in gold_drugs(gold):
        for a in d["aliases"]:
            c[norm(a)] = d["id"]
            c[ident(a)] = d["id"]
        for ing in d["mix"] or []:
            c.setdefault(norm(ing), ident(ing))
            c.setdefault(ident(ing), ident(ing))
    return c


def _q(v: Decimal, like) -> Decimal:
    s = json.dumps(like) if not isinstance(like, str) else like
    places = len(s.split(".")[1]) if "." in s else 0
    return v.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _compare(typ: str, scope: str, gold: list, spec: dict, template: str, vocab: Vocab, keep=None, full: str = ""):
    keep = keep or (lambda hits: hits)
    if typ == "count":
        v = keep(find_count(scope))[0][1]
        return v == int(gold[0]), v, None
    if typ == "boolean":
        v = find_bool(scope)[0][1]
        return v == bool(gold[0]), v, None
    if typ in ("number", "quantity"):
        pos, v, after = keep(find_numbers(scope))[0]
        g = gold[0]
        if typ == "quantity" and len(gold) > 1:
            gu = UNITS.get(str(gold[1]).lower())
            m = re.match(r"\s*([a-zA-Z]+)", after)
            au = UNITS.get(m.group(1).lower()) if m else None
            if gu and au:
                v = v * au / gu
        return _q(v, g) == _q(Decimal(str(g)), g), str(v), None
    if typ == "timestamp":
        _, end, ymd, hm = keep(find_datetimes(scope))[0]
        if hm is None and full:   # time stated after the date ("on 2125-02-28 ... authored at 02:32"), no other date between
            at = full.find(scope)
            rest = full[at + end:] if at >= 0 else ""
            c = CLOCK.search(rest)
            nd = find_datetimes(rest)
            if c and not (nd and nd[0][0] < c.start()):
                hh, mm = c.group(0).split(":")[:2]
                hm = _hm(hh, mm, None)
        gymd, ghm = gold_timestamp(gold[0])
        need_minute = spec.get("precision") == "minute" and ghm is not None
        ok = ymd == gymd and (not need_minute or hm == ghm)
        return ok, [ymd, hm], None
    if typ in ("name", "drug") or (typ == "list" and spec.get("list_item") == "name"):
        if typ == "drug":
            gd = gold_drugs(gold)
            found = {i for _, i in find_names(scope, _drug_cands(gold, vocab))}
            for d in gd:
                if d["mix"] and all(ident(x) in found for x in d["mix"]):
                    found -= {ident(x) for x in d["mix"]}
                    found.add(d["id"])
            gs = {d["id"] for d in gd}
        else:
            found = {i for _, i in find_names(scope, _name_cands(template, gold, vocab))}
            gs = {ident(g) for g in gold}
        return found == gs, sorted(found), _f1(found, gs)
    if typ == "list":   # timestamps
        found = {(ymd, hm) for _, _, ymd, hm in find_datetimes(scope)}
        gs = set()
        for g in gold:
            gymd, ghm = gold_timestamp(g)
            gs.add((gymd, ghm))
        found = {(y, h) if any(gh is not None for gy, gh in gs if gy == y) else (y, None) for y, h in found}
        return found == gs, sorted(map(str, found)), _f1(found, gs)
    raise ValueError(typ)


def _f1(found: set, gold: set) -> float:
    if not found or not gold:
        return 0.0
    tp = len(found & gold)
    return 2 * tp / (len(found) + len(gold))


# ------------------------------------------------------------------ CLI

def _jl(p: Path) -> list[dict]:
    return [json.loads(line) for line in open(p, encoding="utf-8") if line.strip()]


def cmd_score(a) -> int:
    types = json.loads(a.types.read_text())
    vocab = Vocab(json.loads(a.vocab.read_text()))
    items = {r["id"]: r for r in _jl(a.items)}
    # Keep the last row per id: a resumed run retries errored items by appending (same rule as score.py).
    rows = list({r["id"]: r for r in _jl(a.rows)}.values())
    out = []
    for row in rows:
        it = items[row["id"]]
        gold = json.loads(it["answer"]) if isinstance(it["answer"], str) else it["answer"]
        tmpl = it["question_template_id"]
        if row.get("error"):
            s = {"status": "crashed", "extracted": None, "correct": 0, "f1": None, "scope": None}
        else:
            s = score(row.get("answer") or "", gold, types[tmpl], tmpl, vocab, question=it["question"])
        out.append({"id": row["id"], "config": row.get("config"), "template": tmpl,
                    "answer_type": types[tmpl]["answer_type"], "breakdown": types[tmpl]["breakdown"],
                    "question": it["question"], "gold": gold, "answer": row.get("answer") or "", **s})
    with open(a.out, "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    st = defaultdict(int)
    for r in out:
        st[r["status"]] += 1
    print(json.dumps({"n_attempted": len(out), "exact_value_accuracy": rate(sum(r["correct"] for r in out), len(out)),
                      "status": dict(st)}, default=str))
    return 0


def cmd_sheet(a) -> int:
    """Blind sheet: per arm, n rows drawn round-robin over answer types in seeded order; arm and verdict hidden."""
    rows = []
    for k, p in enumerate(a.scored):
        arm = _jl(p)
        by_t = defaultdict(list)
        for r in sorted(arm, key=lambda r: r["id"]):
            by_t[r["answer_type"]].append(r)
        rng = random.Random(f"{a.seed}:{k}")
        for v in by_t.values():
            rng.shuffle(v)
        pick, i = [], 0
        keys = sorted(by_t)
        while len(pick) < a.n and any(by_t.values()):
            t = keys[i % len(keys)]
            if by_t[t]:
                pick.append(by_t[t].pop())
            i += 1
        rows += [(p.stem, r) for r in pick]
    random.Random(a.seed).shuffle(rows)
    a.out.mkdir(parents=True, exist_ok=True)
    key = {}
    with open(a.out / "sheet.tsv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["sheet_id", "question", "gold", "answer", "human_label (C correct / W wrong or no value / A abstained)"])
        for n, (arm, r) in enumerate(rows, 1):
            sid = f"x{n:03d}"
            w.writerow([sid, r["question"], json.dumps(r["gold"], ensure_ascii=False),
                        clean(r["answer"]).replace("\n", " / "), ""])
            key[sid] = {"arm": arm, "id": r["id"], "correct": r["correct"], "status": r["status"],
                        "extracted": r["extracted"], "answer_type": r["answer_type"]}
    (a.out / "key.json").write_text(json.dumps(key, indent=1, default=str))
    print(f"{len(rows)} rows -> {a.out}/sheet.tsv (do not open key.json until the labels are done)")
    return 0


def cmd_analyze(a) -> int:
    key = json.loads(a.key.read_text())
    per = defaultdict(lambda: [0, 0])
    confusions = defaultdict(int)
    with open(a.sheet, encoding="utf-8") as f:
        r = csv.reader(f, delimiter="\t")
        next(r)
        for row in r:
            lab = row[4].strip().upper()[:1]
            if lab not in ("C", "W", "A"):
                continue
            k = key[row[0]]
            human = 1 if lab == "C" else 0
            err = human != k["correct"]
            per[k["arm"]][0] += err
            per[k["arm"]][1] += 1
            if err:
                confusions[(k["arm"], k["answer_type"], f"human {lab} / extractor {'C' if k['correct'] else k['status']}")] += 1
    res = {arm: rate(e, n) for arm, (e, n) in per.items()}
    arms = sorted(res)
    if len(arms) == 2:
        d = abs(res[arms[0]]["rate"] - res[arms[1]]["rate"])
        res["abs_difference"] = d
        res["gate_pass (<= 3 points)"] = d <= 0.03
    res["errors"] = {" | ".join(k): v for k, v in sorted(confusions.items())}
    print(json.dumps(res, indent=1, default=str))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    for k in ("items", "rows", "types", "vocab", "out"):
        s.add_argument(f"--{k}", type=Path, required=True)
    h = sub.add_parser("sheet")
    h.add_argument("--scored", type=Path, nargs="+", required=True)
    h.add_argument("--n", type=int, default=50)
    h.add_argument("--seed", type=int, default=20261214)
    h.add_argument("--out", type=Path, required=True)
    z = sub.add_parser("analyze")
    z.add_argument("--sheet", type=Path, required=True)
    z.add_argument("--key", type=Path, required=True)
    a = ap.parse_args()
    return {"score": cmd_score, "sheet": cmd_sheet, "analyze": cmd_analyze}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
