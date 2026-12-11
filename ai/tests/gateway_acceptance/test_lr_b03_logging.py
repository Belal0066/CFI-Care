"""LR-B03: create_app turns logging on so stage timings reach the log."""
import json
import logging

from gateway.app import create_app
from gateway.observability import StructuredLogger


def test_create_app_enables_info_logging(gateway_settings, caplog):
    logging.getLogger().setLevel(logging.WARNING)
    create_app(gateway_settings)
    assert logging.getLogger().getEffectiveLevel() == logging.INFO

    with caplog.at_level(logging.NOTSET):
        StructuredLogger(logging.getLogger("gateway.orchestrator"), "job-1").info(
            "stage_complete", stage="ocr", duration_sec=1.25)
    event = json.loads(caplog.records[-1].getMessage())
    assert event["correlation_id"] == "job-1"
    assert event["stage"] == "ocr" and event["duration_sec"] == 1.25
