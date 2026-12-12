"""
Offline tests for the MedMCP fixes (audit CA P0-4, P0-7, P0-8).

No test here touches the network: every HTTP call goes through
httpx.MockTransport, and the heavy LLM packages are replaced by stubs.

Run:  cd ai/src/ai/mcps && python -m pytest test_mcp_fixes.py
"""
import asyncio
import functools
import importlib
import json
import os
import sys
import types
from unittest import mock

import httpx
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from adapters import openfda, pubmed, rxnav  # noqa: E402
from adapters.circuit_breaker import CircuitBreaker, CircuitOpenError, CircuitState  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def route_through(module, handler):
    """Make every httpx.AsyncClient(...) use a MockTransport driven by handler.

    httpx is one shared module, so this patches it globally for the duration of
    the `with`; handlers dispatch on request.url.host. Never nest two of these.
    """
    real = httpx.AsyncClient
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    factory = functools.partial(real, transport=httpx.MockTransport(wrapped))
    return mock.patch.object(module.httpx, "AsyncClient", factory), seen


# ---------------------------------------------------------------------------
# Fixtures (small, hand-written openFDA / RxNav / PubMed responses)
# ---------------------------------------------------------------------------
FDA_LABEL = {
    "meta": {"results": {"skip": 0, "limit": 2, "total": 1}},
    "results": [{
        "drug_interactions": ["Anticoagulants: concomitant use increases bleeding risk. " * 3],
        "contraindications": ["Hypersensitivity to aspirin or NSAIDs."],
        "warnings": ["Reye's syndrome in children and teenagers with viral illness."],
        "boxed_warning": ["WARNING: GASTROINTESTINAL BLEEDING"],
        "warnings_and_cautions": ["Monitor renal function."],
        "adverse_reactions": ["Nausea, dyspepsia, tinnitus."],
    }],
}
FDA_NOT_FOUND = {"error": {"code": "NOT_FOUND", "message": "No matches found!"}}

RXNAV_APPROX = {"approximateGroup": {"candidate": [{"rxcui": "1191", "score": "100"}]}}
RXNAV_PROPS = {"properties": {"name": "Aspirin"}}

PUBMED_ESEARCH = {"esearchresult": {"idlist": ["111"]}}
PUBMED_EFETCH = (
    b"<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>111</PMID>"
    b"<Article><ArticleTitle>Aspirin guideline</ArticleTitle>"
    b"<Abstract><AbstractText Label='BACKGROUND'>Text.</AbstractText></Abstract>"
    b"</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
)


def fda_handler(label=FDA_LABEL, status=200):
    def handler(request):
        host = request.url.host
        if host == "rxnav.nlm.nih.gov":
            if request.url.path.endswith("approximateTerm.json"):
                return httpx.Response(200, json=RXNAV_APPROX)
            return httpx.Response(200, json=RXNAV_PROPS)
        return httpx.Response(status, json=label)
    return handler


