"""Shared pieces for the eval-data scorers: exact edit distance, number parsing, io.

Edit distance uses the bit-parallel algorithm of Myers (1999) in Hyyro's (2001) form on
Python integers: exact Levenshtein distance, O(n * m / word) instead of O(n * m), so a
3,000-character page scores in milliseconds without a compiled dependency.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Hashable, Sequence


def levenshtein(a: Sequence[Hashable], b: Sequence[Hashable]) -> int:
    """Exact Levenshtein distance between two sequences (characters or tokens)."""
    if len(a) < len(b):
        a, b = b, a
    m = len(b)
    if m == 0:
        return len(a)
    peq: dict = {}
    for i, c in enumerate(b):
        peq[c] = peq.get(c, 0) | (1 << i)
    full = (1 << m) - 1
    top = 1 << (m - 1)
    pv, mv, score = full, 0, m
    for c in a:
        eq = peq.get(c, 0)
        xv = eq | mv
        xh = ((((eq & pv) + pv) & full) ^ pv) | eq
        ph = mv | (~(xh | pv) & full)
        mh = pv & xh
        if ph & top:
            score += 1
        elif mh & top:
            score -= 1
        ph = ((ph << 1) | 1) & full
        mh = (mh << 1) & full
        pv = mh | (~(xv | ph) & full)
        mv = ph & xv
    return score


_WS = re.compile(r"\s+")


def norm_text(s: str) -> str:
    """Collapse whitespace (layout differs between OCR engines); keep case and punctuation."""
    return _WS.sub(" ", s or "").strip()


def norm_name(s: str | None) -> str:
    return re.sub(r"[^0-9a-z%]+", " ", (s or "").lower()).strip()


_NUM = re.compile(r"(?<![\w.])[-+]?\d+(?:[.,]\d+)?")


def numbers_in(text: str) -> list[float]:
    out = []
    for tok in _NUM.findall(text or ""):
        try:
            out.append(float(tok.replace(",", ".")))
        except ValueError:
            pass
    return out


def same_number(a, b) -> bool:
    if a is None or b is None:
        return False
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return abs(a - b) <= 1e-9 + 1e-6 * abs(b)


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def ratio(num: float, den: float) -> float:
    """Share in [0, 1]; an empty denominator scores 0 (nothing produced is never 100%)."""
    return round(num / den, 6) if den else 0.0


def _gateway_flattener():
    """The gateway's own table flattener, loaded by path (no gateway package imports)."""
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "src/DOC2FHIR/gateway/ocr_normalizer.py"
    spec = importlib.util.spec_from_file_location("_cfi_ocr_normalizer", path)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod  # its dataclasses look their module up while loading
    spec.loader.exec_module(mod)
    return mod._flatten_html_tables


_FLATTEN = None
_CELL_SEP = re.compile(r"\s*\|\s*")


def ocr_text_for_scoring(raw: str) -> str:
    """OCR text as compared with the gold transcript.

    PaddleOCR-VL writes tables as HTML. Scored as is, the markup alone pushes the
    error rate past 100% and the metric measures formatting, not reading. The text
    is flattened with the gateway's own function (the text the pipeline reads), and
    cell separators become spaces, as in the gold transcripts. Decided 2026-12-12 (M-38).
    """
    global _FLATTEN
    if _FLATTEN is None:
        _FLATTEN = _gateway_flattener()
    return norm_text(_CELL_SEP.sub(" ", _FLATTEN(raw or "")))
