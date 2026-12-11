"""
LR-B08: outbound calls have timeouts, failures are recorded in graph state
(and counted by eval/run.py), and abstention keeps the user's question.
No model, Qdrant or network: a local HTTP server stands in for a hung LLM.
"""
import contextlib
import asyncio
import http.server
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from src.agent import mcp_client
from src.agent.graph import nodes, workflow
from src.retrieval import context_retrieval
from src.retrieval.config import retriever_config
from src.shared.config import InfraConfig, config
from src.agent.tests.test_reasoner_and_graph import FakeLLM, PATIENT, _groups, _state


# ---------------------------------------------------------------- helpers

class _SlowHandler(http.server.BaseHTTPRequestHandler):
    delay = 3.0

    def do_POST(self):
        time.sleep(self.delay)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
        except Exception:
            pass

    def log_message(self, *a):
        pass


@pytest.fixture
def slow_llm(monkeypatch):
    """A local server that answers after 3 s; the LLM read timeout is 0.3 s."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(nodes, "LLAMA_API_BASE", f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setattr(config, "llm_timeout_s", 0.3)
    monkeypatch.setattr(config, "llm_connect_timeout_s", 0.3)
    monkeypatch.setattr(config, "llm_max_retries", 0)
    yield
    server.shutdown()
    server.server_close()


def _graph_state(query):
    return {
        "messages": [HumanMessage(content=query)], "patient_id": PATIENT, "patient_state": {}, "documents": [],
        "mode": "auto", "audit_retry_count": 0, "retrieval_iterations": 0, "internet_evidence": [],
        "errors": [], "fallbacks": [],
    }


# ---------------------------------------------------------------- timeouts from config

def test_llm_client_uses_configured_timeout_and_retries():
    client = nodes.get_llm_client()
    assert isinstance(client.timeout, httpx.Timeout)
    assert client.timeout.read == config.llm_timeout_s
    assert client.timeout.connect == config.llm_connect_timeout_s
    assert client.max_retries == config.llm_max_retries


def test_timeouts_are_env_overridable(monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT_S", "7")
    monkeypatch.setenv("LLM_CONNECT_TIMEOUT_S", "2")
    monkeypatch.setenv("MCP_TOOL_TIMEOUT_S", "9")
    cfg = InfraConfig()
    assert cfg.llm_timeout_s == 7.0 and cfg.llm_connect_timeout_s == 2.0 and cfg.mcp_tool_timeout_s == 9.0
    t = cfg.llm_httpx_timeout()
    assert t.read == 7.0 and t.connect == 2.0


def test_defaults_are_bounded():
    cfg = InfraConfig(_env_file=None)
    assert 0 < cfg.llm_timeout_s <= 300 and 0 < cfg.llm_connect_timeout_s <= 30
    assert 0 < cfg.mcp_tool_timeout_s <= 300


# ---------------------------------------------------------------- hung LLM

def test_hung_llm_times_out_and_is_recorded(slow_llm):
    state = _state("medication", errors=[])
    state.update(nodes.run_deterministic_reasoning(state))
    started = time.perf_counter()
    out = nodes.generate_response(state)
    assert time.perf_counter() - started < 2.5, "the call must stop at the configured timeout"
    assert out["generation_failed"] is True
    assert out["errors"] and out["errors"][-1]["node"] == "generate"
    assert out["errors"][-1]["type"] == "APITimeoutError"


def test_hung_llm_marks_eval_row_as_error_and_run_continues(slow_llm, monkeypatch):
    from eval import run as eval_run

    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", lambda self, **kw: _groups())
    items = [{"id": "q1", "question": "Summarize this patient's case.", "patient_id": PATIENT},
             {"id": "q2", "question": "What medications is the patient on?", "patient_id": PATIENT}]
    rows = [eval_run.run_graph(item, "auto") for item in items]
    for row in rows:
        assert row["error"] and "APITimeoutError" in row["error"]
        assert any(e["type"] == "APITimeoutError" for e in row["errors"])


# ---------------------------------------------------------------- hung MCP

@contextlib.asynccontextmanager
async def _hanging_sse(**kw):
    await asyncio.sleep(30)
    yield None, None


def test_hung_mcp_call_times_out_without_retries(monkeypatch):
    monkeypatch.setattr(config, "mcp_tool_timeout_s", 0.2)
    monkeypatch.setattr(mcp_client, "sse_client", _hanging_sse)
    monkeypatch.setattr(nodes.time, "sleep", lambda s: pytest.fail("a timeout must not be retried"))
    started = time.perf_counter()
    out = nodes._call_mcp_endpoint_protocol("q", "q")
    assert time.perf_counter() - started < 2.0
    block = out["internet_evidence"][0]
    assert block["error_type"] == "TimeoutError"


def test_failed_mcp_is_an_error_not_an_answer(monkeypatch):
    monkeypatch.setattr(nodes, "_call_mcp_endpoint",
                        lambda o, q: {"internet_evidence": [{"error": "MCP tool call failed: TimeoutError: x",
                                                             "error_type": "TimeoutError"}]})
    state = {"messages": [HumanMessage(content="guideline for asthma")], "query": "treatment guidelines for asthma",
             "patient_state": {}, "errors": [], "fallbacks": [], "mode": "mcp"}
    state.update(nodes.query_mcp(state))
    assert state["errors"][-1]["type"] == "TimeoutError"

    fake = FakeLLM("A plausible answer.")
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    out = nodes.generate_response(state)
    assert not fake.calls, "no answer may be generated from a failed lookup"
    assert out["generation_failed"] is True
    assert "A plausible answer." not in out["messages"][-1].content
    assert len(out["errors"]) == 2


def test_medmcp_server_errors_are_recorded(monkeypatch):
    block = {"classification": "G", "raw_data": [{"source": "Guardrail", "content": "Classification Error"}],
             "errors": ["Classification Error: APITimeoutError: x"], "fallbacks": ["PubMed skipped: circuit open"]}
    monkeypatch.setattr(nodes, "_call_mcp_endpoint", lambda o, q: {"internet_evidence": [block]})
    state = {"messages": [HumanMessage(content="q")], "query": "treatment guidelines for asthma",
             "patient_state": {}, "errors": [], "fallbacks": []}
    out = nodes.query_mcp(state)
    assert out["errors"][0]["type"] == "MedMCPError"
    assert out["fallbacks"][0]["type"] == "MedMCPFallback"


# ---------------------------------------------------------------- node exceptions

def _raise(*a, **k):
    raise ConnectionError("qdrant down")


def test_qdrant_failure_without_documents_is_an_error(monkeypatch):
    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", _raise)
    out = nodes.retrieve_patient_context(_state("summary", documents=[], errors=[]))
    assert out["retrieval_path"] == "none" and out["encounter_groups"] == []
    assert out["errors"][-1]["type"] == "ConnectionError"


def test_qdrant_failure_in_graph_is_counted_by_eval_runner(monkeypatch):
    from eval import run as eval_run

    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", _raise)
    fake = FakeLLM("A plausible answer.")
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    row = eval_run.run_graph({"id": "q", "question": "When was the first creatinine measurement recorded?",
                              "patient_id": PATIENT}, "auto")
    assert row["error"] and "ConnectionError" in row["error"]
    assert "A plausible answer." not in row["answer"]


def test_qdrant_failure_with_documents_falls_back_but_never_sufficient(monkeypatch):
    class FakeContextRetriever:
        def __init__(self, documents, patient_state):
            self.documents = documents

        def retrieve(self, query_context, max_docs=None):
            return [SimpleNamespace(node_id="d1", score=0.9, father_id=None, date_issued="2020-01-01")]

    monkeypatch.setattr(retriever_config, "retrieval_gating_mode", "dense_topk")
    monkeypatch.setattr(retriever_config, "graded_retrieval_evaluator_enabled", True)
    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", _raise)
    monkeypatch.setattr(context_retrieval, "ContextRetriever", FakeContextRetriever)
    out = nodes.retrieve_patient_context(_state("summary", documents=[object()], errors=[], fallbacks=[]))
    assert out["retrieval_path"] == "context_fallback"
    assert out["encounter_groups"], "the fallback still returns what it found"
    assert out["has_insufficient_data"] is True
    assert out["retrieval_grade"] == "insufficient"
    assert out["fallbacks"][-1]["type"] == "ConnectionError"
    assert not out.get("errors")


def test_reasoner_failure_records_a_fallback(monkeypatch):
    monkeypatch.setattr(nodes.ClinicalReasoner, "reason", lambda self: _raise())
    out = nodes.run_deterministic_reasoning(_state("medication", fallbacks=[]))
    assert out["fallbacks"][-1] == {"node": "reason", "type": "ConnectionError",
                                    "message": "reasoner failed, generating from the record context only: qdrant down"}


def test_reformulation_failure_records_a_fallback(monkeypatch):
    class Broken:
        chat = SimpleNamespace(completions=SimpleNamespace(create=_raise))

    monkeypatch.setattr(nodes, "get_llm_client", lambda: Broken())
    out = nodes.reformulate_query(_state("summary", fallbacks=[]))
    assert out["retrieval_query"] == "q"
    assert out["fallbacks"][-1]["node"] == "reformulate_query"


# ---------------------------------------------------------------- abstention keeps the question

def test_abstain_appends_and_keeps_the_question():
    state = {"messages": [HumanMessage(content="What is the INR trend?")], "abstain_reason": "no_matching_patient_data"}
    out = workflow._abstain_on_failed_audit(state)
    assert out["abstained"] is True
    assert out["messages"][0].content == "What is the INR trend?"
    assert isinstance(out["messages"][-1], AIMessage)
    assert out["messages"][-1].content == workflow.ABSTENTION_MESSAGES["no_matching_patient_data"]
    assert state["messages"][0].content == "What is the INR trend?", "input state must not be mutated"


def test_abstain_after_failed_audit_replaces_the_unverified_answer():
    state = {"messages": [HumanMessage(content="q"), AIMessage(content="unverified")]}
    out = workflow._abstain_on_failed_audit(state)
    assert [m.content for m in out["messages"]] == ["q", workflow.ABSTENTION_MESSAGES["default"]]


def test_graph_abstention_keeps_the_question(monkeypatch):
    from src.shared.models import EncounterGroup
    from src.agent.tests.test_reasoner_and_graph import CONDITION_TOON, _chunk

    low = [EncounterGroup(encounter_id="c1", score=0.05, date_issued="2020-01-01",
                          chunks=[_chunk("c1", "Condition", CONDITION_TOON, "2020-01-01", is_diagnosis=True)])]
    monkeypatch.setattr(nodes, "get_llm_client", lambda: FakeLLM())
    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", lambda self, **kw: low)
    question = "When was the first creatinine measurement recorded?"
    result = workflow.app.invoke(_graph_state(question))
    assert result["abstained"]
    humans = [m for m in result["messages"] if isinstance(m, HumanMessage)]
    assert humans and humans[-1].content == question
    assert isinstance(result["messages"][-1], AIMessage)
    assert not result.get("errors")
