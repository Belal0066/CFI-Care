"""
Offline tests for the API fixes (audit CA P0-5 patient isolation, P0-8 default egress).

Heavy dependencies (Redis, Qdrant, sentence-transformers, FHIR models, the OpenAI
SDK) are replaced with stubs, and no test touches the network.

Run:  cd ai/src/ai && PYTHONPATH=$PWD python -m pytest src/api/test_api_fixes.py
"""
import asyncio
import importlib
import os
import sys
import types
from unittest import mock

import pytest

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Query rewriter egress (P0-8)
# ---------------------------------------------------------------------------
class SpyOpenAI:
    """Stands in for openai.AsyncOpenAI; records every client that gets built."""
    built = []

    def __init__(self, base_url=None, api_key=None, **kw):
        self.base_url, self.api_key = base_url, api_key
        SpyOpenAI.built.append(self)
        outer = self

        class _Completions:
            async def create(self, **kwargs):
                outer.last = kwargs
                msg = types.SimpleNamespace(content="what drugs is John Doe on?")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

        self.chat = types.SimpleNamespace(completions=_Completions())


@pytest.fixture
def rewriter_mod(monkeypatch):
    SpyOpenAI.built = []
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=SpyOpenAI))
    for var in ("QUERY_REWRITER_USE_GROQ", "GROQ_API_KEY", "LLAMACPP_API_BASE", "LLAMACPP_API_KEY",
                "MODEL_NAME", "GROQ_MODEL"):
        monkeypatch.delenv(var, raising=False)
    sys.modules.pop("src.agent.query_rewriter", None)
    return importlib.import_module("src.agent.query_rewriter")


HISTORY = [{"role": "user", "content": "Find Pat-001"}, {"role": "assistant", "content": "John Doe, 45M"}]


class TestRewriterEgress:
    def test_importing_builds_no_client(self, rewriter_mod):
        assert SpyOpenAI.built == []

    def test_default_goes_to_local_endpoint_even_with_a_groq_key(self, rewriter_mod, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "present-but-not-opted-in")
        out = run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY))
        assert out == "what drugs is John Doe on?"
        assert len(SpyOpenAI.built) == 1
        client = SpyOpenAI.built[0]
        assert "groq" not in client.base_url
        assert client.base_url.startswith("http://localhost") and client.base_url.endswith("/v1")
        assert client.api_key != "present-but-not-opted-in"

    def test_configured_local_endpoint_is_used(self, rewriter_mod, monkeypatch):
        monkeypatch.setenv("LLAMACPP_API_BASE", "http://sglang:30000/v1")
        monkeypatch.setenv("MODEL_NAME", "medgemma-27b")
        run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY))
        assert SpyOpenAI.built[0].base_url == "http://sglang:30000/v1"
        assert SpyOpenAI.built[0].last["model"] == "medgemma-27b"

    def test_no_history_or_no_trigger_word_builds_nothing(self, rewriter_mod):
        rw = rewriter_mod.QueryRewriter()
        assert run(rw.rewrite("what drugs is he on?", [])) == "what drugs is he on?"
        assert run(rw.rewrite("list the creatinine values", HISTORY)) == "list the creatinine values"
        assert SpyOpenAI.built == []

    def test_opt_in_with_key_uses_groq(self, rewriter_mod, monkeypatch):
        monkeypatch.setenv("QUERY_REWRITER_USE_GROQ", "true")
        monkeypatch.setenv("GROQ_API_KEY", "k")
        run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY))
        assert SpyOpenAI.built[0].base_url == "https://api.groq.com/openai/v1"

    def test_opt_in_without_key_stays_local(self, rewriter_mod, monkeypatch):
        monkeypatch.setenv("QUERY_REWRITER_USE_GROQ", "true")
        run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY))
        assert "groq" not in SpyOpenAI.built[0].base_url

    def test_falsy_flags_stay_local(self, rewriter_mod, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "k")
        for v in ("", "0", "false", "no", "off"):
            monkeypatch.setenv("QUERY_REWRITER_USE_GROQ", v)
            SpyOpenAI.built.clear()
            run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY))
            assert "groq" not in SpyOpenAI.built[0].base_url, v

    def test_local_failure_returns_the_original_query(self, rewriter_mod, monkeypatch):
        async def boom(self, **kw):
            raise RuntimeError("server down")
        monkeypatch.setattr(SpyOpenAI, "__init__", lambda self, **kw: setattr(
            self, "chat", types.SimpleNamespace(completions=types.SimpleNamespace(create=lambda **k: boom(self, **k)))))
        assert run(rewriter_mod.QueryRewriter().rewrite("what drugs is he on?", HISTORY)) == "what drugs is he on?"


