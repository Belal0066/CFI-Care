#!/usr/bin/env python3
"""
Latency and throughput benchmark (audit EV P0-7). A separate script, not a by-product
of the quality runs. Runs the real graph in-process against the served model.

    python eval/latency_bench.py --questions eval/data/clinical-eval-v1.jsonl \
        --config eval/configs/full.yaml --gpu-price-per-hour 3.5

What it does (audit section 7):
  * Workload: a request set of N questions (default 100) replayed in a fixed order,
    with the path mix (RAG path vs tool path) printed.
  * Warm, concurrency 1: discard `--warmup` requests (default 10), then >= `--min-requests`
    (default 300) measured requests, P50/P90/P95/P99 with bootstrap intervals. A percentile
    whose n is below the distribution-free minimum (59 for P95, 299 for P99) is marked
    unreliable and P99 is not printed below n = 299.
  * Cold: the very first request after the process starts (embedding models load on first
    use), reported separately, plus TIME_TO_READY_S (container start to /health) from the env.
  * Streaming and TTFT: every chat call is made with stream=True by a client-level wrapper
    (no system code is changed). TTFT = request start to the first content token of the
    LAST LLM call of the request (the final generation); pre-generation time is the start
    of that call minus the request start (routing, retrieval, reasoning, tools).
  * Tokens/s: decode = completion_tokens / (end - first token) of the last call; prefill
    proxy = prompt_tokens / TTFT of the last call; system tokens/s = total output tokens / wall time.
  * Concurrency sweep (default 1, 2, 4, 8), >= `--sweep-requests` (default 200) per level, closed loop.
  * MedMCP HTTP cache must be `strict` (no live network time in the numbers); refused otherwise.
  * Stage breakdown from the per-node latencies at concurrency 1.
  * Cost per query = GPU price per hour / (3600 x sustained requests per second), at concurrency 1,
    and at the highest concurrency whose P95 stays under `--slo-p95-s`.

Conditions (GPU, driver, SGLang flags, dtype) come from eval/docker/preflight.py's manifest.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import QUESTION_SET, RESULTS_DIR, read_jsonl  # noqa: E402
from eval.stats_extra import min_n_for_percentile, percentile, percentile_ci  # noqa: E402

PERCENTILES = (("p50", 0.50), ("p90", 0.90), ("p95", 0.95), ("p99", 0.99))
_local = threading.local()


# ---------------------------------------------------------------- streaming at the client level

def collect_stream(stream, started: float, clock=time.perf_counter) -> dict:
    """Consumes a chat-completions stream; returns text, usage, model and the first-token / end times (seconds from `started`)."""
    parts, first, usage, model, finish = [], None, None, None, None
    for chunk in stream:
        model = getattr(chunk, "model", None) or model
        if getattr(chunk, "usage", None) is not None:
            usage = chunk.usage
        for ch in getattr(chunk, "choices", None) or []:
            delta = getattr(ch, "delta", None)
            piece = getattr(delta, "content", None) if delta is not None else None
            if piece:
                if first is None:
                    first = clock() - started
                parts.append(piece)
            finish = getattr(ch, "finish_reason", None) or finish
    return {"text": "".join(parts), "ttft_s": first, "end_s": clock() - started, "usage": usage,
            "model": model, "finish_reason": finish or "stop"}


def install_streaming_accounting() -> None:
    """
    Wraps openai's chat.completions.create: calls without tools are made with stream=True and
    the result is re-assembled into an ordinary ChatCompletion, so the graph is unchanged.
    Each call is appended to the thread's call list with ttft and token usage.
    """
    from openai.resources.chat.completions import Completions
    from openai.types.chat import ChatCompletion, ChatCompletionMessage
    from openai.types.chat.chat_completion import Choice
    from openai.types.completion_usage import CompletionUsage

    original = Completions.create

    def create(self, *args, **kwargs):
        kwargs.setdefault("timeout", float(os.getenv("LLM_TIMEOUT_S", "120")))
        calls = getattr(_local, "calls", None)
        if kwargs.get("tools") or kwargs.get("stream"):
            return original(self, *args, **kwargs)
        started = time.perf_counter()
        kwargs["stream"] = True
        kwargs["stream_options"] = {"include_usage": True}
        try:
            got = collect_stream(original(self, *args, **kwargs), started)
        except Exception as e:
            if calls is not None:
                calls.append({"error": f"{type(e).__name__}: {e}", "start": started, "end": time.perf_counter()})
            raise
        u = got["usage"]
        if calls is not None:
            calls.append({"start": started, "end": started + got["end_s"], "ttft_s": got["ttft_s"],
                          "prompt_tokens": getattr(u, "prompt_tokens", None),
                          "completion_tokens": getattr(u, "completion_tokens", None)})
        usage = CompletionUsage(prompt_tokens=getattr(u, "prompt_tokens", 0) or 0,
                                completion_tokens=getattr(u, "completion_tokens", 0) or 0,
                                total_tokens=(getattr(u, "prompt_tokens", 0) or 0) + (getattr(u, "completion_tokens", 0) or 0))
        return ChatCompletion(
            id="stream", object="chat.completion", created=int(time.time()), model=got["model"] or "",
            choices=[Choice(index=0, finish_reason=got["finish_reason"] if got["finish_reason"] in ("stop", "length") else "stop",
                            message=ChatCompletionMessage(role="assistant", content=got["text"]))],
            usage=usage)

    Completions.create = create


# ---------------------------------------------------------------- per-request and per-level statistics

def summarize_request(calls: list[dict], t_start: float, t_end: float) -> dict:
    """
    One request's timing from its LLM call records (times from time.perf_counter).
    The LAST call with a first token is the final generation.
    """
    e2e = t_end - t_start
    ok = [c for c in calls if "error" not in c and c.get("ttft_s") is not None]
    out = {"e2e_s": e2e, "n_llm_calls": len(calls), "llm_errors": sum(1 for c in calls if "error" in c),
           "completion_tokens": sum(c.get("completion_tokens") or 0 for c in calls),
           "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls)}
    if not ok:
        return out
    last = ok[-1]
    ttft = (last["start"] - t_start) + last["ttft_s"]
    out.update({
        "ttft_s": ttft,
        "pre_generation_s": last["start"] - t_start,
        "generation_s": last["end"] - last["start"],
        "last_prompt_tokens": last.get("prompt_tokens"), "last_completion_tokens": last.get("completion_tokens"),
    })
    decode_s = last["end"] - (last["start"] + last["ttft_s"])
    if last.get("completion_tokens") and decode_s > 0:
        out["decode_tokens_per_s"] = last["completion_tokens"] / decode_s
    if last.get("prompt_tokens") and last["ttft_s"] > 0:
        out["prefill_tokens_per_s_proxy"] = last["prompt_tokens"] / last["ttft_s"]
    return out


def dist(values: list[float]) -> dict:
    """P50/P90/P95/P99 with bootstrap CIs; P99 is withheld below n = 299, others flagged unreliable below their minimum n."""
    vals = [v for v in values if v is not None]
    out = {"n": len(vals)}
    for name, p in PERCENTILES:
        if name == "p99" and len(vals) < min_n_for_percentile(0.99):
            out[name] = None
            out["p99_note"] = f"not reported: n={len(vals)} < {min_n_for_percentile(0.99)}"
            continue
        out[name] = percentile_ci(vals, p, n_resamples=1000)
    if vals:
        out["mean"] = sum(vals) / len(vals)
    return out


def summarize_level(requests: list[dict], wall_s: float, concurrency: int) -> dict:
    """Latency distributions plus throughput for one load level."""
    n_err = sum(1 for r in requests if r.get("error") or r.get("llm_errors"))
    out_tokens = sum(r.get("completion_tokens") or 0 for r in requests)
    return {
        "concurrency": concurrency, "n_requests": len(requests), "n_with_errors": n_err, "wall_s": wall_s,
        "requests_per_s": len(requests) / wall_s if wall_s else None,
        "output_tokens_per_s": out_tokens / wall_s if wall_s else None,
        "e2e_s": dist([r["e2e_s"] for r in requests]),
        "ttft_s": dist([r.get("ttft_s") for r in requests]),
        "pre_generation_s": dist([r.get("pre_generation_s") for r in requests]),
        "decode_tokens_per_s_median": percentile([r["decode_tokens_per_s"] for r in requests if r.get("decode_tokens_per_s")], 0.5)
        if any(r.get("decode_tokens_per_s") for r in requests) else None,
        "prefill_tokens_per_s_proxy_median": percentile([r["prefill_tokens_per_s_proxy"] for r in requests if r.get("prefill_tokens_per_s_proxy")], 0.5)
        if any(r.get("prefill_tokens_per_s_proxy") for r in requests) else None,
        "mean_prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in requests) / len(requests) if requests else None,
        "mean_completion_tokens": out_tokens / len(requests) if requests else None,
    }


def cost_per_query(gpu_price_per_hour: float, requests_per_s: float) -> float | None:
    """GPU price per hour / (3600 x sustained requests per second)."""
    if not requests_per_s or requests_per_s <= 0:
        return None
    return gpu_price_per_hour / (3600.0 * requests_per_s)


def knee(levels: list[dict], slo_p95_s: float) -> dict | None:
    """The highest-throughput level whose P95 end-to-end latency meets the SLO (None if even concurrency 1 misses it)."""
    ok = [l for l in levels if l["e2e_s"].get("p95") and l["e2e_s"]["p95"]["value"] <= slo_p95_s]
    return max(ok, key=lambda l: l["requests_per_s"]) if ok else None


def parse_prometheus_counters(text: str, wanted: tuple[str, ...]) -> dict[str, float]:
    """Sums every sample of the wanted metric names in Prometheus exposition text."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name in wanted:
            try:
                out[name] = out.get(name, 0.0) + float(line.rsplit(" ", 1)[1])
            except ValueError:
                pass
    return out


