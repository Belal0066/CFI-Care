"""LR-K01: fixed-response stand-ins for a service, on the service's own port. Stdlib only.

  python -m runner.stubs <kind> --host 127.0.0.1 --port N

Kinds:
  downstream  receives DOC2FHIR deliveries (any POST -> 200), counts them; GET /health
  extractor   OpenAI-compatible chat server for the gateway (fixed JSON reply)
  generator   OpenAI-compatible chat server for the RAG graph (fixed text reply, logprobs)
  ocr_app     the OCR app's /parse_api and /status with a fixed lab-report page
  mcp         health only (/health); RAG smoke runs MCP in cache-strict mode
Stubs replace services, never code: the gateway, pipeline and graph run for real (M-27).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STUB_PAGE = (
    "SYNTHETIC - stub OCR page\nPatient: STUB, TEST   Sex / Age: Female / 50\nCollected: 2026-01-15\n"
    "Test  Result  Units  Reference range\nGlucose  91  mg/dL  70 - 99\nPotassium  4.1  mmol/L  3.5 - 5.1\n"
    "Hemoglobin  13.2  g/dL  12.0 - 16.0\n"
)

# Replies the gateway's three LLM calls accept (gateway/doc_classifier.py, structured_extractor.py):
CLASSIFIER_REPLY = {"doc_type": "lab_report", "confidence": 0.9, "rationale": "stub"}
EXTRACTION_REPLY = {  # gateway.intermediate_schema.IntermediateExtraction
    "document_type": "lab_report",
    "patient": {"name": "STUB, TEST", "gender": "female"},
    "encounter": {"date": "2026-01-15"},
    "observations": [
        {"name": "Glucose", "value": "91", "unit": "mg/dL", "effective_date": "2026-01-15",
         "reference_range_low": "70", "reference_range_high": "99", "confidence": 0.9},
        {"name": "Potassium", "value": "4.1", "unit": "mmol/L", "effective_date": "2026-01-15",
         "reference_range_low": "3.5", "reference_range_high": "5.1", "confidence": 0.9},
    ],
}
SUMMARY_REPLY = {"summary": "Stub summary: glucose and potassium within range."}


def extractor_reply(req: dict) -> dict:
    name = ((req.get("response_format") or {}).get("json_schema") or {}).get("name")
    if name == "intermediate":
        return EXTRACTION_REPLY
    if name == "summary":
        return SUMMARY_REPLY
    return CLASSIFIER_REPLY


class _Handler(BaseHTTPRequestHandler):
    kind = "downstream"
    received = 0

    def log_message(self, fmt, *args):  # keep logs short: one line per request
        sys.stderr.write(f"[stub:{self.kind}] {self.command} {self.path}\n")

    def _json(self, code: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):  # noqa: N802
        if self.path in ("/health", "/v1/health", "/readyz", "/status"):
            return self._json(200, {"status": "ok", "stub": self.kind, "received": type(self).received,
                                    "state": "idle"})
        if self.path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": f"stub-{self.kind}", "object": "model"}]})
        return self._json(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        body = self._body()
        if self.kind == "downstream":
            type(self).received += 1
            return self._json(200, {"status": "accepted", "stub": True})
        if self.kind == "ocr_app" and self.path.startswith("/parse_api"):
            return self._json(200, {"ok": True, "markdown": STUB_PAGE, "text": STUB_PAGE, "extracted_text": STUB_PAGE,
                                    "pages": [{"page": 1, "markdown": STUB_PAGE}], "timings": {"total": 0.01}})
        if self.kind in ("extractor", "generator") and self.path.endswith("/chat/completions"):
            req = json.loads(body or b"{}")
            content = json.dumps(extractor_reply(req)) if self.kind == "extractor" else (
                "Stub answer: the record shows a glucose of 91 mg/dL [Observation/stub-1].")
            choice = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
            if req.get("logprobs"):
                choice["logprobs"] = {"content": [{"token": t, "logprob": -0.05, "top_logprobs": []}
                                                  for t in content.split()[:20]]}
            return self._json(200, {"id": "stub", "object": "chat.completion", "created": int(time.time()),
                                    "model": req.get("model", f"stub-{self.kind}"), "choices": [choice],
                                    "usage": {"prompt_tokens": 1, "completion_tokens": len(content.split()),
                                              "total_tokens": 1 + len(content.split())}})
        return self._json(404, {"detail": f"stub {self.kind} has no {self.path}"})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m runner.stubs")
    ap.add_argument("kind", choices=["downstream", "extractor", "generator", "ocr_app", "mcp"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args(argv)
    handler = type(f"{args.kind}Handler", (_Handler,), {"kind": args.kind, "received": 0})
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"stub {args.kind} on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
