"""Report dates reach the Observations (date accuracy was 0.0 on the L4 smoke, 2026-12-12)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway import fhir_mapper as fm  # noqa: E402


def test_a_printed_time_after_the_date_is_dropped():
    assert fm._normalize_date("06/18/2026 07:25") == "2026-06-18"
    assert fm._normalize_date("08.01.2026 10:20") is None  # ambiguous without the document's order


def test_document_order_settles_ambiguous_dates():
    assert fm.document_date_order(["Data nasterii: 18.12.1949", "Data recoltarii: 08.01.2026"]) == "DMY"
    assert fm.document_date_order(["Collected: 06/18/2026"]) == "MDY"
    assert fm.document_date_order(["05/01/2026", "08/10/1963"]) is None
    assert fm.document_date_order(["18/12/1949", "06/18/2026"]) is None  # conflicting: never guess

    token = fm._DOC_DATE_ORDER.set("DMY")
    try:
        assert fm._normalize_date("08.01.2026 10:20") == "2026-01-08"
    finally:
        fm._DOC_DATE_ORDER.reset(token)


def test_ambiguous_date_is_still_flagged_without_an_order():
    flags = []
    assert fm._normalize_date("05/01/2026", flags, "encounter date") is None
    assert flags and "ambiguous" in flags[0]
