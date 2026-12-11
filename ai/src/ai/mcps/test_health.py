"""LR-B04: launch.sh and run_session poll GET /health."""
import os
import sys

from fastapi.testclient import TestClient

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def test_health_route(monkeypatch):
    monkeypatch.delenv("MCP_HTTP_CACHE_DIR", raising=False)
    import main

    response = TestClient(main.app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "http_cache_mode": "off"}
