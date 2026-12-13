"""baseline_tesseract.py with a stand-in tesseract that prints the gold transcript."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ED = Path(__file__).resolve().parents[2] / "eval-data"
sys.path.insert(0, str(ED))
import baseline_tesseract as bt  # noqa: E402
import score_doc2fhir as sd  # noqa: E402
from scoring_common import read_jsonl  # noqa: E402


def test_baseline_lines_score_ocr_like_the_pipeline(tmp_path):
    gold = {g["report_id"]: g for g in read_jsonl(ED / "doc2fhir/dev/gold_text.jsonl")}
    by_name = {}
    for m in read_jsonl(ED / "doc2fhir/dev/manifest.jsonl"):
        for p in m.get("image_paths", []):
            by_name[Path(p["path"]).name] = next(x["text"] for x in gold[m["report_id"]]["pages"] if x["page"] == p["page"])
    (tmp_path / "pages.json").write_text(json.dumps(by_name))
    fake = tmp_path / "tesseract"
    fake.write_text(f"""#!{sys.executable}
import json, sys
from pathlib import Path
if sys.argv[1] == "--version":
    print("tesseract 0.0-fake"); sys.exit(0)
print(json.load(open({str(tmp_path / 'pages.json')!r}))[Path(sys.argv[1]).name])
""")
    fake.chmod(0o755)
    out = tmp_path / "tess.jsonl"
    assert bt.main(["--set", "dev", "--conditions", "scan_clean,photo", "--limit", "6",
                    "--files", str(tmp_path), "--out", str(out), "--tesseract-cmd", str(fake)]) == 0
    lines = read_jsonl(out)
    assert lines and all(l["engine"] == "tesseract 0.0-fake" and l["bundle"] is None for l in lines)
    s = sd.score_set("dev", lines, only_predicted=True)["summary"]["all"]
    assert s["ocr_char_accuracy"] == 1.0 and s["items"] == len(lines)
    assert bt.main(["--set", "dev", "--conditions", "scan_clean,photo", "--limit", "6",      # resumes: nothing new
                    "--files", str(tmp_path), "--out", str(out), "--tesseract-cmd", str(fake)]) == 0
    assert len(read_jsonl(out)) == len(lines)
