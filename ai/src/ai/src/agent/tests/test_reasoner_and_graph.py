"""
Regression tests for fixes 1.1 (blind reasoner), 0.7 (summary crash and
degraded reasoning), 0.3 (honest verification block) and 0.4 (patient
isolation). No model, Qdrant or network is used: the LLM client and the
Qdrant client are fakes.
"""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from src.agent.graph import nodes, workflow
from src.retrieval import service
from src.shared.models import EncounterGroup, RetrievedContext

PATIENT = "pat-1"

CONDITION_TOON = (
    "resourceType: Condition\nid: c1\ncode:\n"
    "  coding[1]{system,code,display}: \"http://snomed.info/sct\",44054006,Diabetes mellitus type 2\n"
)
MED_TOON = (
    "resourceType: MedicationRequest\nid: m1\nstatus: active\nmedicationCodeableConcept:\n"
    "  coding[1]{system,code,display}: x,1,Atorvastatin 40 MG Oral Tablet\n"
)


def _chunk(rid, rtype, toon, date, **flags):
    return RetrievedContext(
        anchor_id=f"{rid}-0", anchor_content=toon, score=0.5,
        parent_node_id=rid, date_issued=date, dense_cosine=0.8,
        resource_type=rtype, date_unix=int(date[:4]) * 1000, **flags,
    )


def _groups():
    return [
        EncounterGroup(encounter_id="m1", score=0.8, date_issued="2021-01-01",
                       chunks=[_chunk("m1", "MedicationRequest", MED_TOON, "2021-01-01", is_medication=True)]),
        EncounterGroup(encounter_id="c1", score=0.7, date_issued="2020-01-01",
                       chunks=[_chunk("c1", "Condition", CONDITION_TOON, "2020-01-01", is_diagnosis=True)]),
    ]


def _state(intent, **kw):
    s = {
        "messages": [HumanMessage(content="q")], "query": "q", "intent": intent,
        "intent_confidence": 0.5, "patient_id": PATIENT, "patient_state": {},
        "documents": [], "encounter_groups": _groups(), "mode": "auto",
    }
    s.update(kw)
    return s


class FakeLLM:
    def __init__(self, text="answer"):
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.text = text

    def _create(self, **kw):
        self.calls.append(kw)
        msg = SimpleNamespace(content=self.text)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, logprobs=None)])


# ---------------------------------------------------------------- 1.1 reasoner

@pytest.mark.parametrize("intent,needle", [("medication", "Atorvastatin"), ("diagnosis", "Diabetes mellitus")])
def test_reasoner_sees_resource_flags(intent, needle):
    out = nodes.run_deterministic_reasoning(_state(intent))["clinical_response"]
    assert not out["has_insufficient_data"], out["explanation"]
    assert needle in out["explanation"]
    assert out["claims"], "reasoner must emit cited claims on FHIR data"
    assert all(c["source_node_ids"] for c in out["claims"])


def test_reasoner_claims_cite_retrieved_resource_ids():
    out = nodes.run_deterministic_reasoning(_state("medication"))["clinical_response"]
    cited = {i for c in out["claims"] for i in c["source_node_ids"]}
    assert cited == {"m1"}


def test_retriever_carries_payload_flags(monkeypatch):
    payload = {"id": "m1-0", "toon_content": MED_TOON, "parent_node_id": "m1", "date_issued": "2021-01-01",
               "resource_type": "MedicationRequest", "is_medication": True, "is_diagnosis": False,
               "is_allergy": False, "date_unix": 1609459200, "event_tag": "MedicationRequest"}
    hit = SimpleNamespace(id="m1-0", payload=payload, score=0.9, vector={"text-dense": [1.0, 0.0]})
    seen = {}

    class FakeQ:
        def search(self, **kw):
            seen["filter"] = kw.get("query_filter")
            return [hit]

    fake = SimpleNamespace(connect=lambda: FakeQ(), collection_name="c")
    monkeypatch.setattr(service, "qdrant_client", fake)
    monkeypatch.setattr(service.IngestionService, "get_embedding", classmethod(lambda c, q: [1.0, 0.0]))
    monkeypatch.setattr(service.IngestionService, "get_sparse_embedding", classmethod(lambda c, q: None))
    res = service.HybridRetriever().search(PATIENT, "meds", limit=3)
    assert res[0].resource_type == "MedicationRequest"
    assert res[0].is_medication is True and res[0].is_diagnosis is False
    assert res[0].date_unix == 1609459200


