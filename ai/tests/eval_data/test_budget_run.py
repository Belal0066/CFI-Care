"""budget_run projects only from measured conditions and says UNMEASURED otherwise."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval-data"))
import budget_run as br  # noqa: E402


def _run(tmp_path, rows, startup={"ocr": 50, "gateway": 10}):
    (tmp_path / "doc2fhir_dev.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "summary.json").write_text(json.dumps({"startup_sec": startup, "profile": "p"}))
    return tmp_path


def test_projection_uses_per_condition_seconds(tmp_path):
    conds = ["pdf", "photo", "scan_clean", "scan_noisy"]
    rows = [{"condition": c, "n_pages": 2, "sec_per_page": 10.0} for c in conds]
    b = br.budget(_run(tmp_path, rows), price=1.0, margin=1.0)
    pages = sum(br.pages_by_condition("test_primary").values())
    assert b["sets"]["test_primary"]["run_hours"] == round(pages * 10 / 3600, 2)
    total = sum(sum(br.pages_by_condition(s).values()) for s in br.SETS) * 10 + 2 * 60
    assert b["both_sets"]["gpu_hours_with_margin"] == round(total / 3600, 2)


def test_unseen_condition_is_unmeasured_and_failed_items_ignored(tmp_path):
    rows = [{"condition": "pdf", "n_pages": 1, "sec_per_page": 5.0},
            {"condition": "photo", "n_pages": 1, "sec_per_page": 99.0, "error": "timeout"}]
    b = br.budget(_run(tmp_path, rows), price=1.0, margin=1.0)
    assert "UNMEASURED" in b["sets"]["test_primary"]["projection"]
    assert "both_sets" not in b and b["measured"] == {"pdf": {"sec_per_page": 5.0, "pages": 1}}
