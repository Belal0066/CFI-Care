#!/usr/bin/env python3
"""Send DOC2FHIR manifest items through a running gateway; write scorer-ready results.

One item at a time (profiles set GPU concurrency 1). Resumable: ids already in --out are
skipped, so an interrupted session continues where it stopped. Each line:
  {id, report_id, condition, n_pages, upload, job_id, state, review, ocr_text, bundle,
   error, wall_sec, sec_per_page, stage_metrics}
Picture items with several pages are sent as one image-only PDF (the gateway takes one file
per job); single pages go as the image itself; the born-digital PDF goes as is.

  python run_doc2fhir.py --set dev --limit 5 --out runs/<run>/doc2fhir_dev.jsonl \
      [--gateway http://127.0.0.1:8001] [--files _raw/lab-report-corpus] [--item-timeout 900]
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from ops.jobstatus import JobStatus  # noqa: E402
TERMINAL = {"COMPLETED", "NEEDS_REVIEW", "FAILED"}


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def fhir_id(item_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-." else "-" for c in item_id)[:64]


def upload_payload(item: dict, files_root: Path) -> tuple[str, bytes, str, str]:
    """(filename, bytes, content type, kind)."""
    if item["condition"] == "pdf":
        p = files_root / item["pdf_path"]["path"]
        return p.name, p.read_bytes(), "application/pdf", "pdf"
    pages = [files_root / f["path"] for f in sorted(item["image_paths"], key=lambda f: f["page"])]
    if len(pages) == 1:
        ctype = "image/png" if pages[0].suffix == ".png" else "image/jpeg"
        return pages[0].name, pages[0].read_bytes(), ctype, "image"
    from PIL import Image

    imgs = [Image.open(p).convert("RGB") for p in pages]
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:], resolution=200.0)
    return f"{item['id'].replace(':', '_')}.pdf", buf.getvalue(), "application/pdf", "image_pdf"


def run_item(client: httpx.Client, item: dict, files_root: Path, timeout_s: float, poll_s: float) -> dict:
    row = {"id": item["id"], "report_id": item["report_id"], "condition": item["condition"],
           "n_pages": item["n_pages"], "job_id": None, "state": None, "review": None, "ocr_text": None,
           "bundle": None, "error": None, "stage_metrics": None}
    t0 = time.monotonic()
    try:
        name, data, ctype, kind = upload_payload(item, files_root)
        row["upload"] = kind
        while True:
            r = client.post("/v1/documents/upload", files={"file": (name, data, ctype)},
                            # pdf_id becomes a FHIR resource id: [A-Za-z0-9-.] only
                            data={"pdf_id": fhir_id(item["id"]), "correlation_id": fhir_id(item["id"])})
            if r.status_code not in (429, 503):
                break
            if time.monotonic() - t0 > timeout_s:
                raise TimeoutError("gateway busy for the whole item timeout")
            time.sleep(poll_s)
        r.raise_for_status()
        job_id = row["job_id"] = r.json()["job_id"]
        state = None
        while time.monotonic() - t0 < timeout_s:
            state = client.get(f"/v1/documents/{job_id}/status").json().get("state")
            if state in TERMINAL:
                break
            time.sleep(poll_s)
        row["state"] = state
        if state not in TERMINAL:
            row["error"] = f"timeout after {timeout_s:.0f}s in state {state}"
        else:
            res = client.get(f"/v1/documents/{job_id}/result").json()
            ocr = res.get("ocr_output") or {}
            row["ocr_text"] = ocr.get("extracted_text")
            row["bundle"] = res.get("fhir_bundle")
            row["stage_metrics"] = res.get("stage_metrics")
            row["review"] = state == "NEEDS_REVIEW"
            if state == "FAILED":
                job = res.get("job") or {}
                row["error"] = f"{job.get('error_code')}: {job.get('error_message')}"
    except Exception as exc:  # recorded, never hidden; the run continues with the next item
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["wall_sec"] = round(time.monotonic() - t0, 3)
    row["sec_per_page"] = round(row["wall_sec"] / max(item["n_pages"], 1), 3)
    return row


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--set", required=True, choices=["dev", "test_primary", "test_generalisation"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--gateway", default="http://127.0.0.1:8001")
    ap.add_argument("--files", type=Path, default=HERE / "_raw" / "lab-report-corpus")
    ap.add_argument("--limit", type=int, default=0, help="first N reports (all their items)")
    ap.add_argument("--conditions", default="", help="comma list to restrict, e.g. scan_clean,pdf")
    ap.add_argument("--item-timeout", type=float, default=900)
    ap.add_argument("--poll", type=float, default=1.0)
    ap.add_argument("--status", type=Path, help="status.json to keep current (phase, done/total, ETA)")
    args = ap.parse_args(argv)

    items = read_jsonl(HERE / "doc2fhir" / args.set / "manifest.jsonl")
    if args.conditions:
        keep = set(args.conditions.split(","))
        items = [i for i in items if i["condition"] in keep]
    if args.limit:
        reports = sorted({i["report_id"] for i in items})[: args.limit]
        items = [i for i in items if i["report_id"] in reports]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    done = {r["id"] for r in read_jsonl(args.out)} if args.out.exists() else set()
    todo = [i for i in items if i["id"] not in done]
    already = len(items) - len(todo)
    print(f"{len(items)} items, {already} done, {len(todo)} to run", flush=True)
    status = JobStatus(args.status, "doc2fhir", total=len(items), already_done=already) if args.status else None
    failed = 0
    with httpx.Client(base_url=args.gateway, timeout=60) as client, args.out.open("a", encoding="utf-8") as out:
        for n, item in enumerate(todo, 1):
            row = run_item(client, item, args.files, args.item_timeout, args.poll)
            out.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            out.flush()
            failed += bool(row["error"])
            if status:
                # the error text can quote document content: keep only its first words
                status.update(already + n, failed=failed,
                              error=row["error"].split(":")[0][:80] if row["error"] else None)
            print(f"[{n}/{len(todo)}] {item['id']} {row['state']} {row['wall_sec']}s"
                  f"{' ERROR ' + row['error'][:120] if row['error'] else ''}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
