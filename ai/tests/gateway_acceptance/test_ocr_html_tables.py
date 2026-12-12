"""PaddleOCR-VL table HTML is flattened before classification, extraction and grounding (L4 smoke 2026-12-12)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway.ocr_normalizer import ground_evidence_span, normalize_ocr_text  # noqa: E402

STYLE = "style='text-align: center; word-wrap: break-word;'"
TABLE = (
    f"<table><tr><td colspan=\"5\">COMPREHENSIVE METABOLIC PANEL</td></tr>"
    f"<tr><td {STYLE}>GLUCOSE</td><td {STYLE}>91</td><td {STYLE}></td><td {STYLE}>mg/dL</td><td {STYLE}>70 - 99</td></tr>"
    f"<tr><td {STYLE}>HEMOGLOBIN A1C</td><td {STYLE}>5.7</td><td {STYLE}>H</td><td {STYLE}>%</td><td {STYLE}>4.0 - 5.6</td></tr>"
    f"<tr><td {STYLE}>CRP</td><td {STYLE}>&lt;5</td><td {STYLE}></td><td {STYLE}>mg/L</td><td {STYLE}>0 - 10</td></tr></table>"
)


def test_rows_become_lines_with_aligned_cells_and_no_markup():
    text = normalize_ocr_text("Patient: Jane\n" + TABLE)
    assert "<" not in text.replace("<5", "") and "style" not in text
    assert "GLUCOSE | 91 | | mg/dL | 70 - 99" in text
    assert "HEMOGLOBIN A1C | 5.7 | H | % | 4.0 - 5.6" in text
    assert "CRP | <5 | | mg/L | 0 - 10" in text  # censored value decoded, not lost
    assert len(text) < len(TABLE) / 3


def test_quotes_with_or_without_cell_separators_are_grounded():
    text = normalize_ocr_text(TABLE)
    for quote in ("GLUCOSE 91 mg/dL 70 - 99", "GLUCOSE | 91 | | mg/dL", "HEMOGLOBIN A1C 5.7 H % 4.0 - 5.6"):
        assert ground_evidence_span(quote, [], text) is not None, quote
    assert ground_evidence_span("GLUCOSE 92 mg/dL", [], text) is None


def test_plain_text_is_unchanged():
    plain = "Hemoglobin 13.5 g/dL (12.0 - 16.0)\nWBC 6.1"
    assert normalize_ocr_text(plain) == plain


def test_inline_latex_from_the_ocr_becomes_plain_text():
    """LR-L11: PaddleOCR-VL writes some units and comparators as inline math."""
    assert normalize_ocr_text("Eos (Absolute) 0.19 x10E3/ $ \\mu $L") == "Eos (Absolute) 0.19 x10E3/µL"
    assert normalize_ocr_text("Diabetes: $ > $6.4 Glycemic control: $ < $7.0") == "Diabetes: >6.4 Glycemic control: <7.0"
    assert normalize_ocr_text("Platelets 250 $ \\times 10^{3} $/uL") == "Platelets 250 ×10^3/uL"
    assert normalize_ocr_text("Fee $5 and $10 total") == "Fee $5 and $10 total"
