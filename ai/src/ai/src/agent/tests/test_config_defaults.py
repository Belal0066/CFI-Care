"""
Fix 0.6: the code defaults are the evaluated configuration. eval/configs/full.yaml
is read, never written. The two sampling controls are evaluation-only (they
force temperature 0 and a seed on every call, including chat) and are the one
deliberate difference.
"""
from pathlib import Path

import pytest

from src.retrieval.config import RetrieverConfig

yaml = pytest.importorskip("yaml")
FULL = Path(__file__).resolve().parents[3] / "eval" / "configs" / "full.yaml"
EVAL_ONLY = {"LLM_TEMPERATURE_OVERRIDE", "LLM_SEED"}


def _coerce(value, default):
    if isinstance(default, bool):
        return str(value).lower() in ("1", "true", "yes")
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        return float(value)
    return str(value)


def test_defaults_equal_full_yaml(monkeypatch):
    env = yaml.safe_load(FULL.read_text())["env"]
    for key in env:
        monkeypatch.delenv(key, raising=False)
    cfg = RetrieverConfig()
    wrong = {}
    for key, value in env.items():
        if key in EVAL_ONLY:
            continue
        if str(value) == "from_calibration":
            # Resolved from gate_calibration.json when an eval run starts, so
            # there is no fixed number for the code default to match.
            continue
        default = getattr(cfg, key.lower())
        if default != _coerce(value, default):
            wrong[key] = (default, value)
    assert not wrong, wrong
