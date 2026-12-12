"""A dense table chunk is halved until its output fits, instead of failing the item (LR-L09)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "DOC2FHIR"))
from gateway import structured_extractor as se  # noqa: E402
from gateway.intermediate_schema import DocumentType, IntermediateExtraction  # noqa: E402

ROWS = "\n".join(f"TEST{i} | {i}.0 | | mg/dL | 1 - 9" for i in range(60))  # ~1,900 characters


def test_dense_chunk_is_split_deeper_than_twice(monkeypatch):
    calls = []

    def fake_call(self, chunk, doc_type, retry=False):
        calls.append(len(chunk))
        if len(chunk) > 300:  # output only fits for about 9 rows
            raise se._OutputTruncated("truncated")
        return IntermediateExtraction(document_type=doc_type)

    monkeypatch.setattr(se.StructuredExtractor, "_call_extract", fake_call)
    ex = se.StructuredExtractor("http://fake", context_tokens=2048)
    ex._extract_chunk(ROWS, DocumentType.LAB_REPORT)
    assert min(calls) <= 300 and max(calls) == len(ROWS)
    assert any("split after a truncated output" in n for n in ex.last_notes)


def test_still_fails_when_even_two_rows_do_not_fit(monkeypatch):
    def always_truncated(self, chunk, doc_type, retry=False):
        raise se._OutputTruncated("truncated")

    monkeypatch.setattr(se.StructuredExtractor, "_call_extract", always_truncated)
    ex = se.StructuredExtractor("http://fake", context_tokens=2048)
    try:
        ex._extract_chunk(ROWS, DocumentType.LAB_REPORT)
    except ValueError as exc:
        assert "even for a small chunk" in str(exc)
    else:
        raise AssertionError("expected a failure")