def test_generator_prompt_uses_reasoner_facts_without_strict_clause(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    state = _state("medication")
    state.update(nodes.run_deterministic_reasoning(state))
    nodes.generate_response(state)
    prompt = fake.calls[0]["messages"][1]["content"]
    assert "Atorvastatin" in prompt
    assert "Stick strictly" not in fake.calls[0]["messages"][0]["content"]


def test_generator_drops_empty_reasoning_and_strict_clause(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    state = _state("medication", encounter_groups=_groups()[1:])  # only a Condition retrieved
    state.update(nodes.run_deterministic_reasoning(state))
    assert state["clinical_response"]["has_insufficient_data"]
    nodes.generate_response(state)
    system, user = (m["content"] for m in fake.calls[0]["messages"])
    assert "Stick strictly" not in system
    assert "No medication events found" not in user
    assert "Diabetes mellitus" in user  # the record context is still given


# ---------------------------------------------------------------- 0.7 summary

def test_summary_intent_with_empty_patient_state_does_not_crash():
    out = nodes.run_deterministic_reasoning(_state("summary", patient_state={}))["clinical_response"]
    assert out["intent"] == "summary"
    assert "Atorvastatin" in out["explanation"] or "Diabetes" in out["explanation"]


def test_summary_intent_with_none_patient_state():
    out = nodes.run_deterministic_reasoning(_state("summary", patient_state=None))["clinical_response"]
    assert out["explanation"]


def test_reasoner_failure_degrades_to_context_only(monkeypatch):
    def boom(self):
        raise RuntimeError("reasoner exploded")

    monkeypatch.setattr(nodes.ClinicalReasoner, "reason", boom)
    out = nodes.run_deterministic_reasoning(_state("medication"))["clinical_response"]
    assert out["has_insufficient_data"] is True and out["claims"] == []
    fake = FakeLLM()
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    state = _state("medication")
    state["clinical_response"] = out
    result = nodes.generate_response(state)
    assert fake.calls and "Atorvastatin" in fake.calls[0]["messages"][1]["content"]
    assert result["messages"][-1].content == "answer"


# ---------------------------------------------------------------- 0.3 verification

def _audit_state(**kw):
    s = _state("medication")
    s["clinical_response"] = {"claims": [{"claim": "x", "source_node_ids": ["m1"]}]}
    s.update(kw)
    return s


def test_audit_without_claims_reports_not_verified():
    out = nodes.audit_claims(_state("medication", clinical_response={"claims": []}))
    assert out["validation_confidence"] is None
    out = nodes.audit_claims(_state("medication", clinical_response=None))
    assert out["validation_confidence"] is None


def test_citation_only_audit_is_not_a_verification_score():
    out = nodes.audit_claims(_audit_state())
    assert out["audit_passed"] is True
    assert out["validation_confidence"] is None  # ids existing is not factual verification


def _final_text(state):
    out = workflow._compute_confidence(state)
    return state["messages"][-1].content, out


def _final_state(**kw):
    s = {"messages": [HumanMessage(content="q"), AIMessage(content="The answer.")],
         "intent_confidence": 1.0, "retrieval_confidence": 0.8, "generation_confidence": 0.9,
         "validation_confidence": None}
    s.update(kw)
    return s


def test_confidence_block_says_not_verified():
    text, out = _final_text(_final_state())
    assert "Factual Verification: not verified" in text
    assert "1.00 (High)" not in text.split("Factual Verification")[1].splitlines()[0]
    assert 0.0 < out["overall_confidence"] <= 1.0


def test_no_confidence_block_on_abstention():
    text, _ = _final_text(_final_state(abstained=True))
    assert "Confidence Assessment" not in text


def test_no_confidence_block_on_generation_error():
    text, _ = _final_text(_final_state(generation_failed=True))
    assert "Confidence Assessment" not in text


def test_generation_error_is_flagged(monkeypatch):
    class Broken:
        chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(RuntimeError("down"))))

    monkeypatch.setattr(nodes, "get_llm_client", lambda: Broken())
    state = _state("medication")
    state.update(nodes.run_deterministic_reasoning(state))
    assert nodes.generate_response(state)["generation_failed"] is True


# ---------------------------------------------------------------- 0.4 isolation

