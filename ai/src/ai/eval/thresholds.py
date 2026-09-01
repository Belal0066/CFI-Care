"""
Calibrated gate thresholds reach the runner at run time (audit EV P0-3).

The configs used to hold literal 0.60 / 0.50 placeholders that were baked into
the runner image before calibration ran. Now a config value of `from_calibration`
is resolved from results/eval-v1/retrieval_study/gate_calibration.json when the
run starts, and the preflight check fails if a literal placeholder is still
present or the calibration file is missing. The configs are also mounted read-only
into the runner container, so editing one never needs an image rebuild.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from eval.common import RESULTS_DIR

FROM_CALIBRATION = "from_calibration"
CALIBRATED_KEYS = ("RELEVANCE_GATE_THRESHOLD", "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD", "INTENT_FILTER_ENABLED")
PLACEHOLDER_VALUES = {"RELEVANCE_GATE_THRESHOLD": 0.60, "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": 0.50}
CALIBRATION_FILE = RESULTS_DIR / "retrieval_study" / "gate_calibration.json"


class CalibrationError(RuntimeError):
    pass


def load_calibration(path: Path | None = None) -> dict:
    """Decision block of gate_calibration.json: the three env values the configs need."""
    path = Path(path or os.getenv("EVAL_CALIBRATION_FILE") or CALIBRATION_FILE)
    if not path.exists():
        raise CalibrationError(f"{path} does not exist; run `prep.sh study` first")
    data = json.loads(path.read_text())
    decision = data.get("decision")
    if not decision:
        raise CalibrationError(f"{path} has no `decision` block (written by eval/retrieval_study.py gate calibration v2)")
    missing = [k for k in CALIBRATED_KEYS if k not in decision]
    if missing:
        raise CalibrationError(f"{path} decision block lacks {missing}")
    hi, lo = float(decision["RELEVANCE_GATE_THRESHOLD"]), float(decision["RELEVANCE_GATE_AMBIGUOUS_THRESHOLD"])
    if lo > hi:
        raise CalibrationError(f"ambiguous threshold {lo} is above the gate threshold {hi}")
    if (hi, lo) == (PLACEHOLDER_VALUES["RELEVANCE_GATE_THRESHOLD"], PLACEHOLDER_VALUES["RELEVANCE_GATE_AMBIGUOUS_THRESHOLD"]):
        raise CalibrationError("calibration equals the 0.60 / 0.50 placeholders; it was not computed from data")
    return {"RELEVANCE_GATE_THRESHOLD": hi, "RELEVANCE_GATE_AMBIGUOUS_THRESHOLD": lo,
            "INTENT_FILTER_ENABLED": bool(decision["INTENT_FILTER_ENABLED"])}


def resolve_env(env: dict, calibration: dict | None) -> dict:
    """Returns the config env with every `from_calibration` value replaced; raises if one cannot be resolved."""
    out = {}
    for key, value in (env or {}).items():
        if str(value) == FROM_CALIBRATION:
            if calibration is None or key not in calibration:
                raise CalibrationError(f"{key} is `from_calibration` but no calibration is available")
            value = calibration[key]
            value = str(value).lower() if isinstance(value, bool) else str(value)
        out[str(key)] = str(value)
    return out


def placeholder_problems(env: dict) -> list[str]:
    """Names every calibrated key that still holds a literal placeholder number (preflight)."""
    problems = []
    for key, placeholder in PLACEHOLDER_VALUES.items():
        v = (env or {}).get(key)
        if v is None or str(v) == FROM_CALIBRATION:
            continue
        try:
            if abs(float(v) - placeholder) < 1e-9:
                problems.append(f"{key}={v} is the uncalibrated placeholder")
        except ValueError:
            problems.append(f"{key}={v!r} is not a number or `{FROM_CALIBRATION}`")
    return problems


def check_configs(config_dir: Path, calibration: dict | None) -> list[str]:
    """All problems across the graph configs: literal placeholders, or unresolvable markers."""
    import yaml

    problems = []
    for path in sorted(Path(config_dir).glob("*.yaml")):
        cfg = yaml.safe_load(path.read_text()) or {}
        if cfg.get("pipeline") != "graph":
            continue
        env = cfg.get("env") or {}
        problems += [f"{path.name}: {p}" for p in placeholder_problems(env)]
        try:
            resolve_env(env, calibration)
        except CalibrationError as e:
            problems.append(f"{path.name}: {e}")
    return problems
