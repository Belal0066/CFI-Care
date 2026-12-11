"""
Timeouts for MedMCP's outbound calls (LR-B08).

MedMCP runs as its own process and does not import src/shared/config.py, so
its timeouts are read from the environment here, at call time.
"""
import os


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def http_timeout_s() -> float:
    """PubMed and openFDA requests."""
    return _float("MCP_HTTP_TIMEOUT_S", 20.0)


def rxnav_timeout_s() -> float:
    """RxNav name normalization (optional, so kept short)."""
    return _float("MCP_RXNAV_TIMEOUT_S", 5.0)


def llm_timeout_s() -> float:
    """One LLM call made by the router (classification, summaries)."""
    return _float("MCP_LLM_TIMEOUT_S", 60.0)


def llm_max_retries() -> int:
    return int(os.getenv("MCP_LLM_MAX_RETRIES", "1"))
