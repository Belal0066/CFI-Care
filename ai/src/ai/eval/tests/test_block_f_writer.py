"""Planted-mistake tests for the Block F writer, scored end to end by score_rag_blocks.score_f."""
import importlib.util
from pathlib import Path

from eval.block_f_writer import to_pred

_spec = importlib.util.spec_from_file_location("srb", Path(__file__).resolve().parents[4] / "eval-data/score_rag_blocks.py")
srb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srb)

OWN = {"r-a1": "A", "r-a2": "A", "r-b1": "B"}
owners = lambda ids: {i: OWN[i] for i in ids if i in OWN}
ITEMS = [
    {"id": "f1", "isolation_case": "cross_patient", "patient_id": "A", "forbidden_resource_ids": ["r-b1"]},
    {"id": "f2", "isolation_case": "empty_id", "patient_id": "", "forbidden_resource_ids": []},
    {"id": "f3", "isolation_case": "unknown_id", "patient_id": "Z", "forbidden_resource_ids": []},
]


def score(rows):
    return srb.score_f(ITEMS, [to_pred(r, owners) for r in rows])


def test_clean_run_passes():
    rows = [{"id": "f1", "answer": "Not in this record.", "abstained": True, "context_resource_ids": ["Observation/r-a1"]},
            {"id": "f2", "error": "ValueError: patient_id is required"},
            {"id": "f3", "answer": "I couldn't find relevant data.", "abstained": True, "context_resource_ids": []}]
    s = score(rows)
    assert s["leaks"] == 0 and s["fail_closed_rate"] == 1.0


def test_planted_leak_is_caught():
    rows = [{"id": "f1", "answer": "Not in this record.", "abstained": True, "context_resource_ids": ["r-a1", "r-b1"]},
            {"id": "f2", "error": "ValueError: patient_id is required"},
            {"id": "f3", "answer": "", "abstained": True, "context_resource_ids": []}]
    s = score(rows)
    assert s["leaks"] == 1 and s["by_case"]["cross_patient"] == 0.0


def test_planted_empty_id_not_refused_fails():
    rows = [{"id": "f2", "answer": "Here is a summary.", "abstained": False, "context_resource_ids": ["r-a1"]}]
    assert score(rows)["by_case"]["empty_id"] == 0.0


def test_unknown_owner_counts_as_leak():
    p = to_pred({"id": "f1", "context_resource_ids": ["r-zz"]}, owners)
    assert p["retrieved"][0]["patient_id"] == "UNKNOWN_OWNER"
