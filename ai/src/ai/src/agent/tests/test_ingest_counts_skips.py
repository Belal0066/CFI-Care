"""Ingestion counts the resources it could not index (RAG audit A12)."""
from src.ingestion import service


def test_failed_resources_are_listed(monkeypatch):
    def prepare(cls, resource, store_raw=True):
        if resource["id"] == "bad":
            raise ValueError("no subject")
        return []

    monkeypatch.setattr(service.IngestionService, "prepare_fhir_resource", classmethod(prepare))
    skipped = []
    n = service.IngestionService.ingest_fhir_batch(
        [{"resourceType": "Observation", "id": "ok"}, {"resourceType": "Observation", "id": "bad"}], skipped=skipped)
    assert n == 0
    assert skipped == ["Observation/bad: ValueError: no subject"]