# ---------------------------------------------------------------------------
# /chat patient isolation (P0-5)
# ---------------------------------------------------------------------------
HEAVY = [
    "redis", "qdrant_client", "qdrant_client.models", "sentence_transformers",
    "prometheus_fastapi_instrumentator", "fhir", "fhir.resources",
    "fhir.resources.patient", "fhir.resources.observation", "fhir.resources.condition",
    "fhir.resources.encounter", "src.shared.db_clients", "src.ingestion.service",
    "src.ingestion.toon",
]


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=SpyOpenAI))
    for name in HEAVY:
        monkeypatch.setitem(sys.modules, name, mock.MagicMock())
    for var in ("QUERY_REWRITER_USE_GROQ", "GROQ_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    for name in ("src.api.FastAPI_Backend", "src.agent.query_rewriter"):
        sys.modules.pop(name, None)
    mod = importlib.import_module("src.api.FastAPI_Backend")
    yield mod
    sys.modules.pop("src.api.FastAPI_Backend", None)


def post(mod, **body):
    body.setdefault("query", "what drugs is the patient on?")
    return TestClient(mod.app).post("/chat", json=body)


class TestChatPatientIsolation:
    def test_default_request_without_patient_id_is_rejected(self, backend):
        assert post(backend).status_code == 422

    def test_blank_patient_id_is_rejected(self, backend):
        for pid in ("", "   ", None):
            assert post(backend, patient_id=pid).status_code == 422, pid

    def test_legacy_rag_mode_is_gone(self, backend):
        assert post(backend, mode="rag", patient_id="p1").status_code == 422
        assert post(backend, mode="rag").status_code == 422

    def test_default_mode_is_auto(self, backend):
        assert backend.ChatRequest(query="q", patient_id="p1").mode == "auto"

    def test_auto_mode_passes_the_patient_id_to_the_graph(self, backend):
        seen = {}

        async def fake_graph(req):
            seen["pid"] = req.patient_id
            from fastapi.responses import PlainTextResponse
            return PlainTextResponse("ok")
        with mock.patch.object(backend, "_run_agent_graph", fake_graph), \
             mock.patch.object(backend.IntentClassifier, "classify",
                               return_value=(types.SimpleNamespace(value="medication"), 0.9)):
            r = post(backend, patient_id="p1")
        assert r.status_code == 200 and seen["pid"] == "p1"

    @pytest.mark.parametrize("mode", ["auto", "mcp"])
    def test_chart_path_receives_the_patient_id(self, backend, mode):
        seen = {}

        async def fake_viz(req):
            seen["pid"] = req.patient_id
            return {"image_base64": None}
        with mock.patch.object(backend, "_call_viz_endpoint", fake_viz), \
             mock.patch.object(backend.IntentClassifier, "classify",
                               return_value=(types.SimpleNamespace(value="visualization"), 0.9)):
            r = post(backend, mode=mode, patient_id="p1", query="chart creatinine")
        assert r.status_code == 200 and seen["pid"] == "p1"

    def test_chart_request_without_id_is_rejected_in_mcp_mode(self, backend):
        with mock.patch.object(backend.IntentClassifier, "classify",
                               return_value=(types.SimpleNamespace(value="visualization"), 0.9)):
            assert post(backend, mode="mcp", query="chart creatinine").status_code == 422

    def test_chart_fetch_never_searches_without_a_patient_filter(self, backend):
        from fastapi import HTTPException
        qdrant = sys.modules["src.shared.db_clients"].qdrant_client
        qdrant.reset_mock()
        with pytest.raises(HTTPException) as e:
            run(backend._call_viz_endpoint(backend._VizChatRequest(query="chart creatinine")))
        assert e.value.status_code == 422
        qdrant.connect.assert_not_called()


# ---------------------------------------------------------------------------
# Redis default (LR-B06)
# ---------------------------------------------------------------------------
class TestRedisDefault:
    def test_default_host_is_local(self, backend):
        if "REDIS_HOST" not in os.environ:
            assert backend.REDIS_HOST == "localhost"
            assert backend.REDIS_PORT == int(os.environ.get("REDIS_PORT", 6379))

    def test_unreachable_redis_leaves_no_client(self, backend, monkeypatch):
        class DeadRedis:
            def __init__(self, **kw):
                pass

            def ping(self):
                raise ConnectionError("refused")

        monkeypatch.setattr(backend.redis, "Redis", DeadRedis)
        monkeypatch.setattr(backend, "REDIS_HOST", "localhost")
        backend.state.redis_client = None

        async def start_and_stop():
            async with backend.lifespan(backend.app):
                return backend.state.redis_client

        try:
            assert run(start_and_stop()) is None
        except Exception as exc:  # later startup steps (Qdrant) may need services
            assert backend.state.redis_client is None, exc