def server_token_totals(base_url: str) -> dict[str, float] | None:
    """Server token counters (SGLang --enable-metrics, vLLM, llama.cpp --metrics); None if unavailable."""
    import httpx
    try:
        text = httpx.get(f"{base_url.rstrip('/')}/metrics", timeout=5).text
    except Exception:
        return None
    got = parse_prometheus_counters(text, (
        "sglang:prompt_tokens_total", "sglang:generation_tokens_total",
        "vllm:prompt_tokens_total", "vllm:generation_tokens_total",
        "llamacpp:prompt_tokens_total", "llamacpp:tokens_predicted_total",
    ))
    return got or None


def stage_breakdown(rows: list[dict]) -> dict:
    """Median and P95 seconds per graph node over requests (needs node_latency per row)."""
    per: dict[str, list[float]] = {}
    for r in rows:
        agg: dict[str, float] = {}
        for n in r.get("node_latency") or []:
            agg[n["node"]] = agg.get(n["node"], 0.0) + n["s"]
        for k, v in agg.items():
            per.setdefault(k, []).append(v)
    return {k: {"n": len(v), "median_s": percentile(v, 0.5), "p95_s": percentile(v, 0.95)} for k, v in sorted(per.items())}


# ---------------------------------------------------------------- running requests

def one_request(item: dict, mode: str, pipeline: str) -> dict:
    from eval.run import run_pipeline

    _local.calls = []
    t0 = time.perf_counter()
    row: dict = {"id": item["id"], "block": item["block"]}
    try:
        res = run_pipeline(pipeline, item, mode)
        row.update(path=res.get("path"), node_latency=res.get("node_latency"), mcp_called=res.get("mcp_called"))
    except Exception as e:
        row["error"] = f"{type(e).__name__}: {e}"
    t1 = time.perf_counter()
    row.update(summarize_request(list(_local.calls), t0, t1))
    return row