# ---------------------------------------------------------------------------
# 0.1  openFDA query encoding and label sections
# ---------------------------------------------------------------------------
class TestOpenFdaEncoding:
    def test_search_expression_has_no_literal_plus(self):
        q = openfda.build_search("aspirin")
        assert "+" not in q
        assert " OR " in q and " AND " in q

    def test_exact_encoded_url(self):
        """httpx must send + as a space separator, never %2B."""
        patcher, seen = route_through(openfda, fda_handler())
        with patcher, mock.patch.dict(os.environ):
            os.environ.pop("OPENFDA_API_KEY", None)
            run(openfda.get_drug_interactions("aspirin"))
        fda = [r for r in seen if r.url.host == "api.fda.gov"]
        assert len(fda) == 1
        expected = (
            "https://api.fda.gov/drug/label.json?search="
            "%28openfda.generic_name%3A%22Aspirin%22+OR+openfda.brand_name%3A%22Aspirin%22"
            "+OR+generic_name%3A%22Aspirin%22+OR+brand_name%3A%22Aspirin%22%29"
            "+AND+%28_exists_%3Adrug_interactions+OR+_exists_%3Acontraindications"
            "+OR+_exists_%3Awarnings+OR+_exists_%3Aboxed_warning"
            "+OR+_exists_%3Awarnings_and_cautions+OR+_exists_%3Aadverse_reactions%29"
            "&limit=2"
        )
        assert str(fda[0].url) == expected
        assert "%2B" not in str(fda[0].url)

    def test_recorded_response_returns_all_sections(self):
        patcher, _ = route_through(openfda, fda_handler())
        with patcher:
            res = run(openfda.get_drug_interactions("aspirin"))
        assert res["drug_name"] == "Aspirin"
        assert "bleeding risk" in res["interactions"]
        assert res["contraindications"].startswith("Hypersensitivity")
        assert "Reye" in res["warnings"]
        assert res["boxed_warning"].startswith("WARNING")
        assert res["warnings_and_cautions"] == "Monitor renal function."
        assert res["adverse_reactions"].startswith("Nausea")

    def test_missing_sections_are_omitted(self):
        label = {"results": [{"drug_interactions": ["x"]}]}
        patcher, _ = route_through(openfda, fda_handler(label))
        with patcher:
            res = run(openfda.get_drug_interactions("aspirin"))
        assert res["interactions"] == "x"
        assert "warnings" not in res and "boxed_warning" not in res

    def test_api_key_is_sent_when_configured(self):
        patcher, seen = route_through(openfda, fda_handler())
        with patcher, mock.patch.dict(os.environ, {"OPENFDA_API_KEY": "k"}):
            run(openfda.get_drug_interactions("aspirin"))
        assert [r for r in seen if r.url.host == "api.fda.gov"][0].url.params["api_key"] == "k"


# ---------------------------------------------------------------------------
# 0.8  adapters raise on failure, return empty for no results
# ---------------------------------------------------------------------------
class TestAdaptersRaise:
    def test_openfda_not_found_is_no_result(self):
        patcher, _ = route_through(openfda, fda_handler(FDA_NOT_FOUND, status=404))
        with patcher:
            assert run(openfda.get_drug_interactions("zzzz")) is None

    def test_openfda_other_404_raises(self):
        """A 404 that is not openFDA's NOT_FOUND (the old encoding bug) must not look like 'no results'."""
        patcher, _ = route_through(openfda, fda_handler({"detail": "bad route"}, status=404))
        with patcher, pytest.raises(httpx.HTTPStatusError):
            run(openfda.get_drug_interactions("aspirin"))

    def test_openfda_500_raises(self):
        patcher, _ = route_through(openfda, fda_handler({}, status=500))
        with patcher, pytest.raises(httpx.HTTPStatusError):
            run(openfda.get_drug_interactions("aspirin"))

    def test_openfda_transport_error_raises(self):
        def boom(request):
            if request.url.host == "api.fda.gov":
                raise httpx.ConnectError("down")
            return fda_handler()(request)
        patcher, _ = route_through(openfda, boom)
        with patcher, pytest.raises(httpx.ConnectError):
            run(openfda.get_drug_interactions("aspirin"))

    def test_openfda_survives_rxnav_outage_with_raw_name(self):
        def handler(request):
            if request.url.host == "rxnav.nlm.nih.gov":
                raise httpx.ConnectError("rxnav down")
            return httpx.Response(200, json=FDA_LABEL)
        patcher, seen = route_through(openfda, handler)
        with patcher:
            res = run(openfda.get_drug_interactions("aspirin"))
        assert res["drug_name"] == "aspirin"

    def test_rxnav_raises_on_transport_error_and_5xx(self):
        patcher, _ = route_through(rxnav, lambda r: httpx.Response(503))
        with patcher, pytest.raises(httpx.HTTPStatusError):
            run(rxnav.normalize_drug_name("aspirin"))

    def test_rxnav_no_candidates_is_none(self):
        patcher, _ = route_through(rxnav, lambda r: httpx.Response(200, json={"approximateGroup": {}}))
        with patcher:
            assert run(rxnav.normalize_drug_name("zzzz")) is None

    def test_pubmed_raises_on_failure(self):
        patcher, _ = route_through(pubmed, lambda r: httpx.Response(503))
        with patcher, pytest.raises(httpx.HTTPStatusError):
            run(pubmed.search_pubmed("aspirin"))

    def test_pubmed_transport_error_raises(self):
        def boom(request):
            raise httpx.ConnectError("down")
        patcher, _ = route_through(pubmed, boom)
        with patcher, pytest.raises(httpx.ConnectError):
            run(pubmed.search_pubmed("aspirin"))

    def test_pubmed_no_results_is_empty_list(self):
        patcher, _ = route_through(
            pubmed, lambda r: httpx.Response(200, json={"esearchresult": {"idlist": []}}))
        with patcher:
            assert run(pubmed.search_pubmed("zzzz")) == []

    def test_pubmed_recorded_response(self):
        def handler(request):
            if request.url.path.endswith("esearch.fcgi"):
                return httpx.Response(200, json=PUBMED_ESEARCH)
            return httpx.Response(200, content=PUBMED_EFETCH)
        patcher, _ = route_through(pubmed, handler)
        with patcher:
            res = run(pubmed.search_pubmed("aspirin"))
        assert res[0]["pmid"] == "111" and res[0]["abstract"].startswith("BACKGROUND:")

    def test_pubmed_interactions_raise_and_empty(self):
        patcher, _ = route_through(pubmed, lambda r: httpx.Response(503))
        with patcher, pytest.raises(httpx.HTTPStatusError):
            run(pubmed.search_pubmed_interactions("a", "b"))
        patcher, _ = route_through(
            pubmed, lambda r: httpx.Response(200, json={"esearchresult": {"idlist": []}}))
        with patcher:
            assert run(pubmed.search_pubmed_interactions("a", "b")) == []


