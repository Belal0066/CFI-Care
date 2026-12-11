"""LR-B02: the OCR app takes its vLLM URL, port and log path from the env."""
import importlib.util
import sys
import types
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "src/DOC2FHIR/OCR/OCRpipelie/app/option3_ui.py"


def _load(monkeypatch, **env):
    for key in ("OCR_VLLM_URL", "SERVER_URL", "OCR_VLLM_LOG_PATH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # Paddle and PyMuPDF are not installed in the test env; the config code
    # under test does not need them.
    monkeypatch.setitem(sys.modules, "fitz", types.ModuleType("fitz"))
    paddle = types.ModuleType("paddleocr")
    paddle.PaddleOCRVL = object
    monkeypatch.setitem(sys.modules, "paddleocr", paddle)
    monkeypatch.syspath_prepend(str(APP.parent))
    spec = importlib.util.spec_from_file_location("option3_ui_under_test", APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_url_unchanged(monkeypatch):
    assert _load(monkeypatch).SERVER_URL == "http://127.0.0.1:8118/v1"


def test_profile_env_wins(monkeypatch):
    mod = _load(monkeypatch, OCR_VLLM_URL="http://127.0.0.1:9000/v1/", SERVER_URL="http://x:1/v1",
                OCR_VLLM_LOG_PATH="/tmp/ocr.log")
    assert mod.SERVER_URL == "http://127.0.0.1:9000/v1"
    assert str(mod.VLLM_LOG_PATH) == "/tmp/ocr.log"


def test_legacy_server_url_still_read(monkeypatch):
    assert _load(monkeypatch, SERVER_URL="http://h:8200/v1").SERVER_URL == "http://h:8200/v1"
