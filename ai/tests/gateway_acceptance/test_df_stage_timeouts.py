"""DF P0-9: synchronous HTTP inside `async def` blocked the event loop, so
asyncio.wait_for could never fire and health checks froze during OCR/mapping."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from gateway.adapters.mapper import MapperAdapter, MapperError
from gateway.adapters.ocr import OCRAdapter, OCRError
from gateway.config import GatewaySettings
from gateway.observability import StructuredLogger
from gateway.orchestrator import JobOrchestrator, StageTimeoutError


class SlowOCR:
    """A synchronous adapter that blocks its thread, like httpx.Client does."""

    def __init__(self, seconds: float):
        self.seconds = seconds

    def process_document(self, path: Path):
        time.sleep(self.seconds)
        return SimpleNamespace(
            extracted_text="text", processing_time_sec=self.seconds,
            to_dict=lambda: {"extracted_text": "text", "layouts": []},
        )


class SlowMapper:
    def __init__(self, seconds: float):
        self.seconds = seconds

    def map_to_fhir(self, text, metadata=None):
        time.sleep(self.seconds)
        return SimpleNamespace(fhir_bundle={"resourceType": "Bundle", "entry": []}, processing_time_sec=0.0,
                               model_name="m", to_dict=lambda: {"fhir_bundle": {"resourceType": "Bundle", "entry": []}})


def _orchestrator(tmp_path, ocr=None, mapper=None, **settings_kw) -> JobOrchestrator:
    runtime = tmp_path / "rt"
    settings = GatewaySettings(runtime_dir=runtime, db_path=runtime / "g.db", upload_dir=runtime / "up", **settings_kw)
    settings.ensure_directories()
    repo = MagicMock()
    repo.save_ocr_output.return_value = runtime / "ocr.json"
    repo.save_fhir_output.return_value = runtime / "fhir.json"
    return JobOrchestrator(repo, settings, ocr_adapter=ocr, mapper_adapter=mapper,
                           downstream_adapter=MagicMock(), callback_adapter=MagicMock())


def _log():
    return StructuredLogger(logging.getLogger("t"), correlation_id="j")


async def _ticker(stop: asyncio.Event, ticks: list[float]):
    while not stop.is_set():
        ticks.append(time.monotonic())
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_ocr_stage_timeout_fires_while_loop_stays_responsive(tmp_path):
    orch = _orchestrator(tmp_path, ocr=SlowOCR(3.0))
    ticks: list[float] = []
    stop = asyncio.Event()
    ticker = asyncio.create_task(_ticker(stop, ticks))
    started = time.monotonic()
    with pytest.raises(StageTimeoutError) as err:
        await orch._run_gpu_bound_stage(
            "j", "ocr", 0.3, lambda: orch._run_ocr_stage("j", str(tmp_path / "f.pdf"), _log()), _log())
    elapsed = time.monotonic() - started
    stop.set()
    await ticker
    assert err.value.stage == "ocr"
    assert elapsed < 1.5, f"timeout fired after {elapsed:.2f}s, not near the 0.3s stage limit"
    # the loop kept running during the 0.3s the adapter blocked its thread
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert len(ticks) >= 8 and max(gaps) < 0.25, f"loop blocked: {len(ticks)} ticks, max gap {max(gaps):.3f}s"


@pytest.mark.asyncio
async def test_mapper_stage_timeout_fires_while_loop_stays_responsive(tmp_path):
    orch = _orchestrator(tmp_path, mapper=SlowMapper(3.0))
    ticks: list[float] = []
    stop = asyncio.Event()
    ticker = asyncio.create_task(_ticker(stop, ticks))
    started = time.monotonic()
    with pytest.raises(StageTimeoutError):
        await orch._run_gpu_bound_stage(
            "j", "mapper", 0.3, lambda: orch._run_mapper_stage("j", "text", {}, _log()), _log())
    stop.set()
    await ticker
    assert time.monotonic() - started < 1.5
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < 0.25


@pytest.mark.asyncio
async def test_a_stage_that_finishes_in_time_still_returns(tmp_path):
    orch = _orchestrator(tmp_path, ocr=SlowOCR(0.05))
    out = await orch._run_gpu_bound_stage(
        "j", "ocr", 5, lambda: orch._run_ocr_stage("j", str(tmp_path / "f.pdf"), _log()), _log())
    assert out["extracted_text"] == "text"


@pytest.mark.asyncio
async def test_default_adapters_are_bounded_by_the_stage_timeouts(tmp_path):
    orch = _orchestrator(tmp_path, ocr_stage_timeout_sec=40, mapper_stage_timeout_sec=50, request_timeout_sec=600)
    assert orch.ocr_adapter.overall_timeout_sec == 40
    assert orch.mapper_adapter.overall_timeout_sec == 50
    assert orch.ocr_adapter.timeout_sec <= 40 and orch.mapper_adapter.timeout_sec <= 50


def test_ocr_adapter_stops_retrying_at_the_overall_deadline(tmp_path):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        time.sleep(0.15)
        return httpx.Response(503)

    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF")
    adapter = OCRAdapter("http://x", timeout_sec=5, max_retries=3, retry_delay_sec=0.1, overall_timeout_sec=0.5,
                         transport=httpx.MockTransport(handler))
    started = time.monotonic()
    with pytest.raises(OCRError):
        adapter.process_document(f)
    assert time.monotonic() - started < 1.2
    assert calls["n"] < 4


def test_mapper_adapter_stops_retrying_at_the_overall_deadline():
    def handler(request):
        time.sleep(0.15)
        return httpx.Response(503)

    adapter = MapperAdapter("http://x", timeout_sec=5, max_retries=3, overall_timeout_sec=0.5,
                            transport=httpx.MockTransport(handler))
    started = time.monotonic()
    with pytest.raises(MapperError):
        adapter.map_to_fhir("some text")
    assert time.monotonic() - started < 2.5