def run_level(items: list[dict], n_requests: int, concurrency: int, mode: str, pipeline: str) -> tuple[list[dict], float]:
    seq = [items[i % len(items)] for i in range(n_requests)]
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        rows = list(pool.map(lambda it: one_request(it, mode, pipeline), seq))
    return rows, time.perf_counter() - t0


def main() -> int:
    import yaml

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path(__file__).parent / "configs" / "full.yaml")
    ap.add_argument("--questions", type=Path, default=QUESTION_SET)
    ap.add_argument("--blocks", default="A,B,C,D")
    ap.add_argument("--n-workload", type=int, default=100)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--min-requests", type=int, default=300)
    ap.add_argument("--sweep", default="1,2,4,8")
    ap.add_argument("--sweep-requests", type=int, default=200)
    ap.add_argument("--gpu-price-per-hour", type=float, required=True, help="USD per GPU hour, as billed")
    ap.add_argument("--slo-p95-s", type=float, default=10.0)
    ap.add_argument("--allow-non-strict", action="store_true", help="debugging only; the numbers are then not publishable")
    ap.add_argument("--out-dir", type=Path, default=RESULTS_DIR / "latency")
    args = ap.parse_args()

    cache_mode = os.getenv("MCP_HTTP_CACHE_MODE", "replay").lower()
    if cache_mode != "strict" and not args.allow_non_strict:
        print(f"Refusing to start: MCP_HTTP_CACHE_MODE is {cache_mode!r}; latency runs need `strict` so no live network time is included.")
        return 2

    from eval.thresholds import CalibrationError, load_calibration, resolve_env
    cfg = yaml.safe_load(open(args.config))
    try:
        env = resolve_env(cfg.get("env") or {}, load_calibration() if "from_calibration" in {str(v) for v in (cfg.get("env") or {}).values()} else None)
    except CalibrationError as e:
        print(f"Refusing to start: {e}")
        return 2
    os.environ.update(env)
    from src.shared import egress_guard
    egress_guard.install()
    install_streaming_accounting()

    blocks = {b.strip().upper() for b in args.blocks.split(",")}
    items = [x for x in read_jsonl(args.questions) if x["block"] in blocks][: args.n_workload]
    mode, pipeline = cfg.get("mode", "auto"), cfg["pipeline"]
    args.out_dir.mkdir(parents=True, exist_ok=True)

    result: dict = {"config": cfg["name"], "n_workload_items": len(items), "mcp_cache_mode": cache_mode,
                    "time_to_ready_s": float(os.getenv("TIME_TO_READY_S", "nan")), "gpu_price_per_hour": args.gpu_price_per_hour,
                    "git_sha": os.getenv("GIT_SHA", "unknown")}

    cold = one_request(items[0], mode, pipeline)          # first request after the process starts
    result["cold_first_request"] = cold
    print(f"cold first request: {cold['e2e_s']:.1f}s", flush=True)

    warm_n = args.warmup + args.min_requests
    from src.shared.config import config as app_config
    sglang = app_config.active_llm_base_url.rstrip("/").removesuffix("/v1")
    before = server_token_totals(sglang)
    rows, wall = run_level(items, warm_n, 1, mode, pipeline)
    after = server_token_totals(sglang)
    if before and after:
        # MedMCP's own LLM calls are invisible to the runner; the server counters see every call.
        agent = sum(r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in rows)
        server = sum(after[k] - before[k] for k in after if k in before)
        result["server_vs_agent_tokens_concurrency_1"] = {
            "server_total_tokens": server, "agent_side_tokens": agent,
            "unaccounted_share": (server - agent) / server if server else None,
            "note": "the unaccounted share is MedMCP's internal LLM calls (and the cold request)"}
    measured = rows[args.warmup:]
    measured_wall = sum(r["e2e_s"] for r in measured)
    level1 = summarize_level(measured, measured_wall, 1)
    result["warm_concurrency_1"] = level1
    result["stage_breakdown_concurrency_1"] = stage_breakdown(measured)
    result["workload_mix"] = {"tool_path_share": sum(1 for r in measured if r.get("mcp_called")) / max(1, len(measured))}
    result["tool_path_e2e_s"] = dist([r["e2e_s"] for r in measured if r.get("mcp_called")])
    result["rag_path_e2e_s"] = dist([r["e2e_s"] for r in measured if not r.get("mcp_called")])
    print(f"warm c=1: n={len(measured)} p50={level1['e2e_s']['p50']['value']:.1f}s", flush=True)

    levels = [level1]
    for c in [int(x) for x in args.sweep.split(",") if x.strip() and int(x) != 1]:
        rows, wall = run_level(items, args.sweep_requests, c, mode, pipeline)
        levels.append(summarize_level(rows, wall, c))
        print(f"c={c}: {levels[-1]['requests_per_s']:.2f} req/s, p95={levels[-1]['e2e_s']['p95']['value']:.1f}s", flush=True)
    result["sweep"] = levels

    result["cost"] = {"at_concurrency_1_usd_per_query": cost_per_query(args.gpu_price_per_hour, level1["requests_per_s"])}
    k = knee(levels, args.slo_p95_s)
    result["cost"]["slo_p95_s"] = args.slo_p95_s
    result["cost"]["at_slo_knee"] = None if k is None else {
        "concurrency": k["concurrency"], "requests_per_s": k["requests_per_s"],
        "usd_per_query": cost_per_query(args.gpu_price_per_hour, k["requests_per_s"]),
        "usd_per_1000_queries": 1000 * cost_per_query(args.gpu_price_per_hour, k["requests_per_s"])}
    out = args.out_dir / f"latency_{cfg['name']}.json"
    json.dump(result, open(out, "w"), indent=1, default=str)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
