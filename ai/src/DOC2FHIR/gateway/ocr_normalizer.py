from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any


@dataclass
class NormalizedOcr:
    raw_text: str
    clean_text: str
    layout_blocks: list[dict[str, Any]]


def _fix_hyphenation(text: str) -> str:
    return re.sub(r"(\w)-\n(\w)", r"\1\2", text)


def _normalize_units(text: str) -> str:
    unit_map = {
        r"\b(mg|m g)\b": "mg",
        r"\b(g|g )\b": "g",
        r"\b(ml|m l)\b": "mL",
        r"\b(l|l )\b": "L",
        r"\b(mc g|mcg)\b": "mcg",
        r"\b(mm hg|mmhg)\b": "mmHg",
    }
    for pattern, replacement in unit_map.items():
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def _normalize_spacing(text: str) -> str:
    text = re.sub(r"[\t ]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>", re.IGNORECASE | re.DOTALL)
_CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")


def _flatten_html_tables(text: str) -> str:
    """PaddleOCR-VL writes tables as HTML with a style attribute on every cell.

    Each row becomes one line, cells joined by " | " (empty cells kept, so the value,
    flag, unit and range columns stay aligned), other tags dropped and entities decoded
    ("&lt;5" is a censored value). Without this the LLM reads mostly markup and a quote
    such as "GLUCOSE 91 mg/dL" can never be found in the text it was taken from.
    """
    if "<t" not in text.lower():
        return text

    def row(m: re.Match) -> str:
        cells = [_TAG.sub(" ", c).strip() for c in _CELL.findall(m.group(1))]
        return "\n" + " | ".join(cells) + "\n"

    text = _ROW.sub(row, text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(table|thead|tbody|tfoot)\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    return html.unescape(text)


_LATEX_SYMBOLS = {
    r"\mu": "µ", r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥", r"\times": "×",
    r"\pm": "±", r"\%": "%", r"\cdot": "·", r"\circ": "°", r"\degree": "°",
}
_INLINE_MATH = re.compile(r"(/?)[ \t]*\$[ \t]*([^$\n]{1,40}?)[ \t]*\$")


def _latex_inline(text: str) -> str:
    """PaddleOCR-VL writes some symbols as inline math: "x10E3/ $ \\mu $L", "Diabetes: $ > $6.4".

    Short $...$ spans become plain text ("x10E3/µL", "Diabetes: >6.4"), so units and
    comparators match the printed report. Only spans of up to 40 characters on one line.
    """
    def one(m: re.Match) -> str:
        inner = m.group(2)
        if not re.search(r"[\\^_<>={}]", inner):  # "$5 and $10" is money, not math
            return m.group(0)
        for k in sorted(_LATEX_SYMBOLS, key=len, reverse=True):
            inner = inner.replace(k, _LATEX_SYMBOLS[k])
        inner = re.sub(r"\\(mathrm|text|mathit)\{([^}]*)\}", r"\2", inner)
        inner = re.sub(r"\^\{([^}]*)\}", r"^\1", inner).replace("{", "").replace("}", "")
        inner = inner.replace(" ", "")
        if m.group(1):  # "x10E3/ $\mu$" -> "x10E3/µ"
            return "/" + inner
        return (" " if m.start() > 0 and not m.string[m.start() - 1].isspace() else "") + inner

    return _INLINE_MATH.sub(one, text)


def normalize_ocr_text(raw_text: str) -> str:
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    text = _flatten_html_tables(text)
    text = _latex_inline(text)
    text = _fix_hyphenation(text)
    text = _normalize_units(text)
    text = _normalize_spacing(text)
    return text


def normalize_ocr_output(raw_text: str, layout_blocks: list[dict[str, Any]]) -> NormalizedOcr:
    clean_text = normalize_ocr_text(raw_text)
    enriched_blocks = _enrich_layout_blocks(layout_blocks, clean_text)
    return NormalizedOcr(
        raw_text=raw_text,
        clean_text=clean_text,
        layout_blocks=enriched_blocks,
    )


def _normalize_bbox(bbox: Any) -> dict[str, float] | None:
    if not bbox:
        return None
    # accept dicts or lists like [x,y,w,h] or [x0,y0,x1,y1]
    if isinstance(bbox, dict):
        x = float(bbox.get("x", 0))
        y = float(bbox.get("y", 0))
        w = float(bbox.get("w", bbox.get("width", 0)))
        h = float(bbox.get("h", bbox.get("height", 0)))
        return {"x": x, "y": y, "w": w, "h": h}
    if isinstance(bbox, (list, tuple)):
        vals = [float(v) for v in bbox]
        if len(vals) == 4:
            # assume [x,y,w,h]
            return {"x": vals[0], "y": vals[1], "w": vals[2], "h": vals[3]}
    return None


def _find_all(hay: str, needle: str, start: int = 0) -> list[tuple[int, int]]:
    """Every (start, end) of `needle` in `hay`, tolerant of whitespace and table-cell separators.

    Offsets are always positions in `hay` itself (an earlier version searched a
    whitespace-condensed copy and returned offsets into that copy).
    """
    # A quote may join cells with spaces ("GLUCOSE 91 mg/dL") or keep the " | " of a
    # flattened table row; both match the row, empty cells included.
    tokens = needle.replace("|", " ").split()
    if not tokens:
        return []
    pattern = re.compile(r"(?:\s|\|)+".join(re.escape(t) for t in tokens))
    return [(m.start(), m.end()) for m in pattern.finditer(hay, start)]


def _find_next_substring(hay: str, needle: str, start: int = 0) -> int:
    found = _find_all(hay, needle, start)
    return found[0][0] if found else -1


def _enrich_layout_blocks(blocks: list[dict[str, Any]], clean_text: str) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    cursor = 0
    for blk in blocks:
        original = str(blk.get("text") or blk.get("content") or "").strip()
        # The LLM and the evidence spans see clean_text, so blocks are matched in
        # their normalised form too (otherwise a block containing "MG" never matches).
        text = normalize_ocr_text(original)
        page = int(blk.get("page", blk.get("page_num", 1) or 1))
        bbox = _normalize_bbox(blk.get("bbox") or blk.get("box") or blk.get("bounds"))

        start = _find_next_substring(clean_text, text, cursor)
        if start == -1:
            # fallback: try searching from beginning
            start = _find_next_substring(clean_text, text, 0)
        end = start + len(text) if start >= 0 else -1
        if start >= 0:
            found = _find_all(clean_text, text, start)
            if found and found[0][0] == start:
                end = found[0][1]

        enriched.append({
            "text": original,
            "page": page,
            "bbox": bbox,
            "start": start,
            "end": end,
        })

        if end > cursor:
            cursor = end

    return enriched


def ground_evidence_span(
    evidence_text: str,
    layout_blocks: list[dict[str, Any]],
    clean_text: str,
    start_hint: int | None = None,
    min_start: int = 0,
    claimed: set[int] | None = None,
) -> dict[str, Any] | None:
    """
    Deterministically locates an extracted evidence text in the OCR text and
    returns the grounded {start, end, page, bbox, ambiguous}, or None when the
    text cannot be found at all (the caller must flag that).

    A string that occurs several times is NOT resolved to its first occurrence.
    Choice order: the occurrence the LLM pointed at (`start_hint`), else the first
    occurrence not already `claimed` by an earlier entity at or after `min_start`
    (entities are listed in document order), else the first unclaimed one. When
    more than one occurrence existed and no hint settled it, `ambiguous` is True
    so the caller can warn.
    """
    text = (evidence_text or "").strip()
    if not text:
        return None

    occurrences = _find_all(clean_text, text)
    if not occurrences:
        return None
    claimed = claimed if claimed is not None else set()

    chosen = None
    settled_by_hint = False
    if start_hint is not None:
        for occ in occurrences:
            if occ[0] == start_hint and occ[0] not in claimed:
                chosen, settled_by_hint = occ, True
                break
    if chosen is None:
        free = [o for o in occurrences if o[0] not in claimed]
        after = [o for o in free if o[0] >= min_start]
        chosen = (after or free or occurrences)[0]
    claimed.add(chosen[0])
    start, end = chosen

    # The block whose own span contains where this evidence text starts.
    match = next(
        (b for b in layout_blocks if b["start"] != -1 and b["start"] <= start < b["end"]),
        None,
    )

    bbox_list = None
    if match and match.get("bbox"):
        b = match["bbox"]
        bbox_list = [b["x"], b["y"], b["w"], b["h"]]

    return {
        "start": start,
        "end": end,
        "page": match["page"] if match else None,
        "bbox": bbox_list,
        "ambiguous": len(occurrences) > 1 and not settled_by_hint,
        "occurrences": len(occurrences),
    }
