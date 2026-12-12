"""Retrieval never turns a broken index or a missing sparse model into quiet results.

RAG audit 2026-12-12: A06 (reading a missing collection created it empty, so the
agent abstained and must-abstain items passed for free) and A07 (hybrid silently
became dense-only and the run row still said hybrid).
"""
from types import SimpleNamespace

import pytest

from src.retrieval import service
from src.shared import db_clients


class FakeQdrant:
    def __init__(self, collections=(), count=0):
        self.names = list(collections)
        self.points = count
        self.created = []

    def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in self.names])

    def count(self, collection_name, exact=True):
        return SimpleNamespace(count=self.points)

    def create_collection(self, collection_name, **kw):
        self.created.append(collection_name)
        self.names.append(collection_name)

    def upsert(self, **kw):
        self.points += len(kw["points"])


def _client(fake, name="mimic_demo_fhir"):
    c = db_clients.QdrantVectorClient()
    c.collection_name = name
    c.client = fake
    return c


def test_reader_refuses_a_missing_collection_and_creates_nothing():
    fake = FakeQdrant(collections=["other"])
    with pytest.raises(db_clients.CollectionNotReadyError, match="does not exist"):
        _client(fake).connect()
    assert fake.created == []


def test_reader_refuses_an_empty_collection():
    with pytest.raises(db_clients.CollectionNotReadyError, match="is empty"):
        _client(FakeQdrant(collections=["mimic_demo_fhir"], count=0)).connect()


def test_reader_accepts_a_populated_collection():
    fake = FakeQdrant(collections=["mimic_demo_fhir"], count=12)
    assert _client(fake).connect() is fake


def test_writer_still_creates_the_collection():
    fake = FakeQdrant()
    c = _client(fake)
    c.upsert_points([{"point_id": "p1", "vector": [0.1, 0.2], "payload": {"patient_id": "x"}}])
    assert fake.created == ["mimic_demo_fhir"] and fake.points == 1
    assert c.connect() is fake  # and a reader may now use it


def _retriever_without_sparse(monkeypatch):
    hit = SimpleNamespace(id="o1-0", score=0.8, vector={"text-dense": [1.0, 0.0]},
                          payload={"id": "o1-0", "toon_content": "x", "parent_node_id": "o1"})

    class Q:
        def search(self, **kw):
            return [hit]

    monkeypatch.setattr(service, "qdrant_client", SimpleNamespace(connect=lambda: Q(), collection_name="c"))
    monkeypatch.setattr(service.IngestionService, "get_embedding", classmethod(lambda c, q: [1.0, 0.0]))
    monkeypatch.setattr(service.IngestionService, "get_sparse_embedding", classmethod(lambda c, q: None))
    return service.HybridRetriever()


def test_missing_sparse_model_is_recorded_as_dense(monkeypatch):
    monkeypatch.delenv("EVAL_MODE", raising=False)
    monkeypatch.delenv("RAG_STRICT_RETRIEVAL", raising=False)
    r = _retriever_without_sparse(monkeypatch)
    assert r.search("pat-1", "glucose", limit=3, mode="hybrid")
    assert r.last_search["mode_requested"] == "hybrid"
    assert r.last_search["mode_effective"] == "dense"
    assert "sparse model" in r.last_search["fallback"]


def test_eval_mode_refuses_a_dense_only_fallback(monkeypatch):
    monkeypatch.setenv("EVAL_MODE", "1")
    monkeypatch.delenv("RAG_STRICT_RETRIEVAL", raising=False)
    r = _retriever_without_sparse(monkeypatch)
    with pytest.raises(service.RetrievalDegradedError, match="requested 'hybrid'"):
        r.search("pat-1", "glucose", limit=3, mode="hybrid")


def test_dense_mode_is_not_a_fallback(monkeypatch):
    monkeypatch.setenv("EVAL_MODE", "1")
    r = _retriever_without_sparse(monkeypatch)
    r.search("pat-1", "glucose", limit=3, mode="dense")
    assert r.last_search == {"mode_requested": "dense", "mode_effective": "dense", "fallback": None}