@pytest.mark.parametrize("pid", ["", None])
def test_search_without_patient_id_raises(pid, monkeypatch):
    monkeypatch.setattr(service, "qdrant_client", SimpleNamespace(connect=lambda: pytest.fail("must not reach Qdrant"), collection_name="c"))
    retriever = service.HybridRetriever()
    with pytest.raises(ValueError):
        retriever.search(pid, "anything")
    with pytest.raises(ValueError):
        retriever.search_topk_resources(pid, "anything")
    with pytest.raises(ValueError):
        retriever.search_by_encounter(pid, "anything")


def test_retrieve_node_without_patient_id_raises():
    state = _state("summary", patient_id=None, patient_state={})
    with pytest.raises(ValueError):
        nodes.retrieve_patient_context(state)


def test_chart_extraction_requires_patient_id(monkeypatch):
    with pytest.raises(ValueError):
        nodes._extract_patient_data_for_viz(patient_id="", documents=None, patient_state=None, query="chart")


# ---------------------------------------------------------------- end to end (fakes)

def _run_graph(monkeypatch, query, groups=None, mcp_calls=None):
    fake = FakeLLM("The generated answer.")
    monkeypatch.setattr(nodes, "get_llm_client", lambda: fake)
    monkeypatch.setattr(nodes.HybridRetriever, "search_topk_resources", lambda self, **kw: groups if groups is not None else _groups())

    def fake_mcp(original, optimized):
        (mcp_calls if mcp_calls is not None else []).append(optimized)
        return {"internet_evidence": [{"original_query": original, "raw_data": [{"content": "Label text.", "source": "openFDA"}]}]}

    monkeypatch.setattr(nodes, "_call_mcp_endpoint", fake_mcp)
    state = {
        "messages": [HumanMessage(content=query)], "patient_id": PATIENT, "patient_state": {}, "documents": [],
        "mode": "auto", "audit_retry_count": 0, "retrieval_iterations": 0, "internet_evidence": [],
    }
    return workflow.app.invoke(state), fake


def test_graph_summary_intent_end_to_end(monkeypatch):
    result, _ = _run_graph(monkeypatch, "Summarize this patient's case.")
    text = result["messages"][-1].content
    assert text.startswith("The generated answer.")
    assert "Factual Verification: not verified" in text


def test_graph_external_question_reaches_mcp_without_patient_retrieval(monkeypatch):
    calls = []
    result, fake = _run_graph(monkeypatch, "What is the mechanism of action of amiodarone?", mcp_calls=calls)
    assert calls, "MedMCP must be called for an external-evidence question"
    assert not result.get("encounter_groups")


def test_graph_record_plus_external_question_uses_both(monkeypatch):
    calls = []
    result, fake = _run_graph(monkeypatch, "Does the amiodarone this patient takes interact with his other medications?", mcp_calls=calls)
    assert calls and result["encounter_groups"]
    assert "Label text." in fake.calls[-1]["messages"][1]["content"]
    assert "Atorvastatin" in fake.calls[-1]["messages"][1]["content"]


def test_graph_abstention_has_no_confidence_block(monkeypatch):
    low = [EncounterGroup(encounter_id="c1", score=0.05, date_issued="2020-01-01",
                          chunks=[_chunk("c1", "Condition", CONDITION_TOON, "2020-01-01", is_diagnosis=True)])]
    result, _ = _run_graph(monkeypatch, "When was the first creatinine measurement recorded?", groups=low)
    text = result["messages"][-1].content
    assert result.get("abstained") and "Confidence Assessment" not in text


class TruncatingLLM(FakeLLM):
    def _create(self, **kw):
        self.calls.append(kw)
        msg = SimpleNamespace(content=self.text)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, logprobs=None, finish_reason="length")])


def test_truncated_answer_is_recorded(monkeypatch):
    """RAG-A08: an answer cut at max_tokens must not look complete in the run row."""
    monkeypatch.setattr(nodes, "get_llm_client", lambda: TruncatingLLM("The patient takes Atorv"))
    state = _state("medication")
    state.update(nodes.run_deterministic_reasoning(state))
    assert nodes.generate_response(state)["generation_finish_reason"] == "length"


def test_complete_answer_records_stop(monkeypatch):
    class StopLLM(TruncatingLLM):
        def _create(self, **kw):
            r = super()._create(**kw)
            r.choices[0].finish_reason = "stop"
            return r

    monkeypatch.setattr(nodes, "get_llm_client", lambda: StopLLM("Atorvastatin 40 mg."))
    state = _state("medication")
    state.update(nodes.run_deterministic_reasoning(state))
    assert nodes.generate_response(state)["generation_finish_reason"] == "stop"