# ---------------------------------------------------------------------------
# 0.8  router: failures are not evidence, and the breaker really opens
# ---------------------------------------------------------------------------
def _stub_module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


@pytest.fixture
def router(monkeypatch):
    """Import mcps/router.py with the heavy LLM packages stubbed out."""
    class Msg:
        def __init__(self, content=""):
            self.content = content

    class Graph:
        def __init__(self, *a, **k): ...
        def __getattr__(self, name):
            return lambda *a, **k: self
        def compile(self):
            return self

    created = {"openai": [], "groq": []}

    class ChatOpenAI:
        def __init__(self, **kw):
            created["openai"].append(kw)

    class ChatGroq:
        def __init__(self, **kw):
            created["groq"].append(kw)

    stubs = {
        "langchain_openai": _stub_module("langchain_openai", ChatOpenAI=ChatOpenAI),
        "langchain_groq": _stub_module("langchain_groq", ChatGroq=ChatGroq),
        "langchain_core": _stub_module("langchain_core"),
        "langchain_core.messages": _stub_module(
            "langchain_core.messages", SystemMessage=Msg, HumanMessage=Msg),
        "langgraph": _stub_module("langgraph"),
        "langgraph.graph": _stub_module("langgraph.graph", StateGraph=Graph, END="END"),
    }
    for k, v in stubs.items():
        monkeypatch.setitem(sys.modules, k, v)
    for var in ("LLAMACPP_API_BASE", "LLAMACPP_API_KEY", "GROQ_API_KEY", "MEDMCP_USE_GROQ",
                "EVAL_MODE", "MODEL_NAME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)

    def load(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        sys.modules.pop("router", None)
        mod = importlib.import_module("router")
        mod._created = created
        return mod

    yield load
    sys.modules.pop("router", None)


def classify_c(router_mod, entities=("aspirin",)):
    return {"classification": "C", "query": "q", "entities": list(entities), "raw_data": []}


class TestRouterFailures:
    def test_pubmed_failure_adds_no_evidence_and_trips_breaker(self, router):
        r = router()
        r._pubmed_breaker = CircuitBreaker("pubmed", 3, 60.0)
        calls = []

        def handler(request):
            calls.append(request)
            raise httpx.ConnectError("down")
        patcher, _ = route_through(pubmed, handler)
        state = {"classification": "D", "query": "q", "entities": ["asthma"]}
        with patcher:
            for _ in range(3):
                out = run(r.retriever_node(dict(state)))
                assert all(d["source"] not in ("PubMed",) for d in out["raw_data"])
                assert not any("Connection Error" in d.get("content", "") for d in out["raw_data"])
            assert r._pubmed_breaker.state == CircuitState.OPEN
            before = len(calls)
            run(r.retriever_node(dict(state)))
            assert len(calls) == before, "open breaker must fail fast without calling the API"

    def test_pubmed_no_results_is_not_evidence(self, router):
        r = router()
        patcher, _ = route_through(
            pubmed, lambda req: httpx.Response(200, json={"esearchresult": {"idlist": []}}))
        with patcher:
            out = run(r.retriever_node({"classification": "D", "query": "q", "entities": ["x"]}))
        assert not any(d["source"] == "PubMed" for d in out["raw_data"])
        # MedlinePlus is still tried as the fallback when PubMed found nothing
        assert any(d["source"] == "NIH/MedlinePlus" for d in out["raw_data"])

    def test_openfda_failure_adds_no_evidence_and_trips_breaker(self, router):
        r = router()
        r._openfda_breaker = CircuitBreaker("openfda", 3, 60.0)

        def handler(request):
            if request.url.host == "api.fda.gov":
                return httpx.Response(500)
            if request.url.host == "eutils.ncbi.nlm.nih.gov":
                return httpx.Response(503)
            return fda_handler()(request)
        patcher, _ = route_through(openfda, handler)
        with patcher:
            for _ in range(3):
                out = run(r.retriever_node(classify_c(r)))
                assert out["raw_data"] == []
            assert r._openfda_breaker.state == CircuitState.OPEN

    def test_openfda_success_is_evidence(self, router):
        r = router()
        def handler(request):
            if request.url.host == "eutils.ncbi.nlm.nih.gov":
                return httpx.Response(503)
            return fda_handler()(request)
        patcher, _ = route_through(openfda, handler)
        with patcher:
            out = run(r.retriever_node(classify_c(r)))
        assert [d["source"] for d in out["raw_data"]] == ["OpenFDA"]
        assert "boxed_warning" in json.loads(out["raw_data"][0]["content"])


class TestBreaker:
    def test_opens_after_three_failures_then_fails_fast(self):
        b = CircuitBreaker("t", 3, 60.0)
        n = []

        async def bad():
            n.append(1)
            raise httpx.ConnectError("x")

        async def go():
            for _ in range(3):
                with pytest.raises(httpx.ConnectError):
                    await b.call(bad)
            assert b.state == CircuitState.OPEN
            with pytest.raises(CircuitOpenError):
                await b.call(bad)
        run(go())
        assert len(n) == 3


# ---------------------------------------------------------------------------
# 0.5  router egress: local by default, Groq only on explicit opt-in
# ---------------------------------------------------------------------------
class TestRouterEgress:
    def test_default_is_local_and_never_builds_groq(self, router):
        r = router(GROQ_API_KEY="present-but-not-opted-in")
        assert r._created["groq"] == []
        assert len(r._created["openai"]) == 1
        assert r._created["openai"][0]["openai_api_base"] == "http://localhost:8000/v1"

    def test_configured_endpoint_wins(self, router):
        r = router(LLAMACPP_API_BASE="http://sglang:30000/v1")
        assert r._created["openai"][0]["openai_api_base"] == "http://sglang:30000/v1"
        assert r._created["groq"] == []

    def test_opt_in_with_key_builds_groq(self, router):
        r = router(MEDMCP_USE_GROQ="true", GROQ_API_KEY="k")
        assert len(r._created["groq"]) == 1 and r._created["openai"] == []

    def test_opt_in_without_key_stays_local(self, router):
        r = router(MEDMCP_USE_GROQ="true")
        assert r._created["groq"] == []

    def test_falsy_flag_values_stay_local(self, router):
        for v in ("", "0", "false", "no", "off"):
            r = router(MEDMCP_USE_GROQ=v, GROQ_API_KEY="k")
            assert r._created["groq"] == [], v

    def test_eval_mode_without_endpoint_still_refuses(self, router):
        with pytest.raises(RuntimeError):
            router(EVAL_MODE="1")
        with pytest.raises(RuntimeError):
            router(EVAL_MODE="1", MEDMCP_USE_GROQ="true", GROQ_API_KEY="k")


# ---------------------------------------------------------------------------
# LR-B08  timeouts and recorded failures
# ---------------------------------------------------------------------------
class _HungLLM:
    def invoke(self, *a, **k):
        raise TimeoutError("llm hung")


class TestTimeoutsAndRecordedFailures:
    def test_router_llm_has_explicit_timeout_and_retry_cap(self, router):
        r = router()
        kw = r._created["openai"][0]
        assert kw["timeout"] == 60.0 and kw["max_retries"] == 1

    def test_router_llm_timeout_is_env_overridable(self, router):
        r = router(MCP_LLM_TIMEOUT_S="12", MCP_LLM_MAX_RETRIES="0")
        kw = r._created["openai"][0]
        assert kw["timeout"] == 12.0 and kw["max_retries"] == 0

    def test_groq_llm_has_explicit_timeout(self, router):
        r = router(MEDMCP_USE_GROQ="true", GROQ_API_KEY="k")
        assert r._created["groq"][0]["timeout"] == 60.0

    def test_adapter_http_timeout_comes_from_env(self, monkeypatch):
        seen = []

        def handler(request):
            seen.append(request.extensions.get("timeout"))
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})

        monkeypatch.setenv("MCP_HTTP_TIMEOUT_S", "3")
        patcher, _ = route_through(pubmed, handler)
        with patcher:
            assert run(pubmed.search_pubmed("x")) == []
        assert seen and seen[0]["read"] == 3.0

    def test_classification_failure_is_recorded_as_error(self, router):
        r = router()
        r.llm = _HungLLM()
        out = run(r.classification_node({"query": "q", "classification": "", "errors": []}))
        assert out["classification"] == "G"
        assert out["errors"] and "TimeoutError" in out["errors"][0]

    def test_classifier_without_json_defaults_to_a_as_a_recorded_fallback(self, router):
        """RAG audit A11: a reply with no JSON silently became category A."""
        from types import SimpleNamespace
        r = router()
        r.llm = SimpleNamespace(invoke=lambda msgs: SimpleNamespace(content="I think this is about drugs."))
        out = run(r.classification_node({"query": "warfarin and aspirin?", "classification": "", "fallbacks": []}))
        assert out["classification"] == "A"
        assert out["fallbacks"] and "no JSON" in out["fallbacks"][0]

    def test_classifier_with_json_records_no_fallback(self, router):
        from types import SimpleNamespace
        r = router()
        body = '{"classification": "c", "drug_names": ["warfarin", "aspirin"], "search_keywords": [], "optimized_query": "q"}'
        r.llm = SimpleNamespace(invoke=lambda msgs: SimpleNamespace(content=body))
        out = run(r.classification_node({"query": "q", "classification": "", "fallbacks": []}))
        assert out["classification"] == "C" and out["entities"] == ["warfarin", "aspirin"]
        assert "fallbacks" not in out

    def test_summary_failure_is_recorded_as_fallback(self, router):
        r = router()
        r.llm = _HungLLM()
        content = "x" * 200
        out = run(r.summarizer_node({"query": "q", "raw_data": [{"source": "PubMed", "content": content}],
                                     "fallbacks": []}))
        assert out["raw_data"][0]["content"] == content, "original content kept"
        assert out["fallbacks"] and "TimeoutError" in out["fallbacks"][0]

    def test_skipped_source_is_recorded_as_fallback(self, router):
        r = router()
        r._pubmed_breaker = CircuitBreaker("pubmed", 3, 60.0)

        def handler(request):
            raise httpx.ConnectError("down")
        patcher, _ = route_through(pubmed, handler)
        with patcher:
            out = run(r.retriever_node({"classification": "D", "query": "q", "entities": ["asthma"],
                                        "fallbacks": []}))
        assert any(f.startswith("PubMed skipped: ConnectError") for f in out["fallbacks"])
