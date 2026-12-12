"""LOINC coding from printed name + unit (LOINC accuracy was 0.24 on the L4 smoke, 2026-12-12)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway.loinc_table import CODES, NAMES, loinc_for  # noqa: E402


@pytest.mark.parametrize("name,unit,code", [
    ("IRON, TOTAL", "ug/dL", "2498-4"),          # word order and punctuation ignored
    ("Total iron", "ug/dL", "2498-4"),
    ("Glicemie", "mg/dL", "2345-7"),             # Romanian
    ("Hämoglobin", "g/dL", "718-7"),             # German, accents
    ("Azot ureic (BUN)", "mg/dL", "3094-0"),     # bracketed abbreviation
    ("ALT (SGPT)", "U/L", "1742-6"),
    ("Glucose", "mg/dL", "2345-7"),              # serum/plasma, not whole blood (2339-0)
    ("Glucose", "mmol/L", "14749-6"),            # unit picks the molar code
    ("Creatinine", "mg/dL", "2160-0"),
    ("Creatinine", "umol/L", "14682-9"),
    ("EOS", "%", "713-8"),                       # differential: percent ...
    ("BASO (ABSOLUTE)", "x10E3/uL", "704-7"),    # ... vs count
    ("Lymphocytes", "10^9/L", "731-0"),
    ("HbA1c", "%", "4548-4"),
    ("HbA1c", "mmol/mol", "59261-8"),
])
def test_known_names(name, unit, code):
    assert loinc_for(name, unit)[0] == code


def test_unknown_or_undecidable_rows_get_no_code():
    assert loinc_for("Something new", "mg/dL") is None
    assert loinc_for("Neutrofile", None) is None   # percent or count cannot be told
    assert loinc_for("", "mg/dL") is None


def test_every_name_points_at_a_coded_analyte():
    assert set(NAMES) <= set(CODES)
