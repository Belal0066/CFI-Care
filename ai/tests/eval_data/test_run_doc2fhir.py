"""The DOC2FHIR eval driver talks to the gateway API correctly and writes scorer-ready rows."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import httpx
from PIL import Image

ED = Path(__file__).resolve().parents[2] / "eval-data"
sys.path.insert(0, str(ED))

import run_doc2fhir as rd  # noqa: E402
import score_doc2fhir as sd  # noqa: E402
from scoring_common import read_jsonl  # noqa: E402

MANIFEST = read_jsonl(ED / "doc2fhir/dev/manifest.jsonl")
GOLD_TEXT = {g["report_id"]: "\n".join(p["text"] for p in g["pages"]) for g in read_jsonl(ED / "doc2fhir/dev/gold_text.jsonl")}
GOLD_FHIR = {b["id"].removeprefix("gold-"): b for b in read_jsonl(ED / "doc2fhir/dev/gold_fhir.jsonl")}


def fake_files(root: Path, item: dict) -> None:
    for f in item.get("image_paths", []):
        p = root / f["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (40, 60), "white").save(p, format="PNG" if p.suffix == ".png" else "JPEG")
    if "pdf_path" in item:
        p = root / item["pdf_path"]["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4 fake")


def gateway(final_state="COMPLETED", busy_first=False):
    seen = {"uploads": [], "busy": busy_first}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/documents/upload":
            if seen["busy"]:
                seen["busy"] = False
                return httpx.Response(503)
            body = req.content
            seen["uploads"].append(body)
            rid = next(m["report_id"] for m in MANIFEST if rd.fhir_id(m["id"]).encode() in body)
            return httpx.Response(200, json={"job_id": f"job-{rid}", "state": "PENDING"})
        job = req.url.path.split("/")[3]
        rid = job.removeprefix("job-")
        if req.url.path.endswith("/status"):
            return httpx.Response(200, json={"state": final_state})
        return httpx.Response(200, json={
            "job": {"error_code": "X" if final_state == "FAILED" else None, "error_message": "boom"},
            "ocr_output": {"extracted_text": GOLD_TEXT[rid]}, "fhir_bundle": GOLD_FHIR[rid],
            "stage_metrics": {"end_to_end_sec": 1.0}})
    return httpx.Client(base_url="http://gw", transport=httpx.MockTransport(handler)), seen


def test_driver_rows_score_perfect_through_the_scorer(tmp_path):
    items = [m for m in MANIFEST if m["report_id"] in sorted({x["report_id"] for x in MANIFEST})[:3]]
    for it in items:
        fake_files(tmp_path, it)
    client, seen = gateway()
    rows = [rd.run_item(client, it, tmp_path, timeout_s=5, poll_s=0) for it in items]
    assert all(r["state"] == "COMPLETED" and not r["error"] and r["sec_per_page"] >= 0 for r in rows)
    res = sd.score_set("dev", rows)
    by_id = {r["id"]: r for r in res["items"]}
    assert all(by_id[r["id"]]["field_recall"] == by_id[r["id"]]["n_fields"] for r in rows)
    assert all(by_id[r["id"]]["cer"] == 0 for r in rows)


def test_multi_page_pictures_become_one_image_pdf(tmp_path):
    item = next(m for m in MANIFEST if m["condition"] != "pdf" and m["n_pages"] > 1)
    fake_files(tmp_path, item)
    name, data, ctype, kind = rd.upload_payload(item, tmp_path)
    assert kind == "image_pdf" and ctype == "application/pdf" and data.startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page(?!s)", data)) == item["n_pages"]


def test_failed_job_and_busy_gateway_are_recorded(tmp_path):
    item = next(m for m in MANIFEST if m["condition"] == "pdf")
    fake_files(tmp_path, item)
    client, seen = gateway(final_state="FAILED", busy_first=True)
    row = rd.run_item(client, item, tmp_path, timeout_s=5, poll_s=0)
    assert row["state"] == "FAILED" and row["error"].startswith("X") and len(seen["uploads"]) == 1


def test_missing_file_is_an_error_row_not_a_crash(tmp_path):
    client, _ = gateway()
    row = rd.run_item(client, MANIFEST[0], tmp_path, timeout_s=5, poll_s=0)
    assert row["error"] and row["bundle"] is None and "wall_sec" in row


def test_ids_sent_to_the_gateway_are_valid_fhir_ids():
    import re
    assert all(re.fullmatch(r"[A-Za-z0-9\-.]{1,64}", rd.fhir_id(m["id"])) for m in MANIFEST)


def test_main_keeps_status_json_current_and_resumes(tmp_path, monkeypatch):
    reports = sorted({m["report_id"] for m in MANIFEST})[:2]
    items = [m for m in MANIFEST if m["report_id"] in reports]
    for it in items:
        fake_files(tmp_path, it)
    fresh = [gateway()[0] for _ in range(2)]          # one mock client per run (made before patching)
    monkeypatch.setattr(rd.httpx, "Client", lambda **kw: fresh.pop(0))
    monkeypatch.setenv("GPU_PRICE_PER_HOUR", "0.8")
    sent = []
    import ops.notify
    monkeypatch.setattr(ops.notify, "send", lambda *a, **k: sent.append(a[1]) or True)
    out, st = tmp_path / "rows.jsonl", tmp_path / "status.json"
    argv = ["--set", "dev", "--limit", "2", "--files", str(tmp_path), "--out", str(out), "--status", str(st), "--poll", "0"]
    assert rd.main(argv) == 0
    s = json.loads(st.read_text())
    assert s["job"] == "doc2fhir" and s["done"] == s["total"] == len(items) and s["failed"] == 0
    assert isinstance(s["cost_usd"], float) and s["rate_per_min"] > 0
    assert {"25% done", "50% done", "75% done"} <= set(sent)
    assert rd.main(argv) == 0 and len(read_jsonl(out)) == len(items)   # second run: nothing left to do
