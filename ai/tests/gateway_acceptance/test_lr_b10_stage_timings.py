"""LR-B10: per-stage timings for every DOC2FHIR job (queue, lock, stages, steps)."""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock

import pytest

from df_fakes import FakeLLM, LAB_EXTRACTION, LAB_TEXT, make_pipeline
from gateway.config import GatewaySettings
from gateway.observability import StructuredLogger
from gateway.orchestrator import JobOrchestrator, ServerBusyError

STEPS = {"normalize_sec", "classify_sec", "extract_sec", "summarize_sec", "assemble_sec", "validate_sec"}


def test_structured_pipeline_reports_step_timings(tmp_path):
    doc = tmp_path / "scan.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    out = make_pipeline(FakeLLM(LAB_EXTRACTION)).run(LAB_TEXT, [], doc, "scan.pdf", "ocr", "model")
    assert set(out.stage_timings) == STEPS
    assert all(v >= 0 for v in out.stage_timings.values())


def _orchestrator(tmp_path, **kw) -> JobOrchestrator:
    runtime = tmp_path / "rt"
    settings = GatewaySettings(runtime_dir=runtime, db_path=runtime / "g.db", upload_dir=runtime / "up", **kw)
    settings.ensure_directories()
    return JobOrchestrator(MagicMock(), settings, ocr_adapter=MagicMock(), mapper_adapter=MagicMock(),
                           downstream_adapter=MagicMock(), callback_adapter=MagicMock())


def _log():
    return StructuredLogger(logging.getLogger("t"), correlation_id="j")


@pytest.mark.asyncio
async def test_gpu_stage_records_lock_wait_and_wall(tmp_path):
    orch = _orchestrator(tmp_path)
    timings: dict = {}

    async def op():
        await asyncio.sleep(0.05)
        return {"ok": True}

    assert await orch._run_gpu_bound_stage("j", "ocr", 5, op, _log(), timings=timings) == {"ok": True}
    assert timings["ocr_lock_wait_sec"] >= 0
    assert timings["ocr_wall_sec"] >= 0.04


@pytest.mark.asyncio
async def test_lock_contention_is_timed_too(tmp_path):
    orch = _orchestrator(tmp_path, gpu_lock_timeout_sec=0)
    await orch._gpu_semaphore.acquire()
    timings: dict = {}
    with pytest.raises(ServerBusyError):
        await orch._run_gpu_bound_stage("j", "mapper", 5, lambda: None, _log(), timings=timings)
    assert "mapper_lock_wait_sec" in timings and "mapper_wall_sec" not in timings
